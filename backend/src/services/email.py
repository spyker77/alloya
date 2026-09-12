import logging
from datetime import datetime
from html import escape as html_escape
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from src.config import CONFIG
from src.enums.common import WorkspaceRoleEnum
from src.enums.telephony import CallDirectionEnum, MessageKindEnum, SentimentEnum, SpeakerEnum
from src.infrastructure.email import send_email
from src.utils.text_utils import pluralize_ru
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)
EMAIL_PALETTE = {
    "fg": "#0C0A0C",
    "bg": "#FCFBFC",
    "card": "#ffffff",
    "muted": "#615B61",
    "border": "#E3E0E3",
    "primary": "#D83CE3",
    "primary_strong": "#8F0099",
    "accent": "#4158FA",
}
EMAIL_DARK_PALETTE = {
    "fg": "#F9F8F9",
    "bg": "#080708",
    "card": "#0F0C0F",
    "muted": "#A39BA4",
    "border": "#252025",
    "primary_strong": "#FCB3FF",
}


TEMPLATE_DIR = Path(__file__).parent.parent / "templates" / "email"
JINJA_ENV = Environment(loader=FileSystemLoader(TEMPLATE_DIR), autoescape=True, undefined=StrictUndefined)
JINJA_ENV.globals.update(palette=EMAIL_PALETTE, dark_palette=EMAIL_DARK_PALETTE)


RU_MONTHS_GENITIVE = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)

DIRECTION_RU = {
    CallDirectionEnum.INCOMING: "Входящий",
    CallDirectionEnum.OUTGOING: "Исходящий",
}
WORKSPACE_ROLE_RU = {
    WorkspaceRoleEnum.OWNER: "Владелец",
    WorkspaceRoleEnum.ADMIN: "Администратор",
    WorkspaceRoleEnum.MEMBER: "Участник",
    WorkspaceRoleEnum.VIEWER: "Наблюдатель",
}
SPEAKER_PRESENTATION = {
    SpeakerEnum.CALLER: ("user", "Клиент"),
    SpeakerEnum.ASSISTANT: ("assistant", "Ассистент"),
    SpeakerEnum.OPERATOR: ("operator", "Человек"),
}
SENTIMENT_RU: dict[str, str] = {
    SentimentEnum.POSITIVE.value: "Позитивное",
    SentimentEnum.NEUTRAL.value: "Нейтральное",
    SentimentEnum.NEGATIVE.value: "Негативное",
}


def _render(template_name: str, context: dict[str, Any]) -> str:
    template = JINJA_ENV.get_template(template_name)
    return template.render(
        entity_name=CONFIG.PUBLIC_LEGAL_ENTITY_NAME,
        privacy_url=CONFIG.PRIVACY_URL,
        logo_url=CONFIG.BRAND_MARK_URL,
        support_email=CONFIG.EMAIL_SUPPORT,
        **context,
    )


def _format_duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} с"
    minutes = seconds // 60
    remaining_seconds = seconds % 60
    if remaining_seconds:
        return f"{minutes} мин {remaining_seconds} с"
    return f"{minutes} мин"


def _format_ru_datetime(dt: datetime, tz: str) -> str:
    local = dt.astimezone(ZoneInfo(tz))
    month = RU_MONTHS_GENITIVE[local.month - 1]
    return f"{local.day} {month} {local.year}, {local.strftime('%H:%M')}"


def _format_ru_date(dt: datetime, tz: str) -> str:
    local = dt.astimezone(ZoneInfo(tz))
    month = RU_MONTHS_GENITIVE[local.month - 1]
    return f"{local.day} {month} {local.year}"


async def send_transcript_email(
    to_emails: list[str],
    call_id: UUID,
    assistant_name: str,
    direction: str,
    counterparty_number: str,
    duration: int,
    call_date: datetime,
    summary: str | None,
    sentiment: SentimentEnum | None,
    messages: list[dict],
    recording_url: str | None = None,
) -> bool:
    if not to_emails:
        return False

    formatted_messages = []
    group = None
    for message in messages:
        speaker = message["speaker"]
        if message["kind"] != MessageKindEnum.SPEECH or speaker not in SPEAKER_PRESENTATION:
            group = None
            continue
        content = message["content"].strip()

        if not content:
            continue

        role_class, role_display = SPEAKER_PRESENTATION[speaker]
        if group is not None and group["role"] == role_class:
            group["raw_content"] += "\n\n" + content
        else:
            group = {"role": role_class, "role_display": role_display, "raw_content": content}
            formatted_messages.append(group)

    for message in formatted_messages:
        message["content_lines"] = message.pop("raw_content").split("\n")

    formatted_direction = DIRECTION_RU[CallDirectionEnum(direction)]
    formatted_call_date = _format_ru_datetime(call_date, CONFIG.TIMEZONE)
    formatted_duration = _format_duration(duration)

    sentiment_label = SENTIMENT_RU[sentiment.value] if sentiment else None

    html = _render(
        "call_details.html",
        {
            "assistant_name": assistant_name,
            "direction": formatted_direction,
            "counterparty_number": counterparty_number,
            "duration": formatted_duration,
            "call_date": formatted_call_date,
            "summary": summary,
            "sentiment_label": sentiment_label,
            "messages": formatted_messages,
            "recording_url": recording_url,
            "call_url": CONFIG.call_url(call_id),
        },
    )

    subject = f"Детали звонка: {counterparty_number} ({formatted_duration}) · аллоя"

    return await send_email(to=to_emails, subject=subject, html=html)


