import asyncio
import contextlib
import functools
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context

import numpy as np
import pytest
from openai import AsyncOpenAI
from openai.resources.chat.completions import AsyncCompletions
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from src.ai.eou import detector
from src.ai.eou.detector import EndOfUtteranceDetector
from src.ai.models import VOICE_ANSWER_MODEL
from src.enums.telephony import AudioSourceEnum
from src.handlers.call_helpers import cascade
from src.handlers.call_helpers.audio import CallRecorder
from src.handlers.call_helpers.endpointer import score_caller_window
from src.infrastructure.db import engine
from src.infrastructure.generation import generation_model_name
from tests.handlers._factories import make_web_handler
from tests.manual import _load_profile as load
from tests.manual import bench_call_load as bench


def _engine():
    return create_async_engine(engine.url, pool_size=1, max_overflow=0, pool_timeout=0.2)


async def test_profile_separates_real_pool_contention_from_cursor_execution():
    local = _engine()
    profile = load.LoadProfile(local.sync_engine, 0.01)
    try:
        async with profile:
            async with local.connect() as held:
                await held.execute(text("SELECT 1"))
                attempting = asyncio.Event()

                async def queued_query():
                    attempting.set()
                    async with local.connect() as connection:
                        return (await connection.execute(text("SELECT pg_sleep(0.04), 7"))).one()[1]

                waiting = asyncio.create_task(queued_query())
                try:
                    await attempting.wait()
                    await asyncio.sleep(0.06)
                    assert not waiting.done()
                finally:
                    await held.close()
                    await asyncio.wait_for(waiting, 1)
            assert waiting.result() == 7
            async with local.connect() as connection:
                with pytest.raises(DBAPIError):
                    await connection.execute(text("SELECT CAST('not-an-integer' AS INTEGER)"))
        metrics = profile.report()["metrics"]
        assert metrics["db.pool_wait_ms"]["max"] >= 40
        assert metrics["db.acquire_ms"]["max"] >= 40
        assert metrics["db.query_ms"]["max"] >= 30
        assert metrics["db.query_ms"]["count"] == 3
        assert metrics["db.query_ms"]["failures"] == 1
        assert profile.report()["hooks_restored"]
    finally:
        await local.dispose()


async def test_profile_detects_executor_wait_separately_from_real_eou_decision(monkeypatch):
    monkeypatch.setattr(load, "TIMELINE_INTERVAL", 0.01)
    local = _engine()
    profile = load.LoadProfile(local.sync_engine, 0.01)
    occupied = threading.Event()
    release = threading.Event()
    inference_started = threading.Event()
    finish_inference = threading.Event()
    context_value = ContextVar("load_test_context")
    context_value.set("preserved")

    class Session:
        def run(self, outputs, inputs):
            assert context_value.get() == "preserved"
            inference_started.set()
            if not finish_inference.wait(2):
                raise TimeoutError()
            time.sleep(0.03)
            return [np.array([0.99])]

    model = object.__new__(EndOfUtteranceDetector)
    model._session = Session()
    model._input = "audio"
    monkeypatch.setattr(detector, "end_of_utterance_detector", lambda: model)

    def occupy():
        occupied.set()
        if not release.wait(2):
            raise TimeoutError()

    try:
        async with profile:
            with ThreadPoolExecutor(max_workers=1) as executor:
                first = executor.submit(occupy)
                try:
                    assert await asyncio.to_thread(occupied.wait, 1)
                    offered = executor.submit(
                        functools.partial(copy_context().run, score_caller_window, (bytes(960),), 24000, 0.97)
                    )
                    await asyncio.sleep(0.06)
                    assert not offered.done()
                    async with asyncio.timeout(2):
                        while not any(row["executor"]["eou"]["queued"] == 1 for row in profile.timeline):
                            await asyncio.sleep(0.01)
                    release.set()
                    assert await asyncio.to_thread(inference_started.wait, 1)
                    async with asyncio.timeout(2):
                        while not any(row["executor"]["eou"]["running"] == 1 for row in profile.timeline):
                            await asyncio.sleep(0.01)
                    finish_inference.set()
                    decision = await asyncio.wait_for(asyncio.wrap_future(offered), 2)
                    assert decision.complete and decision.probability == 0.99
                    await asyncio.wrap_future(first)
                finally:
                    release.set()
                    finish_inference.set()
        metrics = profile.report()["metrics"]
        assert metrics["executor.eou.wait_ms"]["max"] >= 40
        assert metrics["executor.eou.execution_ms"]["max"] >= 25
        assert metrics["eou.inference_ms"]["max"] >= 25
        assert metrics["executor.eou.execution_ms"]["count"] == 1
        assert metrics["executor.eou.execution_ms"]["failures"] == 0
        snapshots = profile.report()["timeline"]["samples"]
        assert any(
            row["executor"]["eou"]["queued"] == 1 and row["executor"]["other"]["running"] >= 1 for row in snapshots
        )
        assert any(row["executor"]["eou"]["running"] == 1 for row in snapshots)
        assert profile.report()["executor_unfinished"] == {"eou": 0, "other": 0}
    finally:
        release.set()
        await local.dispose()


