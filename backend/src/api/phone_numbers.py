import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status

from src.config import CONFIG
from src.dependencies import AssistantSvc, PhoneNumberSvc, VerifiedMember, WorkspaceAdmin, WorkspaceMember
from src.schemas.phone_number import (
    AvailableNumberResponse,
    BalanceRunwayResponse,
    ByocForwardingCreate,
    ByocSipCreate,
    CallSignatureResponse,
    ExternalNumberCreate,
    PhoneNumberListResponse,
    PhoneNumberRentalRequest,
    PhoneNumberResponse,
    PhoneNumberUpdate,
    RentalCatalogResponse,
    RentalCategorySchema,
    RentalRegionSchema,
    SipPasswordRotate,
    SipTestResultSchema,
)
from src.services.assistant import AssistantService
from src.services.billing import compute_balance_runway
from src.services.call_signature import get_platform_call_signature
from src.services.numbers import (
    InsufficientBalanceError,
    NumberManagementError,
    PhoneNumberProvisioningError,
    PlatformNumberProtectedError,
    RentalCategoryUnavailableError,
    RentalRegionNotFoundError,
    UnsupportedCountryError,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/phone-numbers", tags=["phone-numbers"])


async def _require_workspace_assistant(
    assistant_service: AssistantService,
    assistant_id: UUID | None,
    workspace_id: UUID,
) -> None:
    # A number may only be bound to an assistant in the caller's own workspace.
    if assistant_id is not None and not await assistant_service.exists_in_workspace(assistant_id, workspace_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ассистент не найден в этом рабочем пространстве",
        )


@router.get("/rental/catalog")
async def rental_catalog(
    ws: WorkspaceMember,
    phone_service: PhoneNumberSvc,
    country_code: str = Query("RU", min_length=2, max_length=2),
) -> RentalCatalogResponse:
    """Возвращает доступные категории номеров с ценами в копейках для указанной страны."""
    try:
        catalog = await phone_service.list_rental_catalog(country_code.upper())
    except UnsupportedCountryError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Аренда номеров в выбранной стране недоступна",
        ) from exc
    except NumberManagementError as exc:
        logger.warning("Failed to load the rental catalog", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Не удалось получить данные оператора связи. Повторите попытку",
        ) from exc
    return RentalCatalogResponse(
        country_code=catalog.country_code,
        categories=[
            RentalCategorySchema(
                name=c.name,
                title=c.title,
                monthly_fee_minor=c.monthly_fee_minor,
                setup_fee_minor=c.setup_fee_minor,
                requires_regulation=c.requires_regulation,
            )
            for c in catalog.categories
        ],
    )


@router.get("/rental/regions")
async def rental_regions(
    ws: WorkspaceMember,
    phone_service: PhoneNumberSvc,
    country_code: str = Query(..., min_length=2, max_length=2),
    category_name: str = Query(..., min_length=1, max_length=64),
) -> list[RentalRegionSchema]:
    """Возвращает регионы (города/области) для выбранной категории, с уточнённой ценой по региону."""
    try:
        regions = await phone_service.list_rental_regions(country_code.upper(), category_name)
    except UnsupportedCountryError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Аренда номеров в выбранной стране недоступна",
        ) from exc
    except NumberManagementError as exc:
        logger.warning("Failed to load rental regions", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Не удалось получить данные оператора связи. Повторите попытку",
        ) from exc
    return [
        RentalRegionSchema(
            region_id=r.region_id,
            name=r.name,
            monthly_fee_minor=r.monthly_fee_minor,
            setup_fee_minor=r.setup_fee_minor,
        )
        for r in regions
    ]


