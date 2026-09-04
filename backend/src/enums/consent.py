from enum import StrEnum


class ConsentTypeEnum(StrEnum):
    PD_PROCESSING = "pd_processing"
    MARKETING_EMAIL = "marketing_email"


class ConsentSourceEnum(StrEnum):
    REGISTRATION = "registration"
    CONTACT_FORM = "contact_form"
    PREFERENCE_CENTER = "preference_center"
