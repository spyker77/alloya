from dataclasses import dataclass

from src.enums.assistant import AgentRoleEnum, YandexAmpluaEnum, YandexVoiceEnum


@dataclass(frozen=True)
class TeamTemplateMember:
    name: str
    description: str
    role: AgentRoleEnum
    voice: YandexVoiceEnum
    amplua: YandexAmpluaEnum


@dataclass(frozen=True)
class TeamTemplate:
    id: str
    name: str
    description: str
    icon: str  # lucide icon name (frontend maps it to a component)
    members: tuple[TeamTemplateMember, ...]


TEAM_TEMPLATES: dict[str, TeamTemplate] = {
    "dental_clinic": TeamTemplate(
        id="dental_clinic",
        name="Стоматология / медцентр",
        description="Запись пациентов, ответы о процедурах и расчёт стоимости лечения.",
        icon="stethoscope",
        members=(
            TeamTemplateMember(
                name="Регистратор",
                description="Запись, перенос и подтверждение визитов к врачу.",
                role=AgentRoleEnum.APPOINTMENT_AGENT,
                voice=YandexVoiceEnum.MARINA,
                amplua=YandexAmpluaEnum.FRIENDLY,
            ),
            TeamTemplateMember(
                name="Врач-консультант",
                description="Вопросы о процедурах, подготовке к приёму и услугах клиники.",
                role=AgentRoleEnum.SUPPORT_AGENT,
                voice=YandexVoiceEnum.ZAHAR,
                amplua=YandexAmpluaEnum.NEUTRAL,
            ),
            TeamTemplateMember(
                name="Менеджер по лечению",
                description="Стоимость лечения, акции, рассрочка и план лечения.",
                role=AgentRoleEnum.SALES_AGENT,
                voice=YandexVoiceEnum.DASHA,
                amplua=YandexAmpluaEnum.GOOD,
            ),
        ),
    ),
    "auto_service": TeamTemplate(
        id="auto_service",
        name="Автосервис",
        description="Запись на ремонт, консультации мастера и подбор запчастей.",
        icon="wrench",
        members=(
            TeamTemplateMember(
                name="Приёмщик",
                description="Запись на ремонт, диагностику и техобслуживание.",
                role=AgentRoleEnum.APPOINTMENT_AGENT,
                voice=YandexVoiceEnum.MARINA,
                amplua=YandexAmpluaEnum.FRIENDLY,
            ),
            TeamTemplateMember(
                name="Мастер-консультант",
                description="Консультации по неисправностям, работам и срокам ремонта.",
                role=AgentRoleEnum.SUPPORT_AGENT,
                voice=YandexVoiceEnum.ANTON,
                amplua=YandexAmpluaEnum.GOOD,
            ),
            TeamTemplateMember(
                name="Отдел запчастей",
                description="Наличие, стоимость и сроки поставки запчастей.",
                role=AgentRoleEnum.SALES_AGENT,
                voice=YandexVoiceEnum.DASHA,
                amplua=YandexAmpluaEnum.GOOD,
            ),
        ),
    ),
    "real_estate": TeamTemplate(
        id="real_estate",
        name="Агентство недвижимости",
        description="Приём обращений и маршрутизация к агентам по продаже и аренде.",
        icon="building-2",
        members=(
            TeamTemplateMember(
                name="Координатор",
                description="Приём обращений и направление клиента нужному агенту.",
                role=AgentRoleEnum.SUPPORT_AGENT,
                voice=YandexVoiceEnum.MARINA,
                amplua=YandexAmpluaEnum.FRIENDLY,
            ),
            TeamTemplateMember(
                name="Агент по продаже",
                description="Покупка и продажа квартир, домов и коммерческих объектов.",
                role=AgentRoleEnum.SALES_AGENT,
                voice=YandexVoiceEnum.DASHA,
                amplua=YandexAmpluaEnum.GOOD,
            ),
            TeamTemplateMember(
                name="Агент по аренде",
                description="Аренда квартир и помещений, условия и просмотры.",
                role=AgentRoleEnum.SALES_AGENT,
                voice=YandexVoiceEnum.ALENA,
                amplua=YandexAmpluaEnum.NEUTRAL,
            ),
        ),
    ),
    "online_store": TeamTemplate(
        id="online_store",
        name="Интернет-магазин",
        description="Статусы заказов, подбор товаров и обработка возвратов.",
        icon="shopping-cart",
        members=(
            TeamTemplateMember(
                name="Поддержка заказов",
                description="Статус заказа, доставка и изменение данных заказа.",
                role=AgentRoleEnum.SUPPORT_AGENT,
                voice=YandexVoiceEnum.MARINA,
                amplua=YandexAmpluaEnum.FRIENDLY,
            ),
            TeamTemplateMember(
                name="Консультант по товарам",
                description="Подбор товаров, наличие, характеристики и цены.",
                role=AgentRoleEnum.SALES_AGENT,
                voice=YandexVoiceEnum.DASHA,
                amplua=YandexAmpluaEnum.GOOD,
            ),
            TeamTemplateMember(
                name="Возвраты и претензии",
                description="Возвраты, обмены и работа с претензиями.",
                role=AgentRoleEnum.SUPPORT_AGENT,
                voice=YandexVoiceEnum.ALENA,
                amplua=YandexAmpluaEnum.NEUTRAL,
            ),
        ),
    ),
    "beauty_salon": TeamTemplate(
        id="beauty_salon",
        name="Салон красоты / СПА",
        description="Запись к мастерам, консультации по услугам и продажа абонементов.",
        icon="scissors",
        members=(
            TeamTemplateMember(
                name="Администратор",
                description="Запись к мастерам и согласование удобного времени.",
                role=AgentRoleEnum.APPOINTMENT_AGENT,
                voice=YandexVoiceEnum.MARINA,
                amplua=YandexAmpluaEnum.FRIENDLY,
            ),
            TeamTemplateMember(
                name="Консультант по услугам",
                description="Услуги, процедуры, мастера и подготовка к визиту.",
                role=AgentRoleEnum.SUPPORT_AGENT,
                voice=YandexVoiceEnum.MASHA,
                amplua=YandexAmpluaEnum.FRIENDLY,
            ),
            TeamTemplateMember(
                name="Менеджер по акциям",
                description="Абонементы, акции и подарочные сертификаты.",
                role=AgentRoleEnum.SALES_AGENT,
                voice=YandexVoiceEnum.DASHA,
                amplua=YandexAmpluaEnum.GOOD,
            ),
        ),
    ),
    "law_firm": TeamTemplate(
        id="law_firm",
        name="Юридическая фирма",
        description="Приём обращений, подбор услуги и расчёт стоимости.",
        icon="scale",
        members=(
            TeamTemplateMember(
                name="Секретарь",
                description="Приём обращений и запись на консультацию к юристу.",
                role=AgentRoleEnum.SUPPORT_AGENT,
                voice=YandexVoiceEnum.MARINA,
                amplua=YandexAmpluaEnum.FRIENDLY,
            ),
            TeamTemplateMember(
                name="Консультант по услугам",
                description="Уточнение сути дела и подбор подходящей услуги.",
                role=AgentRoleEnum.QUALIFICATION_AGENT,
                voice=YandexVoiceEnum.JULIA,
                amplua=YandexAmpluaEnum.STRICT,
            ),
            TeamTemplateMember(
                name="Менеджер по договорам",
                description="Стоимость услуг, условия и заключение договоров.",
                role=AgentRoleEnum.SALES_AGENT,
                voice=YandexVoiceEnum.KIRILL,
                amplua=YandexAmpluaEnum.GOOD,
            ),
        ),
    ),
    "fitness_club": TeamTemplate(
        id="fitness_club",
        name="Фитнес-клуб",
        description="Расписание и абонементы, продажи и консультации тренера.",
        icon="dumbbell",
        members=(
            TeamTemplateMember(
                name="Администратор",
                description="Расписание, вопросы по клубу и запись на занятия.",
                role=AgentRoleEnum.SUPPORT_AGENT,
                voice=YandexVoiceEnum.MARINA,
                amplua=YandexAmpluaEnum.FRIENDLY,
            ),
            TeamTemplateMember(
                name="Менеджер по абонементам",
                description="Покупка и продление абонементов, тарифы и акции.",
                role=AgentRoleEnum.SALES_AGENT,
                voice=YandexVoiceEnum.DASHA,
                amplua=YandexAmpluaEnum.GOOD,
            ),
            TeamTemplateMember(
                name="Тренер-консультант",
                description="Тренировки, программы и направления для новичков.",
                role=AgentRoleEnum.SUPPORT_AGENT,
                voice=YandexVoiceEnum.ANTON,
                amplua=YandexAmpluaEnum.GOOD,
            ),
        ),
    ),
    "online_school": TeamTemplate(
        id="online_school",
        name="Онлайн-школа",
        description="Подбор курса, продажи и поддержка студентов.",
        icon="graduation-cap",
        members=(
            TeamTemplateMember(
                name="Приёмная комиссия",
                description="Подбор курса, условия поступления и старт обучения.",
                role=AgentRoleEnum.QUALIFICATION_AGENT,
                voice=YandexVoiceEnum.MARINA,
                amplua=YandexAmpluaEnum.FRIENDLY,
            ),
            TeamTemplateMember(
                name="Менеджер по продажам",
                description="Стоимость, рассрочка и оплата обучения.",
                role=AgentRoleEnum.SALES_AGENT,
                voice=YandexVoiceEnum.DASHA,
                amplua=YandexAmpluaEnum.GOOD,
            ),
            TeamTemplateMember(
                name="Поддержка студентов",
                description="Доступ к материалам, расписание и технические вопросы.",
                role=AgentRoleEnum.SUPPORT_AGENT,
                voice=YandexVoiceEnum.ALENA,
                amplua=YandexAmpluaEnum.NEUTRAL,
            ),
        ),
    ),
    "travel_agency": TeamTemplate(
        id="travel_agency",
        name="Туристическое агентство",
        description="Приём заявок, подбор туров и сопровождение по визам.",
        icon="plane",
        members=(
            TeamTemplateMember(
                name="Координатор",
                description="Приём заявок и направление клиента нужному специалисту.",
                role=AgentRoleEnum.SUPPORT_AGENT,
                voice=YandexVoiceEnum.MARINA,
                amplua=YandexAmpluaEnum.FRIENDLY,
            ),
            TeamTemplateMember(
                name="Менеджер по турам",
                description="Подбор, бронирование и стоимость туров.",
                role=AgentRoleEnum.SALES_AGENT,
                voice=YandexVoiceEnum.DASHA,
                amplua=YandexAmpluaEnum.GOOD,
            ),
            TeamTemplateMember(
                name="Поддержка и визы",
                description="Визы, документы и сопровождение в поездке.",
                role=AgentRoleEnum.SUPPORT_AGENT,
                voice=YandexVoiceEnum.ZAHAR,
                amplua=YandexAmpluaEnum.NEUTRAL,
            ),
        ),
    ),
}