@router.get("/rental/numbers")
async def rental_numbers(
    ws: WorkspaceMember,
    phone_service: PhoneNumberSvc,
    country_code: str = Query(..., min_length=2, max_length=2),
    category_name: str = Query(..., min_length=1, max_length=64),
    region_id: str = Query(..., min_length=1, max_length=32),
    limit: int = Query(20, ge=1, le=50),
) -> list[AvailableNumberResponse]:
    """Возвращает доступные к аренде номера выбранной категории и региона для выбора конкретного номера."""
    try:
        numbers = await phone_service.list_available_numbers(
            country_code.upper(), category_name, region_id, limit=limit
        )
    except RentalRegionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Выбранный регион не найден в каталоге",
        ) from exc
    except UnsupportedCountryError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Аренда номеров в выбранной стране недоступна",
        ) from exc
    except NumberManagementError as exc:
        logger.warning("Failed to load rentable phone numbers", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Не удалось получить данные оператора связи. Повторите попытку",
        ) from exc
    return [
        AvailableNumberResponse(
            id=n.number_code,
            phone_number=n.e164_number,
            monthly_fee_minor=n.monthly_fee_minor,
            setup_fee_minor=n.setup_fee_minor,
        )
        for n in numbers
    ]


@router.post("/rental", status_code=status.HTTP_201_CREATED)
async def rent_phone_number(
    data: PhoneNumberRentalRequest,
    ws: VerifiedMember,
    phone_service: PhoneNumberSvc,
    assistant_service: AssistantSvc,
) -> PhoneNumberResponse:
    """
    Арендует новый номер у оператора и сразу списывает первую месячную плату
    с баланса рабочего пространства. Минуты тарифа на аренду не расходуются —
    оплата только с баланса. При недостатке средств возвращается 402.
    """
    await _require_workspace_assistant(assistant_service, data.assistant_id, ws.workspace_id)
    try:
        phone = await phone_service.rent_phone_number(data, ws.workspace_id)
    except RentalRegionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Выбранный регион не найден в каталоге",
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Аренда номера недоступна для текущей подписки",
        ) from exc
    except InsufficientBalanceError as e:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=f"Недостаточно средств. Нужно {e.required_minor / 100:.0f} ₽, на балансе {e.available_minor / 100:.0f} ₽. Пополните баланс",
        ) from e
    except RentalCategoryUnavailableError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="В выбранной категории нет свободных номеров. Попробуйте другую категорию или регион",
        ) from e
    except UnsupportedCountryError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Аренда номеров в выбранной стране недоступна",
        ) from exc
    except NumberManagementError as exc:
        logger.warning("Failed to rent a phone number", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Не удалось подключить номер у оператора связи. Повторите попытку",
        ) from exc
    return phone


@router.get("/call-signature")
async def call_signature(ws: WorkspaceMember) -> CallSignatureResponse | None:
    """Возвращает подпись, которую видит вызываемый абонент при звонке с облачных номеров аллоя,
    или `null`, если оператор её ещё не назначил. Для своих SIP-номеров подпись настраивает
    оператор связи клиента, и здесь она не отображается."""
    signature = await get_platform_call_signature(CONFIG.REGION.value)
    if signature is None:
        return None
    return CallSignatureResponse(
        label=signature.label,
        type=signature.type,
        status=signature.status,
        mass_authorized=signature.mass_authorized,
        activated_at=signature.activated_at,
    )


@router.get("/balance-runway")
async def balance_runway(ws: WorkspaceMember) -> BalanceRunwayResponse:
    """Возвращает текущий баланс, ежемесячный расход на номера и оценочный остаток ресурса."""
    runway = await compute_balance_runway(ws.workspace_id)
    return BalanceRunwayResponse(
        balance_minor=runway.balance_minor,
        monthly_burn_minor=runway.monthly_burn_minor,
        months_remaining=runway.months_remaining,
        days_remaining=runway.days_remaining,
    )


