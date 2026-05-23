from enum import StrEnum


class ConsentTypeEnum(StrEnum):
    PD_PROCESSING = "pd_processing"  # ст. 9 152-ФЗ — processing of personal data (registration, contacts)
    MARKETING_EMAIL = "marketing_email"  # optional email marketing


class ConsentSourceEnum(StrEnum):
    REGISTRATION = "registration"
    CONTACT_FORM = "contact_form"
    PREFERENCE_CENTER = "preference_center"
