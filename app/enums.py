from enum import StrEnum


class UserRole(StrEnum):
    OWNER = "owner"
    INSPECTOR = "inspector"
    WORKER = "worker"


class TemplateStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"


class AiCheck(StrEnum):
    NONE = "none"
    JOURNAL = "journal"
    EXPIRY = "expiry"


class InspectionStatus(StrEnum):
    DRAFT = "draft"
    SUBMITTED = "submitted"


class PhotoKind(StrEnum):
    EVIDENCE = "evidence"
    AFTER = "after"


class TaskStatus(StrEnum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    CLOSED = "closed"


class AiRunKind(StrEnum):
    TEMPLATE = "template"
    JOURNAL = "journal"
    EXPIRY = "expiry"


class AiRunStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