@router.post("/byoc/forwarding", status_code=status.HTTP_201_CREATED)
async def attach_byoc_forwarding(
    data: ByocForwardingCreate,
    ws: VerifiedMember,
    phone_service: PhoneNumberSvc,
    assistant_service: AssistantSvc,
) -> PhoneNumberResponse:
    """
    Подключает существующий номер клиента через переадресацию: мы выдаём
    номер-приёмник у оператора, клиент настраивает у своего оператора
    безусловную переадресацию (``**21*<номер-приёмник>#`` для МТС / Билайн /
    Мегафон / Tele2). Входящие звонки на маркетинговый номер начинают
    обрабатываться ассистентом. Исходящих с этого номера нет — он только
    для входящих. Стоимость номера-приёмника списывается ежемесячно с
    баланса; при недостатке средств — 402.
    """
    await _require_workspace_assistant(assistant_service, data.assistant_id, ws.workspace_id)
    try:
        phone = await phone_service.attach_byoc_forwarding(data, ws.workspace_id)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Переадресация недоступна для текущей подписки",
        ) from exc
    except InsufficientBalanceError as e:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail=f"Недостаточно средств. Нужно {e.required_minor / 100:.0f} ₽, на балансе {e.available_minor / 100:.0f} ₽. Пополните баланс",
        ) from e
    except RentalCategoryUnavailableError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="В выбранной категории нет свободных номеров. Попробуйте другую категорию или регион",
        ) from e
    except UnsupportedCountryError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Аренда номеров в выбранной стране недоступна",
        ) from exc
    except NumberManagementError as exc:
        logger.warning("Failed to attach a forwarding number", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Не удалось подключить номер у оператора связи. Повторите попытку",
        ) from exc
    return phone


@router.post("/byoc/sip", status_code=status.HTTP_201_CREATED)
async def attach_byoc_sip(
    data: ByocSipCreate,
    ws: WorkspaceMember,
    phone_service: PhoneNumberSvc,
    assistant_service: AssistantSvc,
) -> PhoneNumberResponse:
    """
    Подключает SIP-транк клиента: его существующий номер начинает звонить
    в нашего ассистента без переноса. На время регистрации номер в статусе
    ``provisioning``; при отказе провайдера переходит в ``failed`` с
    диагностическим сообщением в ``last_test_result.reason``.
    """
    if await phone_service.check_phone_number_exists(data.phone_number):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Номер телефона {data.phone_number} уже зарегистрирован",
        )

    await _require_workspace_assistant(assistant_service, data.assistant_id, ws.workspace_id)
    phone = await phone_service.attach_byoc_sip(data, ws.workspace_id)
    return phone


@router.post("/byoc/external", status_code=status.HTTP_201_CREATED)
async def register_external_number(
    data: ExternalNumberCreate,
    ws: WorkspaceMember,
    phone_service: PhoneNumberSvc,
    assistant_service: AssistantSvc,
) -> PhoneNumberResponse:
    """Регистрирует уже подключённый внешний номер для обработки входящих звонков ассистентом (без аренды)."""
    if await phone_service.check_phone_number_exists(data.phone_number):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Номер телефона {data.phone_number} уже зарегистрирован",
        )

    await _require_workspace_assistant(assistant_service, data.assistant_id, ws.workspace_id)
    return await phone_service.register_external_number(data, ws.workspace_id)


@router.post("/{phone_number_id}/retry")
async def retry_byoc_sip(
    phone_number_id: UUID,
    ws: WorkspaceMember,
    phone_service: PhoneNumberSvc,
) -> PhoneNumberResponse:
    """
    Перезапускает подключение SIP-транка с уже сохранёнными параметрами:
    клиент исправил настройки на своей стороне (пароль, межсетевой экран)
    и хочет повторить попытку без повторного ввода всей формы. Старая
    регистрация автоматически снимается до новой попытки. Результат —
    обновлённая запись со статусом ``active`` или ``failed``.
    """
    phone = await phone_service.retry_attach_byoc_sip(phone_number_id, ws.workspace_id)
    if phone is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Номер телефона не найден или не относится к BYOC SIP",
        )
    return phone


