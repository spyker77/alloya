import asyncio
import logging
import re
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute
from pydantic.json_schema import models_json_schema

from src.ai.models import MODEL_REGISTRY, REALTIME_TO_CHAT_MODEL, ModelKind
from src.api.analytics import router as analytics_router
from src.api.api_keys import router as api_keys_router
from src.api.assistants import router as assistants_router
from src.api.auth import router as auth_router
from src.api.billing import router as billing_router
from src.api.calls import router as calls_router
from src.api.campaigns import router as campaigns_router
from src.api.compliance import router as compliance_router
from src.api.contact import router as contact_router
from src.api.health import router as health_router
from src.api.integration_webhooks import router as integration_webhooks_router
from src.api.integrations import router as integrations_router
from src.api.knowledge import router as knowledge_router
from src.api.live import router as live_router
from src.api.mcp import router as mcp_router
from src.api.notification_webhooks import router as notification_webhooks_router
from src.api.notifications import router as notifications_router
from src.api.partner import router as partner_router
from src.api.payment_webhook import router as payment_webhook_router
from src.api.phone_numbers import router as phone_numbers_router
from src.api.playground import router as playground_router
from src.api.roles import router as roles_router
from src.api.teams import router as teams_router
from src.api.users import router as users_router
from src.api.voices import router as voices_router
from src.api.webhook import router as webhook_router
from src.api.webhooks import router as webhooks_router
from src.api.workspaces import router as workspaces_router
from src.config import CONFIG
from src.enums.assistant import ModelProviderEnum, VoiceEngineEnum
from src.handlers.call_helpers.endpointer import require_manual_turns_servable
from src.handlers.drain_token import issue_drain_token
from src.handlers.shutdown import ShutdownManager
from src.infrastructure.db import async_session_maker
from src.infrastructure.numbers.factory import close_exolve_http_client
from src.infrastructure.redis import close_redis_pool
from src.infrastructure.sentry import init_sentry
from src.infrastructure.speechkit import close_tts_channels
from src.infrastructure.storage import close_storage, init_storage
from src.logging_config import route_uvicorn_to_root, setup_logging
from src.mcp_server import build_mcp_app, telephony_mcp
from src.middleware import (
    CALL_LIST_BYTES_PER_CONTACT,
    DEFAULT_MAX_BODY_BYTES,
    MULTIPART_OVERHEAD_BYTES,
    BodySizeLimitMiddleware,
    setup_exception_handlers,
)
from src.schemas.campaign import MAX_CALL_LIST_CONTACTS
from src.schemas.live_events import live_event_models
from src.services.assistant import MAX_AVATAR_SIZE
from src.services.demo import ensure_demo_assistant
from src.services.knowledge import MAX_FILE_SIZE
from src.services.live import LiveConnectionManager
from src.services.mcp_client import close_mcp_http_clients
from src.services.plan_catalog import reconcile_plan_catalog
from src.taskiq import broker

setup_logging()

logger = logging.getLogger(__name__)

shutdown_event = asyncio.Event()


def verify_realtime_model() -> None:
    if CONFIG.VOICE_ENGINE is VoiceEngineEnum.CASCADE:
        model = MODEL_REGISTRY.get(CONFIG.VOICE_ANSWER_MODEL)
        if model is None or model.provider is not ModelProviderEnum.YANDEX or model.kind is not ModelKind.CHAT:
            raise RuntimeError("VOICE_ANSWER_MODEL must name a registered Yandex chat model")
    if CONFIG.REALTIME_MODEL not in MODEL_REGISTRY:
        raise RuntimeError(f"REALTIME_MODEL '{CONFIG.REALTIME_MODEL}' is not in MODEL_REGISTRY")
    if CONFIG.REALTIME_MODEL not in REALTIME_TO_CHAT_MODEL:
        raise RuntimeError(f"REALTIME_MODEL '{CONFIG.REALTIME_MODEL}' has no off-band chat model mapping")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    verify_realtime_model()
    init_sentry()

    if not broker.is_worker_process:
        route_uvicorn_to_root()
        await broker.startup()

    await init_storage()

    if not broker.is_worker_process:
        await reconcile_plan_catalog()

    if not broker.is_worker_process:
        app.state.demo_assistant = await ensure_demo_assistant()
    else:
        app.state.demo_assistant = None

    if not broker.is_worker_process:
        await asyncio.to_thread(require_manual_turns_servable)

    live_manager = LiveConnectionManager()
    await live_manager.start()

    shutdown_manager = ShutdownManager(shutdown_event, async_session_maker)

    app.state.live_manager = live_manager
    app.state.shutdown_manager = shutdown_manager
    app.state.shutdown_event = shutdown_event
    app.state.drain_token = issue_drain_token()

    async with AsyncExitStack() as stack:
        if not broker.is_worker_process:
            await stack.enter_async_context(telephony_mcp.session_manager.run())
        yield

    await close_mcp_http_clients()
    await shutdown_manager.graceful_shutdown()
    await live_manager.stop()

    await close_tts_channels()
    await close_redis_pool()
    await close_exolve_http_client()
    await close_storage()

    if not broker.is_worker_process:
        await broker.shutdown()

    logger.info("Application shutdown complete")