async def test_profile_detects_blocked_loop_and_native_and_recorder_queue_lag():
    local = _engine()
    profile = load.LoadProfile(local.sync_engine, 0.01)
    try:
        async with profile:
            caller = cascade.CallerInput(None)
            session = cascade.CascadeSession(make_web_handler())
            recorder = CallRecorder()
            pcm = b"\x01\x00" * 120
            caller.frames.put_nowait(pcm)
            session.publish({"type": "load_control", "secret": "never-retained"})
            recorder.enqueue(AudioSourceEnum.CALLER, pcm)
            recorder.enqueue(AudioSourceEnum.ASSISTANT, pcm)
            await asyncio.sleep(0)
            time.sleep(0.08)
            await asyncio.sleep(0.03)
            assert caller.frames.get_nowait() == pcm
            async with contextlib.aclosing(session.__aiter__()) as events:
                assert (await anext(events))["type"] == "load_control"
            assert recorder._drain_queues()
            assert recorder._in_buf == pcm and recorder._out_buf == pcm
        report = profile.report()
        assert report["metrics"]["loop.lateness_ms"]["max"] >= 50
        assert report["counters"]["loop.missed_ticks"] >= 5
        for kind in load.QueueKind:
            assert report["metrics"][f"{kind}.oldest_ms"]["max"] >= 50
            assert report["metrics"][f"{kind}.residence_ms"]["max"] >= 80
            assert report["metrics"][f"{kind}.depth_items"]["max"] == 1
        assert "never-retained" not in json.dumps(report)
        snapshot = max(report["timeline"]["samples"], key=lambda row: row["loop_lateness_max_ms"])
        assert snapshot["time_s"] >= 0.08 and snapshot["loop_lateness_max_ms"] >= 50
        assert snapshot["pool_checkedout"] == 0
        for kind in load.QueueKind:
            assert snapshot["queues"][kind]["depth_items"] == 1
            assert snapshot["queues"][kind]["max_oldest_ms"] >= 50
        assert all(
            "_put" not in vars(source) and "_get" not in vars(source)
            for source in (caller.frames, session.events, recorder.in_queue, recorder.out_queue)
        )
    finally:
        await local.dispose()