async def send_invitation_email(
    to_email: str,
    workspace_name: str,
    inviter_name: str,
    role: str,
    invite_code: str,
    invite_url: str,
    expires_at: datetime | None = None,
    max_uses: int | None = None,
) -> bool:
    formatted_expires_at = _format_ru_date(expires_at, CONFIG.TIMEZONE) if expires_at else None

    html = _render(
        "invitation.html",
        {
            "workspace_name": workspace_name,
            "inviter_name": inviter_name,
            "role": WORKSPACE_ROLE_RU[WorkspaceRoleEnum(role)],
            "invite_code": invite_code,
            "invite_url": invite_url,
            "expires_at": formatted_expires_at,
            "max_uses": max_uses,
            "max_uses_label": pluralize_ru(max_uses or 0, "участник", "участника", "участников"),
        },
    )

    subject = f"Приглашение в команду · {workspace_name} · аллоя"

    return await send_email(to=to_email, subject=subject, html=html)


async def send_daily_digest_email(
    to_emails: list[str],
    workspace_name: str,
    date_range: str,
    total_calls: int,
    total_duration: int,
    avg_duration: int,
    sentiment_positive: int,
    sentiment_neutral: int,
    sentiment_negative: int,
    calls: list[dict],
    dashboard_url: str,
) -> bool:
    if not to_emails:
        return False

    formatted_total_duration = _format_duration(total_duration)
    formatted_avg_duration = _format_duration(avg_duration)

    formatted_calls = [
        {
            "phone_number": c["phone_number"],
            "assistant_name": c["assistant_name"],
            "time": c["time"],
            "duration": _format_duration(c["duration"]),
        }
        for c in calls
    ]

    html = _render(
        "daily_digest.html",
        {
            "workspace_name": workspace_name,
            "date_range": date_range,
            "total_calls": total_calls,
            "total_duration": formatted_total_duration,
            "avg_duration": formatted_avg_duration,
            "sentiment_positive": sentiment_positive,
            "sentiment_neutral": sentiment_neutral,
            "sentiment_negative": sentiment_negative,
            "calls": formatted_calls,
            "dashboard_url": dashboard_url,
        },
    )

    subject = f"Дневная сводка: {total_calls} {pluralize_ru(total_calls, 'звонок', 'звонка', 'звонков')}, {date_range} · аллоя"

    return await send_email(to=to_emails, subject=subject, html=html)


async def send_password_reset_email(to_email: str, reset_url: str, expires_in_minutes: int) -> bool:
    html = _render(
        "password_reset.html",
        {
            "reset_url": reset_url,
            "expires_in_minutes": expires_in_minutes,
            "expiry_label": pluralize_ru(expires_in_minutes, "минуту", "минуты", "минут"),
        },
    )

    subject = "Сброс пароля · аллоя"

    return await send_email(to=to_email, subject=subject, html=html)


async def send_verification_email(to_email: str, verify_url: str, expires_in_hours: int) -> bool:
    html = _render(
        "verify_email.html",
        {
            "verify_url": verify_url,
            "expires_in_hours": expires_in_hours,
            "expiry_label": pluralize_ru(expires_in_hours, "час", "часа", "часов"),
        },
    )

    subject = "Подтвердите почту · аллоя"

    return await send_email(to=to_email, subject=subject, html=html)


async def send_invoice_request_notification(
    to_email: str,
    workspace_id: str,
    workspace_name: str,
    entity_name: str,
    tax_id: str,
    contact_email: str,
    requester_email: str,
) -> bool:
    workspace_label = html_escape(workspace_name)
    entity_label = html_escape(entity_name)
    tax_id_label = html_escape(tax_id)
    contact_label = html_escape(contact_email)
    requester_label = html_escape(requester_email)

    html = (
        "<p>Рабочее пространство запросило счёт для оплаты по безналу.</p>"
        "<ul>"
        f"<li><b>Рабочее пространство:</b> {workspace_label} ({workspace_id})</li>"
        f"<li><b>Юр. лицо:</b> {entity_label}</li>"
        f"<li><b>Налоговый ID:</b> {tax_id_label}</li>"
        f"<li><b>Контакт для счёта:</b> {contact_label}</li>"
        f"<li><b>Запросил:</b> {requester_label}</li>"
        "</ul>"
        "<p>Дальнейшие действия: выставить счёт через банк-эквайер, затем после поступления оплаты запустить "
        "<code>docker compose exec backend python -m scripts.activate_wire_payment</code>.</p>"
    )

    subject = f"[аллоя ops] Запрос счёта · {workspace_name}"
    return await send_email(to=to_email, subject=subject, html=html)