def _operation_id(route: APIRoute) -> str:
    return route.name


app = FastAPI(
    title="аллоя API",
    description=(
        "REST API платформы голосовых ИИ-ассистентов «Аллоя». Позволяет управлять "
        "ассистентами, номерами, звонками и кампаниями, загружать базу знаний, "
        "подключать интеграции, получать аналитику и управлять биллингом. "
        "Аутентификация — по API-ключу в заголовке `X-API-Key` или по JWT в "
        "`Authorization: Bearer <token>`."
    ),
    version=CONFIG.APP_VERSION,
    swagger_ui_parameters={"defaultModelsExpandDepth": -1},
    debug=CONFIG.DEBUG,
    lifespan=lifespan,
    generate_unique_id_function=_operation_id,
)

app.add_middleware(
    BodySizeLimitMiddleware,
    default_limit=DEFAULT_MAX_BODY_BYTES,
    route_limits=(
        (re.compile(r"^/api/campaigns(/|$)"), MAX_CALL_LIST_CONTACTS * CALL_LIST_BYTES_PER_CONTACT),
        (re.compile(r"^/api/knowledge(/|$)"), MAX_FILE_SIZE + MULTIPART_OVERHEAD_BYTES),
        (re.compile(r"^/api/assistants/[^/]+/avatar$"), MAX_AVATAR_SIZE + MULTIPART_OVERHEAD_BYTES),
    ),
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CONFIG.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

setup_exception_handlers(app)

app.include_router(health_router, include_in_schema=False)

api_router = APIRouter(prefix="/api")
api_router.include_router(auth_router)
api_router.include_router(api_keys_router)
api_router.include_router(users_router)
api_router.include_router(workspaces_router)
api_router.include_router(campaigns_router)
api_router.include_router(assistants_router)
api_router.include_router(voices_router)
api_router.include_router(teams_router)
api_router.include_router(roles_router)
api_router.include_router(calls_router)
api_router.include_router(knowledge_router)
api_router.include_router(integrations_router)
api_router.include_router(mcp_router)
api_router.include_router(phone_numbers_router)
api_router.include_router(analytics_router)
api_router.include_router(billing_router)
api_router.include_router(notifications_router)
api_router.include_router(webhooks_router)
api_router.include_router(compliance_router)
api_router.include_router(partner_router)
api_router.include_router(contact_router)
api_router.include_router(payment_webhook_router, include_in_schema=False)
api_router.include_router(notification_webhooks_router, include_in_schema=False)
api_router.include_router(integration_webhooks_router, include_in_schema=False)
api_router.include_router(webhook_router, include_in_schema=False)
api_router.include_router(playground_router, include_in_schema=False)
api_router.include_router(live_router, include_in_schema=False)

app.include_router(api_router)

_route_openapi = app.openapi


def _openapi_with_live_events() -> dict[str, Any]:
    if app.openapi_schema is None:
        schema = _route_openapi()
        _, definitions = models_json_schema(
            [(model, "serialization") for model in live_event_models()],
            ref_template="#/components/schemas/{model}",
        )
        components = schema.setdefault("components", {}).setdefault("schemas", {})
        for name, definition in definitions["$defs"].items():
            components.setdefault(name, definition)
    return app.openapi_schema


app.openapi = _openapi_with_live_events

app.mount("/mcp", build_mcp_app())