async def test_profile_restores_every_hook_after_failure_and_partial_install(monkeypatch):
    local = _engine()
    pool = local.sync_engine.pool
    originals = (
        cascade.CallerInput.__init__,
        cascade.CascadeSession.__init__,
        CallRecorder.__init__,
        ThreadPoolExecutor.submit,
        EndOfUtteranceDetector.decide,
        AsyncCompletions.create,
        cascade.stream_speech,
        pool.connect,
        pool._pool.get,
    )
    try:
        profile = load.LoadProfile(local.sync_engine, 0.01)
        with pytest.raises(RuntimeError, match="scope failure"):
            async with profile:
                caller = cascade.CallerInput(None)
                caller.frames.put_nowait(b"\x00\x00")
                raise RuntimeError("scope failure")
        assert profile.monitor.done()
        assert caller.frames.get_nowait() == b"\x00\x00"
        assert "_put" not in vars(caller.frames)
        assert "_get" not in vars(caller.frames)
        assert profile.report()["hooks_restored"]

        def fail():
            raise RuntimeError("install failure")

        partial = load.LoadProfile(local.sync_engine, 0.01)
        monkeypatch.setattr(partial, "_install_vendor", fail)
        with pytest.raises(RuntimeError, match="install failure"):
            async with partial:
                pytest.fail("Partial installation must not enter its scope")
        assert partial.report()["hooks_restored"]
        assert originals == (
            cascade.CallerInput.__init__,
            cascade.CascadeSession.__init__,
            CallRecorder.__init__,
            ThreadPoolExecutor.submit,
            EndOfUtteranceDetector.decide,
            AsyncCompletions.create,
            cascade.stream_speech,
            pool.connect,
            pool._pool.get,
        )
        for name, listener in (
            ("before_cursor_execute", profile._before_query),
            ("after_cursor_execute", profile._after_query),
            ("handle_error", profile._query_error),
        ):
            assert not event.contains(local.sync_engine, name, listener)
        async with local.connect() as connection:
            assert await connection.scalar(text("SELECT 9")) == 9
    finally:
        await local.dispose()


async def test_profile_bounds_samples_and_queue_stamps_without_false_oldest_age(monkeypatch):
    local = _engine()
    monkeypatch.setattr(load, "QUEUE_LIMIT", 2)
    monkeypatch.setattr(load, "QUEUE_STAMP_LIMIT", 2)
    monkeypatch.setattr(load, "TIMELINE_LIMIT", 2)
    monkeypatch.setattr(load, "TIMELINE_INTERVAL", 0.01)
    profile = load.LoadProfile(local.sync_engine, 0.01)
    try:
        async with profile:
            caller = cascade.CallerInput(None)
            second = cascade.CallerInput(None)
            untracked = cascade.CallerInput(None)
            assert len(profile.queues) == 2
            assert "_put" not in vars(untracked.frames)
            for _ in range(load.SAMPLE_LIMIT + 9):
                profile.record("loop.lateness_ms", 1, False)
            for value in (b"first", b"second", b"third"):
                caller.frames.put_nowait(value)
            probe = profile.queues[caller.frames]
            probe.sample()
            assert len(probe.stamps) == 2
            assert profile.report()["metrics"]["native_input.oldest_ms"]["count"] == 0
            assert [caller.frames.get_nowait() for _ in range(3)] == [b"first", b"second", b"third"]
            assert profile.report()["metrics"]["native_input.residence_ms"]["count"] == 2
            assert second.frames.empty()
            async with asyncio.timeout(2):
                while profile.timeline_count <= 2:
                    await asyncio.sleep(0.01)
        report = profile.report()
        assert report["metrics"]["loop.lateness_ms"]["sample_count"] == load.SAMPLE_LIMIT
        assert report["metrics"]["loop.lateness_ms"]["count"] >= load.SAMPLE_LIMIT + 9
        assert report["counters"]["native_input.stamp_overflow"] == 1
        assert report["counters"]["native_input.unknown_dequeue_age"] == 1
        assert report["counters"]["native_input.tracking_skipped"] == 1
        assert report["timeline"]["truncated"] and report["timeline"]["sample_count_total"] > 2
        assert len(report["timeline"]["samples"]) == 2
        assert report["timeline"]["samples"][0]["time_s"] < report["timeline"]["samples"][1]["time_s"]
    finally:
        await local.dispose()


