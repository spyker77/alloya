import asyncio
import contextlib
import logging

from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.control_plane import MAX_LENGTH_FAREWELL_LINE
from src.handlers.call_helpers.messages import MessageBuilder
from src.handlers.call_helpers.session import TELEPHONY_BYTES_PER_MS

logger = logging.getLogger(__name__)


class CallLifecycleManager:
    def __init__(self, call_handler):
        self.handler = call_handler

    async def request_hangup(self) -> None:
        if self.handler.hangup_state.requested:
            return

        self.handler.hangup_state.requested = True
        self.handler.hangup_state.request_time_monotonic = self.handler.clock.now()
        self.handler.hangup_state.attempts += 1
        logger.info(
            f"Hangup requested for call {self.handler.call_id} "
            f"(attempt {self.handler.hangup_state.attempts}/{self.handler.hangup_state.max_attempts})"
        )

        await self.handler.update_call_messages(
            MessageBuilder.hangup_request_message(self.handler.hangup_state.attempts)
        )
        self.handler.tasks.hangup_playback = asyncio.create_task(self.wait_for_playback_then_hangup())

    async def drain_playback(self) -> None:
        try:
            remaining_s = self.handler.turn.remaining_playback_ms(TELEPHONY_BYTES_PER_MS) / 1000
            deadline = self.handler.clock.now() + max(
                TIMEOUTS.TELEPHONY_HANGUP_GRACE, remaining_s + TIMEOUTS.AUDIO_DRAIN_GRACE
            )

            # Polling marks_pending (mutated by external websocket handler) against a deadline —
            # asyncio.Event would need refactor of the producer; polling is the right shape here.
            while self.handler.state.marks_pending and self.handler.clock.now() < deadline:
                await self.handler.clock.wait(TIMEOUTS.AUDIO_PLAYBACK_POLL_INTERVAL)

            while (
                self.handler.clock.now() - self.handler.hangup_state.last_audio_out_monotonic
            ) < TIMEOUTS.AUDIO_DRAIN_GRACE and self.handler.clock.now() < deadline:
                await self.handler.clock.wait(TIMEOUTS.AUDIO_PLAYBACK_POLL_INTERVAL)
        except Exception as e:
            logger.warning(f"Playback drain poll failed for call {self.handler.call_id}: {e}")

    async def wait_for_playback_then_hangup(self) -> None:
        await self.drain_playback()

        logger.info(f"Hangup timeout reached for call {self.handler.call_id}, proceeding with termination")

        termination_success = await self.terminate_call()

        if (
            not termination_success
            and self.handler.hangup_state.attempts < self.handler.hangup_state.max_attempts
            and not self.handler.state.finalized
        ):
            logger.warning(f"Hangup failed for call {self.handler.call_id}, retrying in {TIMEOUTS.HANGUP_RETRY_DELAY}s")
            await self.handler.clock.wait(TIMEOUTS.HANGUP_RETRY_DELAY)
            self.handler.hangup_state.requested = False
            await self.request_hangup()
            return

        await self.close_connections()

    async def close_connections(self) -> None:
        provider, caller = self.handler.provider_ws, self.handler.websocket
        self.handler.provider_ws = None
        if provider is not None:
            logger.info(f"Closing provider WebSocket for call {self.handler.call_id}")
            with contextlib.suppress(Exception):
                await provider.close()
        if caller is not None:
            logger.info(f"Closing telephony WebSocket for call {self.handler.call_id}")
            with contextlib.suppress(Exception):
                await caller.close()

    async def terminate_call(self) -> bool:
        call_sid = self.handler.call.call_sid
        if not call_sid:
            logger.warning("No call SID available, cannot terminate call")
            return False

        logger.info(f"Terminating call {call_sid}")
        self.handler.hangup_state.own_teardown = True
        success = await self.handler.telephony_control.terminate_call(call_sid)

        if success:
            logger.info(f"Successfully terminated call {call_sid}")
            await self.handler.update_call_messages(MessageBuilder.call_terminated_message(call_sid))
        else:
            await self.handler.update_call_messages(MessageBuilder.termination_error_message("Termination failed"))

        return success

    async def enforce_max_call_length(self, max_seconds: int):
        try:
            await self.handler.clock.wait(max_seconds)

            if not self.handler.state.finalized:
                logger.info(f"Maximum call length reached for call {self.handler.call_id}")
                await self.handler.update_call_messages(MessageBuilder.max_length_reached_message())
                with contextlib.suppress(Exception):
                    await self.handler._cp_play_reengagement(MAX_LENGTH_FAREWELL_LINE)
                await self.terminate_call()
                await self.close_connections()
        except Exception:
            logger.exception(f"Error in max call length enforcement for call {self.handler.call_id}")

    async def master_failsafe_termination(self, delay_seconds: int):
        try:
            await self.handler.clock.wait(delay_seconds)

            if not self.handler.state.finalized:
                logger.warning(f"Master failsafe triggered for call {self.handler.call_id} - force terminating")
                await self.handler.update_call_messages(MessageBuilder.emergency_failsafe_message())
                await self.terminate_call()
                await self.close_connections()
        except Exception:
            logger.exception(f"Error in master failsafe termination for call {self.handler.call_id}")
