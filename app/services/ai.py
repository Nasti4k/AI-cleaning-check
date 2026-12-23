"""Вызовы vision-LLM (OpenAI-совместимый API, Yandex AI Studio): OCR журнала уборки."""

import base64
import json
import re
import time
from decimal import Decimal
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy.orm import Session

from app.config import get_settings
from app.enums import AiRunKind, AiRunStatus
from app.models import AiRun

AI_TIMEOUT_SECONDS = 60.0
JOURNAL_ATTEMPTS = 2  # 1 повтор при ошибке/невалидном JSON

JOURNAL_PROMPT = (
    "Ты распознаёшь фото бумажного журнала уборки. Верни строго JSON без пояснений:\n"
    '{"records": [{"date": "YYYY-MM-DD", "employee": "имя или пусто", '
    '"zone": "зона или пусто"}], "unreadable": false}\n'
    "Каждая строка журнала — отдельная запись. Даты приводи к YYYY-MM-DD. "
    "Если на фото не журнал, текст нечитаем или записей не видно — верни "
    '{"records": [], "unreadable": true}. Не придумывай записи, которых нет на фото.'
)

TEMPLATE_PROMPT = (
    "Ты методист клининговой компании. Собери черновик чек-листа качества уборки "
    "коммерческого объекта (БЦ, офис, ТЦ) по описанию пользователя. Верни строго JSON:\n"
    '{"title": "название", "description": "одно предложение", "items": ['
    '{"zone": "зона", "text": "проверяемая формулировка", "points": 5, '
    '"required_photo": false, "critical": false, "ai_check": "none"}]}\n'
    "Правила:\n"
    "- конкретные проверяемые формулировки на русском; не придумывай другие объекты "
    "(квартиры, магазины), если их нет в описании;\n"
    "- points — целое от 1 до 10, сумма баллов около 100;\n"
    "- required_photo true не более чем у 3 пунктов, critical true не более чем у 3;\n"
    "- ai_check = \"journal\" ровно у одного пункта — про журнал уборки: "
    "текст «Журнал уборки ведётся ежедневно, пропусков нет», required_photo true; "
    "у всех остальных пунктов ai_check = \"none\";\n"
    "- если переданы зоны из журнала: зоны уже объединены по всем датам; сделай "
    "ровно по одному пункту на каждую уникальную зону строго из списка (название зоны — "
    "как в списке), НЕ добавляй другие зоны, НЕ повторяй одну зону в разных пунктах и "
    "НЕ создавай отдельные пункты по датам; плюс один пункт про журнал;\n"
    "- если зоны из журнала не переданы: от 8 до 12 пунктов, покрой основные зоны объекта."
)

STANDARD_JOURNAL_TEXT = "Журнал уборки ведётся ежедневно, пропусков нет"

FALLBACK_RAW_ITEMS = (
    ("Входная группа", "Коврики и напольное покрытие чистые, без грязи и песка",
     5, False, False, "none"),
    ("Входная группа", "Стеклянные двери и ручки без отпечатков и разводов",
     5, False, False, "none"),
    ("Санузлы", "Унитазы, раковины и смесители чистые, без налёта и запаха",
     10, False, True, "none"),
    ("Санузлы", "Расходники (мыло, бумага, полотенца) восполнены",
     5, False, False, "none"),
    ("Кухня", "Столешницы и раковины чистые, без крошек и жира",
     8, False, True, "none"),
    ("Кабинеты и коридоры", "Полы вымыты, плинтусы и углы без пыли",
     8, False, False, "none"),
    ("Кабинеты и коридоры", "Мусорные корзины пусты, пакеты заменены",
     4, False, False, "none"),
    ("Документация", STANDARD_JOURNAL_TEXT, 10, True, False, "journal"),
)


class TemplateDraftItemOut(BaseModel):
    zone: str = Field(default="", max_length=120)
    text: str = Field(min_length=1, max_length=500)
    points: int = Field(ge=1, le=10)
    required_photo: bool = False
    critical: bool = False
    ai_check: Literal["none", "journal", "expiry"] = "none"

    @field_validator("points", mode="before")
    @classmethod
    def clamp_points(cls, value):
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("points должен быть числом") from exc
        return max(1, min(10, number))


class TemplateDraftOut(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=2000)
    items: list[TemplateDraftItemOut] = Field(min_length=1, max_length=30)


def _fallback_items() -> list[TemplateDraftItemOut]:
    return [
        TemplateDraftItemOut(
            zone=zone,
            text=text,
            points=points,
            required_photo=required_photo,
            critical=critical,
            ai_check=ai_check,
        )
        for zone, text, points, required_photo, critical, ai_check in FALLBACK_RAW_ITEMS
    ]