@router.post("/{phone_number_id}/sip-password")
async def rotate_sip_password(
    phone_number_id: UUID,
    data: SipPasswordRotate,
    ws: WorkspaceMember,
    phone_service: PhoneNumberSvc,
) -> PhoneNumberResponse:
    """
    Обновляет SIP-пароль и переподключает транк к провайдеру с новым
    значением. Используется при ротации учётных данных у оператора —
    избавляет клиента от удаления и повторного создания номера.
    """
    phone = await phone_service.rotate_sip_password(phone_number_id, ws.workspace_id, data.sip_password)
    if phone is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Номер телефона не найден или не относится к BYOC SIP",
        )
    return phone


@router.post("/{phone_number_id}/test")
async def test_phone_number(
    phone_number_id: UUID,
    ws: WorkspaceMember,
    phone_service: PhoneNumberSvc,
) -> SipTestResultSchema:
    """Проверяет, что SIP-транк BYOC-номера настроен корректно (проверка наличия
    конфигурации, без реального звонка). Результат сохраняется, чтобы интерфейс
    мог показать причину сбоя без повторного запроса."""
    result = await phone_service.test_byoc_sip(phone_number_id, ws.workspace_id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Номер телефона не найден или не относится к BYOC SIP",
        )
    return SipTestResultSchema(succeeded=result.succeeded, reason=result.reason)


@router.get("")
async def list_phone_numbers(
    ws: WorkspaceMember,
    phone_service: PhoneNumberSvc,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
) -> PhoneNumberListResponse:
    """Возвращает постраничный список номеров рабочего пространства с их привязками к ассистентам и статусами."""
    items, total = await phone_service.list_phone_numbers(ws.workspace_id, page, page_size)
    return PhoneNumberListResponse(items=items, total=total, page=page, page_size=page_size)


@router.get("/{phone_number_id}")
async def get_phone_number(
    phone_number_id: UUID,
    ws: WorkspaceMember,
    phone_service: PhoneNumberSvc,
) -> PhoneNumberResponse:
    """Возвращает метаданные одного номера: дружественное имя, ассистент, возможности (голос, SMS), статус."""
    phone = await phone_service.get_phone_number_by_id(phone_number_id, ws.workspace_id)
    if not phone:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Номер телефона не найден")
    return phone


@router.patch("/{phone_number_id}")
async def update_phone_number(
    phone_number_id: UUID,
    data: PhoneNumberUpdate,
    ws: WorkspaceMember,
    phone_service: PhoneNumberSvc,
    assistant_service: AssistantSvc,
) -> PhoneNumberResponse:
    """Меняет привязку номера к ассистенту, дружественное имя или возможности.
    Сам номер не редактируется (создайте новый); жизненный цикл (active/released)
    управляется через ``DELETE`` и ``POST /test``."""
    await _require_workspace_assistant(assistant_service, data.assistant_id, ws.workspace_id)
    phone = await phone_service.update_phone_number(phone_number_id, data, ws.workspace_id)
    if not phone:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Номер телефона не найден")
    return phone


@router.delete("/{phone_number_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_phone_number(
    phone_number_id: UUID,
    ws: WorkspaceAdmin,
    phone_service: PhoneNumberSvc,
) -> None:
    """Освобождает номер (для BYOC SIP — отключает транк у провайдера) и убирает его из списка.
    Приём входящих звонков прекращается немедленно; исторические звонки сохраняются."""
    try:
        deleted = await phone_service.delete_phone_number(phone_number_id, ws.workspace_id)
    except PlatformNumberProtectedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Этот номер зарезервирован платформой и не может быть удалён",
        ) from exc
    except PhoneNumberProvisioningError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Номер ещё подключается — подождите минуту и попробуйте снова",
        ) from exc
    except NumberManagementError as exc:
        logger.warning(f"Failed to release phone number {phone_number_id}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Не удалось отключить номер у оператора связи. Повторите попытку",
        ) from exc
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Номер телефона не найден")
