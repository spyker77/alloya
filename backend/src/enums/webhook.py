from enum import StrEnum


class WebhookEventTypeEnum(StrEnum):
    CALL_STARTED = "call.started"
    CALL_FINISHED = "call.finished"
    CALL_ANALYZED = "call.analyzed"
    CAMPAIGN_STARTED = "campaign.started"
    CAMPAIGN_PAUSED = "campaign.paused"
    CAMPAIGN_FINISHED = "campaign.finished"
    SUBSCRIPTION_STATUS_CHANGED = "subscription.status_changed"
    PHONE_NUMBER_STATUS_CHANGED = "phone_number.status_changed"
    INTEGRATION_STATUS_CHANGED = "integration.status_changed"
    BALANCE_LOW = "balance.low"


class WebhookEndpointStatusEnum(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class WebhookDeliveryStatusEnum(StrEnum):
    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"
