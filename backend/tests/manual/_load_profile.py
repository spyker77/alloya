import asyncio
import contextlib
import functools
import math
import os
import sys
import threading
import time
import weakref
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context
from enum import StrEnum

from openai.resources.chat.completions import AsyncCompletions
from sqlalchemy import event

from src.ai.eou.detector import EndOfUtteranceDetector
from src.ai.models import VOICE_ANSWER_MODEL
from src.handlers.call_helpers import cascade
from src.handlers.call_helpers.audio import CallRecorder
from src.handlers.call_helpers.endpointer import require_manual_turns_servable, score_caller_window
from src.infrastructure.generation import generation_model_name

SAMPLE_LIMIT = 4096
QUEUE_LIMIT = 512
QUEUE_STAMP_LIMIT = 512
SAMPLE_INTERVAL = 0.02
TIMELINE_INTERVAL = 0.1
TIMELINE_LIMIT = 2048

LIMITATIONS = [
    "One instrumented server PID/event loop and configured DB engine; no client, worker, dispatcher or physical playout profiling",
    "Whole process window includes startup, requests, media and teardown; use matched workloads and windows",
    "DB acquire includes pool wait, connection creation and pre-ping; pool_wait isolates blocking pool queue get",
    "DB query is cursor execution including DB/network/row-lock wait; excludes ORM processing and commit/rollback",
    "Executor wait is submit-to-thread-start; EOU execution includes PCM/features/model; inference includes features/model",
    "Vendor chat includes SDK/network/retries/parsing, not isolated provider compute; other_chat includes classifiers",
    "Native TTS first chunk includes request setup/network/provider; total stream also includes consumer backpressure",
    "Native output is the server event queue, not the browser or LiveKit playback queue",
    "Recorder is telephone-only; queue excludes drained PCM buffers/encoding/playout; browser has no recorder",
    "Queue age excludes producer wait; discarded items dequeue; depth mixes puts/polls, not time-weighted averages",
    "Percentiles cover the last bounded samples; count/mean/max cover the entire window",
    "Hooks add overhead; saturated queue tracking reports unknown ages rather than inventing timings",
    "SIGKILL/host suspension cannot produce a complete report; ordinary application logs are independent",
    "Unfinished executor work is counted at scope exit; post-scope thread completions are excluded",
    "Timeline retains the latest bounded periodic snapshots; gaps/loop stalls do not get synthetic replacement samples",
    "Timeline snapshots aggregate queues by kind, are not atomic across threads, and cannot attribute a stall to one call",
]


class QueueKind(StrEnum):
    NATIVE_INPUT = "native_input"
    NATIVE_OUTPUT = "native_output"
    RECORDER_INPUT = "recorder_input"
    RECORDER_OUTPUT = "recorder_output"


class WorkKind(StrEnum):
    EOU = "eou"
    OTHER = "other"


class _Distribution:
    def __init__(self) -> None:
        self.samples: deque[float] = deque(maxlen=SAMPLE_LIMIT)
        self.count = self.failures = self.total = self.maximum = 0

    def add(self, value: float, failed: bool) -> None:
        self.samples.append(value)
        self.count += 1
        self.failures += int(failed)
        self.total += value
        self.maximum = max(self.maximum, value)

    def report(self) -> dict:
        ordered = sorted(self.samples)
        return {
            "count": self.count,
            "failures": self.failures,
            "sample_count": len(ordered),
            "mean": self.total / self.count if self.count else None,
            "max": self.maximum if self.count else None,
            **{
                f"p{percent}": ordered[max(0, math.ceil(len(ordered) * percent / 100) - 1)] if ordered else None
                for percent in (50, 95, 99)
            },
        }


class _QueueProbe:
    def __init__(self, profile, source, kind: QueueKind) -> None:
        self.profile = profile
        self.source = weakref.ref(source)
        self.kind = kind
        self.stamps: deque[float] = deque(maxlen=QUEUE_STAMP_LIMIT)
        self.lost_front = 0
        self.original_put = type(source)._put
        self.original_get = type(source)._get
        self.depth = type(source)._qsize if hasattr(source, "mutex") else type(source).qsize

    def put(self, item) -> None:
        source = self.source()
        self.original_put(source, item)
        if not self.profile.active:
            return
        if len(self.stamps) == QUEUE_STAMP_LIMIT:
            self.lost_front += 1
            self.profile.increment(f"{self.kind}.stamp_overflow")
        self.stamps.append(time.perf_counter())
        self.profile.record(f"{self.kind}.depth_items", self.depth(source), False)

    def get(self):
        value = self.original_get(self.source())
        if self.profile.active:
            if self.lost_front:
                self.lost_front -= 1
                self.profile.increment(f"{self.kind}.unknown_dequeue_age")
            elif self.stamps:
                self.profile.record(
                    f"{self.kind}.residence_ms", (time.perf_counter() - self.stamps.popleft()) * 1000, False
                )
        return value

    def sample(self) -> tuple[int, float | None, bool]:
        source = self.source()
        if source is None:
            return 0, None, False
        mutex = getattr(source, "mutex", None)
        with mutex if mutex is not None else contextlib.nullcontext():
            depth = self.depth(source)
            age = (time.perf_counter() - self.stamps[0]) * 1000 if self.stamps and not self.lost_front else None
            self.profile.record(f"{self.kind}.depth_items", depth, False)
            if self.lost_front:
                self.profile.increment(f"{self.kind}.unknown_oldest_age")
            elif age is not None:
                self.profile.record(f"{self.kind}.oldest_ms", age, False)
            return depth, age, bool(self.lost_front)


