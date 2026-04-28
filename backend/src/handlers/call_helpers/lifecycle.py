import asyncio
import logging
import time

from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.messages import MessageBuilder

logger = logging.getLogger(__name__)


class CallLifecycleManager:
    def __init__(self, call_handler):
        self.handler = call_handler

    async def request_hangup(self):
        if self.handler.hangup_state.requested:
            return

        self.handler.hangup_state.requested = True
        self.handler.hangup_state.request_time_monotonic = time.monotonic()
        self.handler.hangup_state.attempts += 1
        logger.info(
            f"Hangup requested for call {self.handler.call_id} "
            f"(attempt {self.handler.hangup_state.attempts}/{self.handler.hangup_state.max_attempts})"
        )

        await self.handler.update_call_messages(
            MessageBuilder.hangup_request_message(self.handler.hangup_state.attempts)
        )
        self.handler.tasks.hangup_playback = asyncio.create_task(self.wait_for_playback_then_hangup())

    async def wait_for_playback_then_hangup(self):
        try:
            deadline = time.monotonic() + TIMEOUTS.HANGUP_GRACE_PERIOD

            # Polling mark_queue (mutated by external websocket handler) against a deadline —
            # asyncio.Event would need refactor of the producer; polling is the right shape here.
            while self.handler.state.mark_queue and time.monotonic() < deadline:
                await asyncio.sleep(TIMEOUTS.AUDIO_PLAYBACK_POLL_INTERVAL)

            while (
                time.monotonic() - self.handler.hangup_state.last_audio_out_monotonic
            ) < TIMEOUTS.AUDIO_DRAIN_GRACE and time.monotonic() < deadline:
                await asyncio.sleep(TIMEOUTS.AUDIO_PLAYBACK_POLL_INTERVAL)
        except Exception:
            logger.debug(f"Error during hangup grace period for call {self.handler.call_id}")

        logger.info(f"Hangup timeout reached for call {self.handler.call_id}, proceeding with termination")

        termination_success = await self.terminate_call()

        if (
            not termination_success
            and self.handler.hangup_state.attempts < self.handler.hangup_state.max_attempts
            and not self.handler.state.finalized
        ):
            logger.warning(f"Hangup failed for call {self.handler.call_id}, retrying in {TIMEOUTS.HANGUP_RETRY_DELAY}s")
            await asyncio.sleep(TIMEOUTS.HANGUP_RETRY_DELAY)
            self.handler.hangup_state.requested = False
            await self.request_hangup()
            return

        await self.close_connections()
        await self.handler.finalize_call_once()

    async def close_connections(self):
        try:
            if self.handler.provider_ws:
                logger.info(f"Closing provider WebSocket for call {self.handler.call_id}")
                await self.handler.provider_ws.close()
        except Exception:
            logger.exception("Error closing provider WebSocket")

        try:
            if self.handler.websocket:
                logger.info(f"Closing telephony WebSocket for call {self.handler.call_id}")
                await self.handler.websocket.close()
        except Exception:
            logger.exception("Error closing telephony WebSocket")

    async def terminate_call(self) -> bool:
        call_sid = self.handler.call.call_sid
        if not call_sid:
            logger.warning("No call SID available, cannot terminate call")
            return False

        logger.info(f"Terminating call {call_sid}")
        success = await self.handler.telephony_control.terminate_call(call_sid)

        if success:
            logger.info(f"Successfully terminated call {call_sid}")
            await self.handler.update_call_messages(MessageBuilder.call_terminated_message(call_sid))
        else:
            await self.handler.update_call_messages(MessageBuilder.termination_error_message("Termination failed"))

        return success

    async def enforce_max_call_length(self):
        try:
            max_seconds = self.handler.assistant_config.max_duration_seconds
            logger.debug(f"Max call duration set to {max_seconds} seconds for call {self.handler.call_id}")
            await asyncio.sleep(max_seconds)

            if not self.handler.state.finalized:
                logger.info(f"Maximum call length reached for call {self.handler.call_id}")
                await self.handler.update_call_messages(MessageBuilder.max_length_reached_message())
                await self.terminate_call()
                await self.close_connections()
                await self.handler.finalize_call_once()
        except Exception:
            logger.exception(f"Error in max call length enforcement for call {self.handler.call_id}")

    async def master_failsafe_termination(self, delay_seconds: int):
        try:
            logger.debug(f"Master failsafe armed for call {self.handler.call_id}, triggers in {delay_seconds}s")
            await asyncio.sleep(delay_seconds)

            if not self.handler.state.finalized:
                logger.warning(f"Master failsafe triggered for call {self.handler.call_id} - force terminating")
                await self.handler.update_call_messages(MessageBuilder.emergency_failsafe_message())
                await self.terminate_call()
                await self.close_connections()
                await self.handler.finalize_call_once()
        except Exception:
            logger.exception(f"Error in master failsafe termination for call {self.handler.call_id}")
