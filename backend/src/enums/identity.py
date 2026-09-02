from enum import StrEnum


class WorkspaceMembershipEventTypeEnum(StrEnum):
    WORKSPACE_CREATED = "workspace_created"
    MEMBER_ADDED = "member_added"
    INVITE_ACCEPTED = "invite_accepted"
    MEMBER_REMOVED = "member_removed"
    MEMBER_LEFT = "member_left"
    ACCOUNT_DELETED = "account_deleted"
    ROLE_CHANGED = "role_changed"
    OWNERSHIP_TRANSFERRED = "ownership_transferred"