class LoadProfile:
    def __init__(self, engine, interval: float) -> None:
        if not math.isfinite(interval) or interval <= 0:
            raise ValueError("Profile interval must be finite and positive")
        self.engine = engine
        self.interval = interval
        self.active = False
        self.started = self.finished = 0.0
        self.lock = threading.Lock()
        self.metrics = {
            name: _Distribution()
            for name in (
                *(f"db.{part}_ms" for part in ("acquire", "pool_wait", "query")),
                "loop.lateness_ms",
                "eou.inference_ms",
                "vendor.answer_chat_ms",
                "vendor.other_chat_ms",
                "vendor.native_tts_first_chunk_ms",
                "vendor.native_tts_stream_ms",
                *(f"executor.{kind}.{part}_ms" for kind in WorkKind for part in ("wait", "execution")),
                *(f"{kind}.{part}" for kind in QueueKind for part in ("depth_items", "oldest_ms", "residence_ms")),
            )
        }
        self.counters = dict.fromkeys(
            [
                "loop.missed_ticks",
                "loop.monitor_failures",
                *(f"executor.{kind}.{part}" for kind in WorkKind for part in ("submitted", "cancelled", "rejected")),
                *(
                    f"{kind}.{part}"
                    for kind in QueueKind
                    for part in ("tracking_skipped", "stamp_overflow", "unknown_dequeue_age", "unknown_oldest_age")
                ),
            ],
            0,
        )
        self.queues: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
        self.patches: list[tuple[object, str, bool, object]] = []
        self.listeners: list[tuple[str, object]] = []
        self.monitor: asyncio.Task | None = None
        self.timeline: deque[dict] = deque(maxlen=TIMELINE_LIMIT)
        self.timeline_count = 0

    def record(self, name: str, value: float, failed: bool) -> None:
        with self.lock:
            if self.active:
                self.metrics[name].add(value, failed)

    def increment(self, name: str, count: int = 1) -> None:
        with self.lock:
            if self.active:
                self.counters[name] += count

    def _patch(self, target, name: str, replacement) -> None:
        had_local = name in vars(target)
        self.patches.append((target, name, had_local, vars(target).get(name)))
        setattr(target, name, replacement)

    def _timed(self, name: str, fn):
        @functools.wraps(fn)
        def call(*args, **kwargs):
            started = time.perf_counter()
            failed = True
            try:
                value = fn(*args, **kwargs)
                failed = False
                return value
            finally:
                self.record(name, (time.perf_counter() - started) * 1000, failed)

        return call

    def _watch_queue(self, source, kind: QueueKind) -> None:
        if len(self.queues) >= QUEUE_LIMIT:
            self.increment(f"{kind}.tracking_skipped")
            return
        probe = _QueueProbe(self, source, kind)
        self.queues[source] = probe
        source._put = probe.put
        source._get = probe.get

    def _install_queues(self) -> None:
        caller_init = cascade.CallerInput.__init__
        session_init = cascade.CascadeSession.__init__
        recorder_init = CallRecorder.__init__

        def caller(instance, *args, **kwargs):
            caller_init(instance, *args, **kwargs)
            self._watch_queue(instance.frames, QueueKind.NATIVE_INPUT)

        def session(instance, *args, **kwargs):
            session_init(instance, *args, **kwargs)
            self._watch_queue(instance.events, QueueKind.NATIVE_OUTPUT)

        def recorder(instance, *args, **kwargs):
            recorder_init(instance, *args, **kwargs)
            self._watch_queue(instance.in_queue, QueueKind.RECORDER_INPUT)
            self._watch_queue(instance.out_queue, QueueKind.RECORDER_OUTPUT)

        self._patch(cascade.CallerInput, "__init__", caller)
        self._patch(cascade.CascadeSession, "__init__", session)
        self._patch(CallRecorder, "__init__", recorder)

    def _install_db(self) -> None:
        pool_get = self.engine.pool._pool.get
        blocking_get = self._timed("db.pool_wait_ms", pool_get)

        def get(*args, **kwargs):
            return (blocking_get if kwargs.get("block", args[0] if args else True) else pool_get)(*args, **kwargs)

        self._patch(self.engine.pool, "connect", self._timed("db.acquire_ms", self.engine.pool.connect))
        self._patch(self.engine.pool._pool, "get", get)
        for name, listener in (
            ("before_cursor_execute", self._before_query),
            ("after_cursor_execute", self._after_query),
            ("handle_error", self._query_error),
        ):
            event.listen(self.engine, name, listener)
            self.listeners.append((name, listener))

    def _before_query(self, conn, cursor, statement, parameters, execution_context, executemany) -> None:
        execution_context._bench_load_started = time.perf_counter()

    def _finish_query(self, execution_context, failed: bool) -> None:
        if execution_context is not None and hasattr(execution_context, "_bench_load_started"):
            started = execution_context._bench_load_started
            del execution_context._bench_load_started
            self.record("db.query_ms", (time.perf_counter() - started) * 1000, failed)

    def _after_query(self, conn, cursor, statement, parameters, execution_context, executemany) -> None:
        self._finish_query(execution_context, False)

    def _query_error(self, exception_context) -> None:
        self._finish_query(exception_context.execution_context, True)

    def _install_executor(self) -> None:
        submit = ThreadPoolExecutor.submit

        def measured_submit(executor, fn, /, *args, **kwargs):
            target = fn
            while isinstance(target, functools.partial):
                if isinstance(getattr(target.func, "__self__", None), Context) and target.args:
                    target = target.args[0]
                else:
                    target = target.func
            kind = (
                WorkKind.EOU
                if target is score_caller_window or target is require_manual_turns_servable
                else WorkKind.OTHER
            )
            submitted = time.perf_counter()
            self.increment(f"executor.{kind}.submitted")

            def execute():
                started = time.perf_counter()
                self.record(f"executor.{kind}.wait_ms", (started - submitted) * 1000, False)
                failed = True
                try:
                    value = fn(*args, **kwargs)
                    failed = False
                    return value
                finally:
                    self.record(f"executor.{kind}.execution_ms", (time.perf_counter() - started) * 1000, failed)

            try:
                future = submit(executor, execute)
            except BaseException:
                self.increment(f"executor.{kind}.rejected")
                raise
            future.add_done_callback(
                lambda done: self.increment(f"executor.{kind}.cancelled") if done.cancelled() else None
            )
            return future

        self._patch(ThreadPoolExecutor, "submit", measured_submit)
        self._patch(EndOfUtteranceDetector, "decide", self._timed("eou.inference_ms", EndOfUtteranceDetector.decide))

    def _install_vendor(self) -> None:
        create = AsyncCompletions.create
        answer_model = generation_model_name(VOICE_ANSWER_MODEL)

        async def chat(instance, *args, **kwargs):
            name = "vendor.answer_chat_ms" if kwargs.get("model") == answer_model else "vendor.other_chat_ms"
            started = time.perf_counter()
            failed = True
            try:
                value = await create(instance, *args, **kwargs)
                failed = False
                return value
            finally:
                self.record(name, (time.perf_counter() - started) * 1000, failed)

        self._patch(AsyncCompletions, "create", chat)
        stream_speech = cascade.stream_speech

        async def speech(*args, **kwargs):
            started = time.perf_counter()
            failed = True
            first = True
            try:
                async with contextlib.aclosing(stream_speech(*args, **kwargs)) as chunks:
                    async for chunk in chunks:
                        if first:
                            first = False
                            self.record(
                                "vendor.native_tts_first_chunk_ms", (time.perf_counter() - started) * 1000, False
                            )
                        yield chunk
                failed = False
            finally:
                self.record("vendor.native_tts_stream_ms", (time.perf_counter() - started) * 1000, failed)

        self._patch(cascade, "stream_speech", speech)

    async def _sample(self, due: float) -> None:
        timeline_due = due
        lag_peak = 0.0
        while True:
            await asyncio.sleep(max(0, due - time.perf_counter()))
            now = time.perf_counter()
            lag = max(0, now - due) * 1000
            self.record("loop.lateness_ms", lag, False)
            lag_peak = max(lag_peak, lag)
            missed = max(0, int((now - due) / self.interval))
            self.increment("loop.missed_ticks", missed)
            queues = {
                kind.value: {"depth_items": 0, "max_oldest_ms": None, "unknown_age_queues": 0, "tracked_queues": 0}
                for kind in QueueKind
            }
            for probe in list(self.queues.values()):
                depth, age, unknown = probe.sample()
                row = queues[probe.kind]
                row["depth_items"] += depth
                row["tracked_queues"] += 1
                row["unknown_age_queues"] += int(unknown)
                if age is not None:
                    row["max_oldest_ms"] = max(row["max_oldest_ms"] or 0, age)
            if now >= timeline_due:
                for row in queues.values():
                    if row["unknown_age_queues"]:
                        row["max_oldest_ms"] = None
                with self.lock:
                    self.timeline.append(
                        {
                            "time_s": now - self.started,
                            "loop_lateness_max_ms": lag_peak,
                            "pool_checkedout": self.engine.pool.checkedout(),
                            "queues": queues,
                            "executor": self._executor_counts(),
                            "completed_stages": {
                                name: {"count": self.metrics[name].count, "total_ms": self.metrics[name].total}
                                for name in (
                                    "db.acquire_ms",
                                    "db.query_ms",
                                    "eou.inference_ms",
                                    "vendor.answer_chat_ms",
                                )
                            },
                        }
                    )
                    self.timeline_count += 1
                timeline_due += (max(0, int((now - timeline_due) / TIMELINE_INTERVAL)) + 1) * TIMELINE_INTERVAL
                lag_peak = 0.0
            due += (missed + 1) * self.interval

    def _executor_counts(self) -> dict:
        return {
            kind.value: {
                "queued": self.counters[f"executor.{kind}.submitted"]
                - self.counters[f"executor.{kind}.cancelled"]
                - self.counters[f"executor.{kind}.rejected"]
                - self.metrics[f"executor.{kind}.wait_ms"].count,
                "running": self.metrics[f"executor.{kind}.wait_ms"].count
                - self.metrics[f"executor.{kind}.execution_ms"].count,
            }
            for kind in WorkKind
        }

    def _monitor_settled(self, task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception() is not None:
            self.increment("loop.monitor_failures")
            print("Load profile monitor failed; observation is incomplete", file=sys.stderr)

    async def __aenter__(self):
        if self.active or self.started:
            raise RuntimeError("Profile scopes cannot be reused")
        self.active = True
        self.started = time.perf_counter()
        self.loop_class = type(asyncio.get_running_loop()).__name__
        try:
            self._install_db()
            self._install_queues()
            self._install_executor()
            self._install_vendor()
            self.monitor = asyncio.create_task(self._sample(self.started + self.interval))
            self.monitor.add_done_callback(self._monitor_settled)
        except BaseException:
            self._restore()
            raise
        return self

    def _restore(self) -> None:
        with self.lock:
            self.active = False
            self.finished = time.perf_counter()
        for source in list(self.queues):
            mutex = getattr(source, "mutex", None)
            with mutex if mutex is not None else contextlib.nullcontext():
                del source._put
                del source._get
        self.queues.clear()
        for name, listener in reversed(self.listeners):
            event.remove(self.engine, name, listener)
        self.listeners.clear()
        for target, name, had_local, original in reversed(self.patches):
            if had_local:
                setattr(target, name, original)
            else:
                delattr(target, name)
        self.patches.clear()

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        try:
            if self.monitor is not None:
                self.monitor.cancel()
                await asyncio.gather(self.monitor, return_exceptions=True)
        finally:
            self._restore()

    def report(self) -> dict:
        with self.lock:
            return {
                "scope": "instrumented_server_process",
                "pid": os.getpid(),
                "event_loop": self.loop_class,
                "window_start_monotonic_s": self.started,
                "window_seconds": (self.finished or time.perf_counter()) - self.started,
                "sample_interval_seconds": self.interval,
                "monitor_failed": bool(self.counters["loop.monitor_failures"]),
                "timeline": {
                    "interval_seconds": TIMELINE_INTERVAL,
                    "sample_limit": TIMELINE_LIMIT,
                    "sample_count_total": self.timeline_count,
                    "truncated": self.timeline_count > len(self.timeline),
                    "samples": list(self.timeline),
                },
                "bounds": {
                    "samples_per_metric": SAMPLE_LIMIT,
                    "queues": QUEUE_LIMIT,
                    "timestamps_per_queue": QUEUE_STAMP_LIMIT,
                },
                "limitations": LIMITATIONS,
                "metrics": {name: values.report() for name, values in self.metrics.items()},
                "counters": dict(self.counters),
                "executor_unfinished": {
                    kind: counts["queued"] + counts["running"] for kind, counts in self._executor_counts().items()
                },
                "hooks_restored": not self.active and not self.patches and not self.listeners and not self.queues,
            }