def _fallback_template_draft(description: str) -> TemplateDraftOut:
    return TemplateDraftOut(
        title="Черновик чек-листа уборки",
        description=description[:2000],
        items=_fallback_items(),
    )


def _zone_key(value: str | None) -> str:
    return " ".join((value or "").lower().replace("ё", "е").split()).strip(" .,;:")


def _normalize_template_draft(
    draft: TemplateDraftOut,
    *,
    zones: list[str] | None = None,
) -> TemplateDraftOut:
    """Оставляет один журнальный пункт, убирает дубли зон и держит 5–20 пунктов."""
    journal: TemplateDraftItemOut | None = None
    others: list[TemplateDraftItemOut] = []
    for item in draft.items:
        item = item.model_copy()
        item.ai_check = "none"
        if journal is None and "журнал" in item.text.lower():
            journal = item
        else:
            others.append(item)

    if journal is None:
        journal = TemplateDraftItemOut(
            zone="Документация",
            text=STANDARD_JOURNAL_TEXT,
            points=5,
            required_photo=True,
            critical=False,
        )
    journal.zone = journal.zone or "Документация"
    journal.text = STANDARD_JOURNAL_TEXT
    journal.ai_check = "journal"
    journal.required_photo = True

    if zones:
        zone_names: dict[str, str] = {}
        for zone in zones:
            key = _zone_key(zone)
            if key and key not in zone_names:
                zone_names[key] = zone
        seen: set[str] = set()
        unique_items: list[TemplateDraftItemOut] = []
        for item in others:
            key = _zone_key(item.zone)
            if key not in zone_names or key in seen:
                continue
            item.zone = zone_names[key]
            seen.add(key)
            unique_items.append(item)
        for key, zone in zone_names.items():
            if key not in seen:
                unique_items.append(
                    TemplateDraftItemOut(
                        zone=zone,
                        text=f"Зона «{zone}» чистая, замечаний нет",
                        points=5,
                    )
                )
                seen.add(key)
        others = unique_items[:19]
    else:
        used_zones = {_zone_key(item.zone) for item in others if _zone_key(item.zone)}
        for fallback_item in _fallback_items():
            if len(others) >= 4:
                break
            if fallback_item.ai_check == "journal":
                continue
            key = _zone_key(fallback_item.zone)
            if key in used_zones:
                continue
            others.append(fallback_item)
            used_zones.add(key)
        while len(others) < 4:
            number = len(others) + 1
            others.append(
                TemplateDraftItemOut(
                    zone="Проверка",
                    text=f"Проверить чистоту, пункт {number}",
                    points=5,
                )
            )
    return TemplateDraftOut(
        title=draft.title,
        description=draft.description,
        items=[*others[:19], journal],
    )


class AiError(Exception):
    """Понятная для пользователя ошибка AI-вызова."""

    def __init__(self, message: str, *, log_message: str | None = None):
        super().__init__(message)
        self.message = message
        self.log_message = log_message or message


class JournalRecordOut(BaseModel):
    date: str = ""
    employee: str = ""
    zone: str = ""


class JournalAiOut(BaseModel):
    records: list[JournalRecordOut] = Field(default_factory=list)
    unreadable: bool = False


def _log_run(
    db: Session,
    *,
    workspace_id,
    kind: str,
    model: str,
    latency_ms: int,
    provider: str = "yandex",
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost_usd: Decimal | None = None,
    status: str,
    error: str | None = None,
    raw: dict | None = None,
) -> None:
    db.add(
        AiRun(
            workspace_id=workspace_id,
            kind=kind,
            provider=provider[:50],
            model=model[:200],
            latency_ms=latency_ms,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost_usd if cost_usd is not None else Decimal("0"),
            status=status,
            error=error,
            raw=raw,
        )
    )
    db.commit()


def _strip_json(content: str) -> str:
    text = content.strip()
    if text.startswith("```"):
        text = text.removeprefix("```json").removeprefix("```")
        text = text.removesuffix("```").strip()
    return text


def _parse_json_content(content: str, *, expected_keys: tuple[str, ...] = ()) -> dict:
    """Достаёт JSON-объект из ответа модели, даже если вокруг есть мусор/обёртка."""
    text = _strip_json(content)
    candidates: list[dict] = []
    try:
        value = json.loads(text)
        if isinstance(value, dict):
            candidates.append(value)
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text[match.start():])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            candidates.append(value)
    if expected_keys:
        for candidate in candidates:
            normalized: dict = {}
            for key, value in candidate.items():
                cleaned = str(key).strip("/ .").lower()
                normalized.setdefault(cleaned, value)
            if any(key in normalized for key in expected_keys):
                return normalized
        raise ValueError("В ответе модели нет ожидаемых полей JSON")
    if candidates:
        return max(candidates, key=len)
    raise ValueError("В ответе модели нет JSON-объекта")


