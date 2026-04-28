import asyncio
import logging
import time

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.enums.telephony import CallStatusEnum, TwilioCallStatusEnum
from src.handlers.call_helpers.constants import SHUTDOWN
from src.infrastructure.twilio import get_twilio_client
from src.models.call import Call

logger = logging.getLogger(__name__)


class ShutdownManager:
    def __init__(self, shutdown_event: asyncio.Event, session_maker: async_sessionmaker):
        self.shutdown_event = shutdown_event
        self.session_maker = session_maker

    async def _count_active_calls(self) -> int:
        async with self.session_maker() as db:
            result = await db.execute(
                select(func.count())
                .select_from(Call)
                .where(
                    Call.status == CallStatusEnum.PROCESSING,
                )
            )
            return result.scalar() or 0

    async def _terminate_all_calls(self) -> int:
        terminated = 0
        async with self.session_maker() as db:
            result = await db.execute(select(Call).where(Call.status == CallStatusEnum.PROCESSING))
            active_calls = result.scalars().all()

            if not active_calls:
                return 0

            client = get_twilio_client()
            for call in active_calls:
                try:
                    if call.call_sid:
                        logger.info(f"Force terminating Twilio call {call.call_sid}")
                        await client.calls(call.call_sid).update_async(status=TwilioCallStatusEnum.COMPLETED)
                        terminated += 1
                except Exception:
                    logger.exception(f"Error terminating call {call.id}")

        return terminated

    async def graceful_shutdown(self) -> None:
        logger.info("Starting graceful shutdown...")

        # Set shutdown flag - health check will now return 503.
        self.shutdown_event.set()
        logger.info("Shutdown flag set - no new requests will be accepted")

        # Wait for active calls to drain naturally.
        # If the DB is already gone (container stopped first), skip draining.
        start_time = time.time()
        try:
            initial_count = await self._count_active_calls()
        except Exception:
            logger.info("Database unavailable during shutdown - skipping call drain")
            return

        if initial_count > 0:
            logger.info(f"Waiting for {initial_count} active calls to complete (timeout: {SHUTDOWN.DRAIN_TIMEOUT}s)...")

            try:
                while time.time() - start_time < SHUTDOWN.DRAIN_TIMEOUT:
                    active_count = await self._count_active_calls()
                    if active_count == 0:
                        elapsed = time.time() - start_time
                        logger.info(f"All calls drained successfully in {elapsed:.1f}s")
                        break

                    elapsed = time.time() - start_time
                    remaining = SHUTDOWN.DRAIN_TIMEOUT - elapsed
                    logger.info(f"Draining: {active_count} calls remaining, {remaining:.0f}s until force termination")
                    await asyncio.sleep(SHUTDOWN.DRAIN_CHECK_INTERVAL)
                else:
                    # Timeout reached - force terminate remaining calls.
                    remaining_count = await self._count_active_calls()
                    if remaining_count > 0:
                        logger.warning(f"Drain timeout reached. Force terminating {remaining_count} remaining calls...")
                        terminated = await self._terminate_all_calls()
                        logger.info(f"Force terminated {terminated} calls")
            except Exception:
                logger.info("Database unavailable during drain - skipping")

        logger.info("Graceful shutdown completed")