async def test_profile_keeps_vendor_latency_separate_and_closes_synthesis_on_cancel(monkeypatch):
    local = _engine()
    profile = load.LoadProfile(local.sync_engine, 0.01)
    closed = asyncio.Event()

    async def chat(client, *args, **kwargs):
        await asyncio.sleep(0.04)
        return {"content": "do-not-retain-content"}

    async def speech(*args, **kwargs):
        try:
            await asyncio.sleep(0.03)
            yield b"audio-not-retained"
            await asyncio.sleep(1)
        finally:
            closed.set()

    monkeypatch.setattr(AsyncCompletions, "create", chat)
    monkeypatch.setattr(cascade, "stream_speech", speech)
    try:
        async with AsyncOpenAI(api_key="synthetic-key-never-retained") as client, profile:
            value = await client.chat.completions.create(model=generation_model_name(VOICE_ANSWER_MODEL), messages=[])
            assert value["content"] == "do-not-retain-content"
            async with contextlib.aclosing(cascade.stream_speech()) as chunks:
                assert await anext(chunks) == b"audio-not-retained"
            assert closed.is_set()
        report = profile.report()
        assert report["metrics"]["vendor.answer_chat_ms"]["max"] >= 30
        assert report["metrics"]["vendor.native_tts_first_chunk_ms"]["max"] >= 20
        assert report["metrics"]["vendor.native_tts_stream_ms"]["failures"] == 1
        assert report["metrics"]["executor.eou.execution_ms"]["count"] == 0
        assert all(
            secret not in json.dumps(report)
            for secret in ("do-not-retain-content", "audio-not-retained", "synthetic-key-never-retained")
        )
    finally:
        await local.dispose()


async def test_server_entry_retains_failed_report_and_restores_hooks(monkeypatch, tmp_path):
    local = _engine()
    monkeypatch.setattr(bench, "engine", local)
    original_submit = ThreadPoolExecutor.submit

    class Server:
        started = False
        should_exit = False

        async def serve(self):
            self.started = True
            async with local.connect() as connection:
                assert await connection.scalar(text("SELECT 17")) == 17
            raise RuntimeError("server-secret-error")

    output = tmp_path / "profile.json"
    try:
        with pytest.raises(RuntimeError, match="server-secret-error"):
            await bench.serve_profile(Server(), output, 0.1)
        report = json.loads(output.read_text())
        assert report["scope"] == "instrumented_server_process"
        assert report["server_started"] and not report["server_completed"]
        assert report["hooks_restored"]
        assert report["metrics"]["db.query_ms"]["count"] == 1
        assert "server-secret-error" not in output.read_text()
        assert ThreadPoolExecutor.submit is original_submit
        with pytest.raises(FileExistsError):
            await bench.serve_profile(Server(), output, 0.1)
        assert json.loads(output.read_text()) == report
    finally:
        await local.dispose()


async def test_server_entry_surfaces_monitor_failure_and_retains_restored_scope(monkeypatch, tmp_path, capsys):
    local = _engine()
    monkeypatch.setattr(bench, "engine", local)
    original_submit = ThreadPoolExecutor.submit
    original_checkedout = local.sync_engine.pool.checkedout
    attempted = asyncio.Event()

    def fail():
        attempted.set()
        raise RuntimeError("monitor-secret-never-retained")

    monkeypatch.setattr(local.sync_engine.pool, "checkedout", fail)

    class Server:
        started = True
        should_exit = False

        async def serve(self):
            async with asyncio.timeout(2):
                await attempted.wait()
            await asyncio.sleep(0)

    try:
        output = tmp_path / "monitor-failed.json"
        assert await bench.serve_profile(Server(), output, 0.1) == 1
        report = json.loads(output.read_text())
        assert report["server_completed"] and not report["profile_completed"]
        assert report["monitor_failed"] and report["counters"]["loop.monitor_failures"] == 1
        assert report["hooks_restored"] and ThreadPoolExecutor.submit is original_submit
        assert "observation is incomplete" in capsys.readouterr().err
        assert "monitor-secret-never-retained" not in output.read_text()
    finally:
        monkeypatch.setattr(local.sync_engine.pool, "checkedout", original_checkedout)
        await local.dispose()