async def send_contact_form_notification(to_email: str, sender_name: str, sender_email: str, message: str) -> bool:
    name_label = html_escape(sender_name)
    email_label = html_escape(sender_email)
    message_label = html_escape(message).replace("\n", "<br>")

    html = (
        f"<p>Новое сообщение с контактной формы на {CONFIG.EMAIL_DOMAIN}:</p>"
        "<ul>"
        f"<li><b>От:</b> {name_label} &lt;{email_label}&gt;</li>"
        "</ul>"
        "<p><b>Сообщение:</b></p>"
        f'<blockquote style="border-left:3px solid #ccc;padding-left:12px;color:#333">{message_label}</blockquote>'
        f'<p>Ответить напрямую: <a href="mailto:{email_label}">{email_label}</a>.</p>'
    )

    subject = f"[аллоя ops] Контактная форма: {sender_name}"
    return await send_email(to=to_email, subject=subject, html=html)


async def send_fraud_alert_email(
    to_email: str,
    call_id: str,
    workspace_id: str,
    severity: str,
    categories: list[str],
    evidence: str,
    dashboard_url: str,
) -> bool:
    cats = html_escape(", ".join(categories)) or "—"
    ev = html_escape(evidence) or "—"
    html = (
        f"<p>⚠️ Звонок помечен как потенциально мошеннический (уровень: {html_escape(severity)}).</p>"
        "<ul>"
        f"<li><b>Call ID:</b> {html_escape(call_id)}</li>"
        f"<li><b>Workspace:</b> {html_escape(workspace_id)}</li>"
        f"<li><b>Сигналы:</b> {cats}</li>"
        "</ul>"
        "<p><b>Цитата из разговора:</b></p>"
        f'<blockquote style="border-left:3px solid #c00;padding-left:12px;color:#333">{ev}</blockquote>'
        f'<p><a href="{html_escape(dashboard_url)}">Открыть звонок</a> — проверьте и при подтверждении '
        "заблокируйте аккаунт согласно условиям использования.</p>"
    )
    subject = f"[аллоя ops] ⚠️ Подозрение на мошенничество ({severity})"
    return await send_email(to=to_email, subject=subject, html=html)


async def send_stuck_external_deletions_email(to_email: str, rows: list) -> bool:
    items = "".join(
        f"<li><b>{html_escape(row.kind.value)}</b> {html_escape(row.reference)} — workspace {html_escape(str(row.workspace_id))}, "
        f"попыток: {row.attempts}, последняя ошибка: {html_escape(row.last_error or '—')}</li>"
        for row in rows
    )
    html = (
        f"<p>⚠️ {len(rows)} внешних объектов не удаляются после нескольких попыток. Данные владельца уже удалены из базы; "
        "эти объекты остаются у провайдера и требуют ручного вмешательства (152-ФЗ ст. 21).</p>"
        f"<ul>{items}</ul>"
        "<p>Очередь продолжит попытки раз в сутки; удалите объект вручную или почините доступ.</p>"
    )
    subject = f"[аллоя ops] ⚠️ Зависшее удаление внешних данных ({len(rows)})"
    return await send_email(to=to_email, subject=subject, html=html)


async def send_invoice_issued_email(to_email: str, workspace_name: str, entity_name: str, invoice_number: str) -> bool:
    html = _render(
        "invoice_issued.html",
        {
            "workspace_name": workspace_name,
            "customer_entity_name": entity_name,
            "invoice_number": invoice_number,
        },
    )

    subject = f"Счёт {invoice_number} выставлен · аллоя"
    return await send_email(to=to_email, subject=subject, html=html)


async def send_erasure_confirmation_email(
    to_email: str,
    workspace_name: str,
    phone_number: str,
    requested_by: str,
    calls_deleted: int,
    recordings_deleted: int,
    recordings_deferred: int,
    campaigns_scrubbed: int = 0,
) -> bool:
    erasure_date = f"{_format_ru_datetime(utcnow(), 'UTC')} UTC"
    heading = "Удаление данных продолжается" if recordings_deferred else "Удаление данных выполнено"

    html = _render(
        "erasure_confirmation.html",
        {
            "heading": heading,
            "workspace_name": workspace_name,
            "phone_number": phone_number,
            "requested_by": requested_by,
            "erasure_date": erasure_date,
            "calls_deleted": calls_deleted,
            "recordings_deleted": recordings_deleted,
            "recordings_deferred": recordings_deferred,
            "campaigns_scrubbed": campaigns_scrubbed,
        },
    )

    subject = f"{heading}: {workspace_name} · аллоя"

    return await send_email(to=to_email, subject=subject, html=html)


def render_notification_email(subject: str, body_text: str, link: str | None) -> str:
    return _render("notification.html", {"subject": subject, "body_lines": body_text.split("\n"), "link": link})
