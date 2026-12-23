import re

from pydantic import BaseModel, ConfigDict, Field, field_validator

ALLOWED_OBJECTS = ("1-3", "4-10", "11-30", "30+")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class RegisterIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    company: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=200)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        value = value.lower()
        if not EMAIL_RE.match(value):
            raise ValueError("Некорректный email")
        return value


class LoginIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    email: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=200)


class LeadIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    company: str = Field(min_length=1, max_length=200)
    contact: str = Field(min_length=1, max_length=255)
    objects_count: str | None = None
    comment: str = Field(default="", max_length=2000)
    consent: bool = False
    referrer: str = Field(default="", max_length=500)
    utm_source: str = Field(default="", max_length=200)
    utm_medium: str = Field(default="", max_length=200)
    utm_campaign: str = Field(default="", max_length=200)
    utm_content: str = Field(default="", max_length=200)
    utm_term: str = Field(default="", max_length=200)

    @field_validator("objects_count", mode="before")
    @classmethod
    def empty_objects_to_none(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value

    @field_validator("objects_count")
    @classmethod
    def check_objects_count(cls, value: str | None) -> str | None:
        if value is not None and value not in ALLOWED_OBJECTS:
            raise ValueError("Недопустимое значение")
        return value

    @field_validator("consent")
    @classmethod
    def require_consent(cls, value: bool) -> bool:
        if not value:
            raise ValueError("Нужно согласие")
        return value
