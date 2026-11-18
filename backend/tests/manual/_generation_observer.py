import asyncio
import time


class RecordedCompletionStream:
    def __init__(self, inner, record: dict) -> None:
        self.inner = inner
        self.iterator = None
        self.record = record
        record.update(chunks=[], received=False, usage=None, exhausted=False, closed=False)

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.iterator is None:
            self.iterator = aiter(self.inner)
        pull_at_s = time.monotonic()
        try:
            chunk = await anext(self.iterator)
        except StopAsyncIteration:
            self.record["exhausted"] = True
            self.record["exhausted_at_s"] = time.monotonic()
            raise
        except asyncio.CancelledError:
            self.record["cancelled_at_s"] = time.monotonic()
            raise
        except Exception as exc:
            self.record["error"] = f"{type(exc).__name__}: {exc}"
            raise
        self.record["chunks"].append(
            {
                "pull_at_s": pull_at_s,
                "at_s": time.monotonic(),
                "response": chunk.model_dump(mode="json"),
            }
        )
        self.record["received"] = True
        if chunk.usage is not None and all(choice.finish_reason is not None for choice in chunk.choices):
            self.record["usage"] = chunk.usage.model_dump(mode="json")
        return chunk

    async def __aenter__(self):
        entered = await self.inner.__aenter__()
        self.iterator = aiter(entered)
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        result = await self.inner.__aexit__(exc_type, exc, traceback)
        self.record["closed"] = True
        self.record["closed_at_s"] = time.monotonic()
        return result

    async def close(self) -> None:
        await self.inner.close()
        self.record["closed"] = True
        self.record["closed_at_s"] = time.monotonic()
