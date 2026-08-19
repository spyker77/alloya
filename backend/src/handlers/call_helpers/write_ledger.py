import asyncio
import hashlib
import logging
from dataclasses import dataclass, field
from typing import Any

import orjson

logger = logging.getLogger(__name__)


MAX_WRITES_PER_CALL = 3
MAX_UNKNOWN_CALLS_PER_CALL = 12
CAP_REACHED_MESSAGE = (
    "За этот звонок уже сделано максимум изменений. Скажи собеседнику, что остальное сделает сотрудник."
)
UNKNOWN_CAP_REACHED_MESSAGE = (
    "За этот звонок инструменты уже вызывались слишком много раз. Больше не вызывай их — "
    "ответь по тому, что уже известно, или уточни вопрос у собеседника."
)
IN_FLIGHT_FAILED_MESSAGE = "Не получилось. Скажи собеседнику, что пока не вышло, и предложи другой вариант."
UNCONFIRMED_WRITE_MESSAGE = (
    "Не удалось подтвердить результат — возможно, запрос уже выполнен. НЕ повторяй его. "
    "Скажи собеседнику, что подтверждения сейчас не видишь, ПОВТОРИ ВСЛУХ дату, время и имя, о которых "
    "шла речь, и предложи соединить с сотрудником, чтобы это проверить. "
    "НЕ обещай перезвонить или вернуться с подтверждением — этого никто не сделает."
)


def write_key(tool_name: str, arguments: dict[str, Any]) -> str:
    payload = orjson.dumps({"tool": tool_name, "args": arguments}, option=orjson.OPT_SORT_KEYS)
    return hashlib.sha256(payload).hexdigest()


@dataclass
class WriteLedger:
    """Per-call record of what has already been written to the customer's systems."""

    max_writes: int = MAX_WRITES_PER_CALL
    max_unknown: int = MAX_UNKNOWN_CALLS_PER_CALL
    replays: dict[str, str] = field(default_factory=dict)
    unconfirmed: set[str] = field(default_factory=set)
    pending: dict[str, asyncio.Future] = field(default_factory=dict)
    charged_as_write: dict[str, bool] = field(default_factory=dict)
    writes: int = 0
    unknown_calls: int = 0

    def replay_of(self, key: str) -> str | None:
        return self.replays.get(key)

    def outcome_unknown(self, key: str) -> bool:
        return key in self.unconfirmed

    def settle_unknown(self, key: str, text: str) -> None:
        self.unconfirmed.add(key)
        self.settle(key, True, text)

    def in_flight(self, key: str) -> asyncio.Future | None:
        return self.pending.get(key)

    def at_cap(self, declared_write: bool) -> bool:
        if declared_write:
            return self.writes >= self.max_writes
        return self.unknown_calls >= self.max_unknown

    def cap_message(self, declared_write: bool) -> str:
        return CAP_REACHED_MESSAGE if declared_write else UNKNOWN_CAP_REACHED_MESSAGE

    def reserve(self, key: str, declared_write: bool) -> None:
        self.charged_as_write[key] = declared_write
        if declared_write:
            self.writes += 1
        else:
            self.unknown_calls += 1
        self.pending[key] = asyncio.get_running_loop().create_future()

    def _refund(self, key: str) -> None:
        if self.charged_as_write.pop(key, True):
            self.writes = max(0, self.writes - 1)
        else:
            self.unknown_calls = max(0, self.unknown_calls - 1)

    def settle(self, key: str, wrote: bool, text: str) -> None:
        if wrote:
            self.replays[key] = text
            self.charged_as_write.pop(key, None)
        else:
            self._refund(key)
        if (future := self.pending.pop(key, None)) is not None and not future.done():
            future.set_result(text if wrote else None)

    def abandon(self, key: str) -> None:
        self._refund(key)
        if (future := self.pending.pop(key, None)) is not None and not future.done():
            future.set_result(None)