def _parse_journal_content(content: str) -> JournalAiOut:
    data = _parse_json_content(content, expected_keys=("records", "unreadable"))
    return JournalAiOut.model_validate(data)


def _usage_cost(payload: dict) -> Decimal | None:
    usage = payload.get("usage") or {}
    cost = usage.get("cost")
    if cost is None:
        return None
    try:
        return Decimal(str(cost))
    except Exception:
        return None


def recognize_journal(
    db: Session,
    *,
    workspace_id,
    image_bytes: bytes,
    mime: str = "image/jpeg",
) -> list[dict]:
    """Распознаёт журнал уборки через vision-LLM. Возвращает список записей.

    Ошибка/таймаут/невалидный JSON → один повтор, затем AiError.
    Каждый вызов (успех или ошибка) логируется в ai_runs.
    """
    settings = get_settings()
    model = settings.ai_vision_model.strip()
    api_key = settings.ai_api_key.strip()
    provider = settings.ai_provider.strip() or "yandex"
    base_url = settings.ai_base_url.strip().rstrip("/")
    started = time.monotonic()

    if not api_key or not model or not base_url:
        message = "AI не настроен: заполните AI_API_KEY, AI_BASE_URL и AI_VISION_MODEL."
        _log_run(
            db,
            workspace_id=workspace_id,
            kind=AiRunKind.JOURNAL,
            model=model or "—",
            provider=provider,
            latency_ms=0,
            status=AiRunStatus.ERROR,
            error=message,
        )
        raise AiError("Не удалось распознать, заполните вручную.", log_message=message)

    encoded = base64.b64encode(image_bytes).decode("ascii")
    data_url = f"data:{mime};base64,{encoded}"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": JOURNAL_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Распознай журнал уборки на фото."},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            },
        ],
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    last_error = "unknown error"
    last_payload: dict | None = None
    tokens_in = 0
    tokens_out = 0
    for attempt in range(1, JOURNAL_ATTEMPTS + 1):
        last_error = "unknown error"
        try:
            response = httpx.post(
                f"{base_url}/chat/completions",
                headers=headers,
                json=payload,
                timeout=AI_TIMEOUT_SECONDS,
            )
            if response.status_code >= 400:
                last_error = f"HTTP {response.status_code}: {response.text[:500]}"
                continue
            last_payload = response.json()
            usage = last_payload.get("usage") or {}
            tokens_in = int(usage.get("prompt_tokens") or 0)
            tokens_out = int(usage.get("completion_tokens") or 0)
            content = last_payload["choices"][0]["message"]["content"]
            parsed = _parse_journal_content(content)
            latency_ms = int((time.monotonic() - started) * 1000)
            if parsed.unreadable:
                _log_run(
                    db,
                    workspace_id=workspace_id,
                    kind=AiRunKind.JOURNAL,
                    model=model,
                    provider=provider,
                    latency_ms=latency_ms,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    cost_usd=_usage_cost(last_payload),
                    status=AiRunStatus.OK,
                    raw={"unreadable": True, "attempt": attempt},
                )
                raise AiError("Не удалось распознать, заполните вручную.")
            _log_run(
                db,
                workspace_id=workspace_id,
                kind=AiRunKind.JOURNAL,
                model=model,
                provider=provider,
                latency_ms=latency_ms,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost_usd=_usage_cost(last_payload),
                status=AiRunStatus.OK,
                raw={"records": [r.model_dump() for r in parsed.records], "attempt": attempt},
            )
            return [record.model_dump() for record in parsed.records]
        except AiError:
            raise
        except (
            httpx.HTTPError,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
            ValidationError,
        ) as exc:
            last_error = f"{type(exc).__name__}: {str(exc)[:500]}"
            continue

    latency_ms = int((time.monotonic() - started) * 1000)
    _log_run(
        db,
        workspace_id=workspace_id,
        kind=AiRunKind.JOURNAL,
        model=model,
        provider=provider,
        latency_ms=latency_ms,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=_usage_cost(last_payload) if last_payload else None,
        status=AiRunStatus.ERROR,
        error=last_error,
        raw={"error": last_error},
    )
    raise AiError("Не удалось распознать, заполните вручную.", log_message=last_error)


def _zones_from_records(records: list[dict]) -> list[str]:
    """Уникальные зоны из журнала: повторяющиеся в разные даты объединяются."""
    zones: list[str] = []
    seen: set[str] = set()
    for record in records:
        raw = str(record.get("zone") or "")
        for part in re.split(r"[,;/]", raw):
            zone = " ".join(part.split()).strip(" .,;:")[:120]
            key = _zone_key(zone)
            if not key or key in seen:
                continue
            seen.add(key)
            zones.append(zone)
    return zones[:12]


