import asyncio
import copy

from src.enums.billing import CostCategoryEnum
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.response_lifecycle import ReplyRequestOrigin
from tests.e2e.fake_yandex import FakeYandex, SessionShape


class NativeHost:
    def __init__(self) -> None:
        self.clock = ConversationClock()
        self._cp_label = "native-e2e-seam"
        self._cp_conversation_cost_category = CostCategoryEnum.PLAYGROUND
        self.origin = ReplyRequestOrigin(0, 0)
        self.history: list[dict] = []
        self.costs: list[tuple] = []
        self.provider_ws = None
        self._cp_vector_store_id = None
        self.committed_inputs: list[str] = []

    def _cp_reply_request_origin(self):
        return self.origin

    def _cp_turn_settled(self):
        return False

    def _cp_composed_reply_is_current(self, response_id):
        return True

    def _cp_composed_input_pending(self):
        return False

    async def _cp_admit_composed_reply(self, response_id, settled_at_request):
        return self.origin

    async def _cp_composed_route(self, response_id):
        return None

    def _cp_first_answer_unit(self, response_id, text):
        return text

    def _cp_composed_context(self, generation, anchored):
        return [*copy.deepcopy(self.history), *(item for entry in anchored for item in entry.items)]

    async def _cp_composed_evidence(self):
        return None

    def _cp_composed_action_state(self):
        return {"callback_confirmation": None, "callback_awaiting_caller": False, "callback_read_back": None}

    def _cp_history_length(self):
        return len(self.history)

    def _cp_bind_caller_input(self, identity):
        self.committed_inputs.append(identity)

    def _cp_prepare_input_knowledge(self, session, transcript, prepared):
        return None

    def _cp_record_vendor_cost(self, category, model, units, detail, known):
        self.costs.append((category, model, units, detail, known))


class NativeHarness:
    def __init__(self, fake: FakeYandex) -> None:
        self.fake = fake
        self.host = NativeHost()
        self.provider = CascadeProvider()
        self.session = None
        self.pump = None
        self.events: list[dict] = []
        self.incoming: asyncio.Queue = asyncio.Queue()

    async def start(self, shape: SessionShape, tools: list[dict]) -> None:
        self.fake.configure(shape)
        self.session = await self.provider.open_session(self.host)
        self.host.provider_ws = self.session
        self.pump = asyncio.create_task(self.receive())
        await self.session.send(
            {
                "type": "session.update",
                "session": {
                    "instructions": "Отвечай кратко",
                    "voice": "sofia",
                    "amplua": "casual",
                    "tools": tools,
                    "assistant": {"name": "Тест", "scope": "общие вопросы"},
                },
            }
        )

    async def receive(self) -> None:
        async for event in self.session:
            if event["type"] == "conversation.item.input_audio_transcription.completed" and event["transcript"]:
                self.host.history.append({"role": "user", "content": event["transcript"]})
            self.events.append(event)
            self.incoming.put_nowait(event)

    async def until(self, kind: str) -> dict:
        async with asyncio.timeout(10):
            while True:
                event = await self.incoming.get()
                if event["type"] == kind:
                    return event

    async def caller(self, pcm: bytes) -> None:
        self.host.origin = ReplyRequestOrigin(0, self.host.origin.caller_turn + 1)
        for start in range(0, len(pcm), 960):
            await self.provider.send_audio(self.session, pcm[start : start + 960])
        await self.session.send({"type": "input_audio_buffer.commit"})
        await self.session.send({"type": "response.create"})

    async def close(self) -> None:
        if self.session is not None:
            await self.session.close()
        if self.pump is not None:
            await asyncio.wait_for(self.pump, 2)