def draft_template(
    db: Session,
    *,
    workspace_id,
    description: str,
    image_bytes: bytes | None = None,
    mime: str = "image/jpeg",
) -> tuple[TemplateDraftOut, bool]:
    """AI-черновик шаблона по описанию; при наличии фото журнала учитывает его зоны.

    Возвращает (черновик, использован_ли_fallback). Ошибки AI не ломают форму:
    после ретрая отдаётся базовый черновик, ошибка пишется в ai_runs.
    """
    settings = get_settings()
    model = settings.ai_text_model.strip() or settings.ai_vision_model.strip()
    api_key = settings.ai_api_key.strip()
    provider = settings.ai_provider.strip() or "yandex"
    base_url = settings.ai_base_url.strip().rstrip("/")
    started = time.monotonic()

    zones: list[str] = []
    journal_dates: list[str] = []
    if image_bytes:
        try:
            records = recognize_journal(
                db,
                workspace_id=workspace_id,
                image_bytes=image_bytes,
                mime=mime,
            )
            zones = _zones_from_records(records)
            journal_dates = sorted(
                {
                    str(record.get("date") or "").strip()
                    for record in records
                    if str(record.get("date") or "").strip()
                }
            )
        except AiError:
            # Не смогли прочитать журнал — черновик всё равно соберём по описанию.
            zones = []

    if not api_key or not model or not base_url:
        message = "AI не настроен: заполните AI_API_KEY, AI_BASE_URL и AI_TEXT_MODEL."
        _log_run(
            db,
            workspace_id=workspace_id,
            kind=AiRunKind.TEMPLATE,
            model=model or "—",
            provider=provider,
            latency_ms=0,
            status=AiRunStatus.ERROR,
            error=message,
        )
        return _fallback_template_draft(description), True

    user_text = f"Описание объекта или ниши: {description}"
    if zones:
        lines = []
        if journal_dates:
            lines.append(
                "Даты в журнале: "
                + ", ".join(journal_dates[:14])
                + ". Зоны повторяются по датам — объединяй их и не делай отдельные пункты по датам."
            )
        lines.append(
            "Уникальные зоны из журнала (только эти зоны; по одному пункту на каждую, "
            "другие зоны не добавляй, дубли не делай):"
        )
        lines.extend(f"- {zone}" for zone in zones)
        user_text += "\n" + "\n".join(lines)
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": TEMPLATE_PROMPT},
            {"role": "user", "content": user_text},
        ],
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    last_error = "unknown error"
    last_payload: dict | None = None
    tokens_in = 0
    tokens_out = 0
    for attempt in range(1, JOURNAL_ATTEMPTS + 1):
        last_error = "unknown error"
        try:
            response = httpx.post(
                f"{base_url}/chat/completions",
                headers=headers,
                json=payload,
                timeout=AI_TIMEOUT_SECONDS,
            )
            if response.status_code >= 400:
                last_error = f"HTTP {response.status_code}: {response.text[:500]}"
                continue
            last_payload = response.json()
            usage = last_payload.get("usage") or {}
            tokens_in = int(usage.get("prompt_tokens") or 0)
            tokens_out = int(usage.get("completion_tokens") or 0)
            content = last_payload["choices"][0]["message"]["content"]
            raw = _parse_json_content(content, expected_keys=("title", "items"))
            draft = _normalize_template_draft(
                TemplateDraftOut.model_validate(raw),
                zones=zones,
            )
            latency_ms = int((time.monotonic() - started) * 1000)
            _log_run(
                db,
                workspace_id=workspace_id,
                kind=AiRunKind.TEMPLATE,
                model=model,
                provider=provider,
                latency_ms=latency_ms,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost_usd=_usage_cost(last_payload),
                status=AiRunStatus.OK,
                raw={
                    "title": draft.title,
                    "items_count": len(draft.items),
                    "zones_from_journal": zones,
                    "attempt": attempt,
                },
            )
            return draft, False
        except (
            httpx.HTTPError,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
            ValidationError,
        ) as exc:
            last_error = f"{type(exc).__name__}: {str(exc)[:500]}"
            continue

    latency_ms = int((time.monotonic() - started) * 1000)
    _log_run(
        db,
        workspace_id=workspace_id,
        kind=AiRunKind.TEMPLATE,
        model=model,
        provider=provider,
        latency_ms=latency_ms,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=_usage_cost(last_payload) if last_payload else None,
        status=AiRunStatus.ERROR,
        error=last_error,
        raw={"error": last_error},
    )
    return _fallback_template_draft(description), True
