"""Чистые парсеры для OCR журнала уборки и сроков годности (ТЗ, п. 6.4, 8.2)."""

import re
from datetime import date, datetime, timedelta, timezone

MSK = timezone(timedelta(hours=3))

DATE_FORMATS = (
    "%Y-%m-%d",
    "%d.%m.%Y",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%Y.%m.%d",
    "%Y/%m/%d",
)

STOP_WORDS = {
    "без",
    "для",
    "зона",
    "и",
    "или",
    "на",
    "не",
    "нет",
    "по",
    "с",
    "у",
}


def today_msk() -> date:
    return datetime.now(MSK).date()


def parse_date(value: str | None) -> str | None:
    """Приводит дату из ответа OCR к YYYY-MM-DD. Невалидная строка → None."""
    if not value:
        return None
    cleaned = " ".join(str(value).strip().split())
    if len(cleaned) > 10:
        cleaned = cleaned[:10]
    for fmt in DATE_FORMATS:
        try:
            parsed = datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
        return parsed.isoformat()
    return None


def expected_dates(today: date, days: int = 7) -> list[str]:
    """Последние `days` дней включая `today`, по возрастанию."""
    if days <= 0:
        return []
    start = today - timedelta(days=days - 1)
    return [(start + timedelta(days=offset)).isoformat() for offset in range(days)]


def _normalize_done(value) -> bool | None:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value) if value in (0, 1) else None
    text = str(value).strip().lower()
    if text in {"true", "1", "да", "yes", "выполнено", "сделано", "ok", "✓"}:
        return True
    if text in {"false", "0", "нет", "no", "не выполнено", "не сделано", "-", "—"}:
        return False
    return None


def evaluate_journal(
    records: list[dict],
    today: date,
    *,
    days: int = 7,
) -> dict:
    """Нормализует записи журнала и считает пропущенные дни периода."""
    expected = expected_dates(today, days)
    normalized: list[dict] = []
    recognized: set[str] = set()
    for raw in records:
        if not isinstance(raw, dict):
            continue
        iso = parse_date(raw.get("date"))
        if iso:
            recognized.add(iso)
        normalized.append(
            {
                "date": iso or str(raw.get("date") or "").strip(),
                "employee": str(raw.get("employee") or "").strip()[:200],
                "zone": str(raw.get("zone") or "").strip()[:200],
                "done": _normalize_done(raw.get("done")),
                "note": str(raw.get("note") or "").strip()[:300],
            }
        )
    normalized.sort(key=lambda item: item["date"])
    missing = [day for day in expected if day not in recognized]
    return {
        "records": normalized,
        "expected_dates": expected,
        "missing_dates": missing,
    }


def _normalize_text(value: str) -> str:
    cleaned = (value or "").lower().replace("ё", "е")
    cleaned = re.sub(r"[^a-zа-я0-9]+", " ", cleaned)
    return " ".join(cleaned.split())


def _tokens(value: str) -> set[str]:
    return {
        token
        for token in _normalize_text(value).split()
        if len(token) >= 3 and token not in STOP_WORDS
    }


def employee_matches(record_employee: str, user_name: str) -> bool:
    record_norm = _normalize_text(record_employee)
    user_norm = _normalize_text(user_name)
    if not record_norm or not user_norm:
        return False
    if record_norm == user_norm:
        return True
    record_tokens = _tokens(record_employee)
    user_tokens = _tokens(user_name)
    return bool(record_tokens & user_tokens)


def _zone_matches(item_zone: str, item_text: str, record_zone: str) -> bool:
    record_tokens = _tokens(record_zone)
    if not record_tokens:
        return False
    zone_tokens = _tokens(item_zone)
    if zone_tokens:
        if zone_tokens & record_tokens:
            return True
        zone_norm = _normalize_text(item_zone)
        record_norm = _normalize_text(record_zone)
        return bool(
            zone_norm
            and record_norm
            and (zone_norm in record_norm or record_norm in zone_norm)
        )
    return bool(_tokens(item_text) & record_tokens)


def _display_date(iso_date: str) -> str:
    parts = iso_date.split("-")
    if len(parts) == 3:
        return f"{parts[2]}.{parts[1]}.{parts[0]}"
    return iso_date


def _is_iso_date(value: str) -> bool:
    try:
        date.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    return True


def plan_journal_fill(
    records: list[dict],
    items,
    *,
    employee_names: list[str],
    inspection_date: date,
    days: int = 7,
) -> dict:
    """Сопоставляет записи журнала с пунктами чек-листа и готовит ответы.

    Пункт считается выполненным, если в периоде есть запись по его зоне,
    где отмечено выполнение и сотрудник есть в команде workspace.
    """
    evaluation = evaluate_journal(records, inspection_date, days=days)
    expected = evaluation["expected_dates"]
    period_records = [
        record
        for record in evaluation["records"]
        if record["date"] in expected
    ]
    found_dates = sorted({record["date"] for record in period_records if record["date"]})

    def known_employee(name: str) -> bool:
        return any(employee_matches(name, known) for known in employee_names if known)

    plans: list[dict] = []
    for item in items:
        item_id = getattr(item, "id", None)
        zone_matches = [
            record
            for record in period_records
            if _zone_matches(
                str(getattr(item, "zone", "") or ""),
                str(getattr(item, "text", "") or ""),
                record["zone"],
            )
        ]
        good = [
            record
            for record in zone_matches
            if record.get("done") is True and known_employee(record["employee"])
        ]
        if good:
            latest = good[-1]
            comment = (
                f"Журнал: {_display_date(latest['date'])}, {latest['employee']}"
                if latest["employee"]
                else f"Журнал: {_display_date(latest['date'])}"
            )
            plans.append(
                {
                    "item_id": item_id,
                    "passed": True,
                    "comment": comment[:2000],
                    "employee": latest["employee"],
                    "date": latest["date"],
                }
            )
            continue
        if not zone_matches:
            comment = "В журнале нет записи по зоне за выбранный период"
        elif not any(known_employee(record["employee"]) for record in zone_matches):
            names = sorted(
                {record["employee"] for record in zone_matches if record["employee"]}
            )
            comment = (
                "Сотрудник из журнала не найден в команде: " + ", ".join(names)[:150]
                if names
                else "В журнале не указан сотрудник"
            )
        elif any(record.get("done") is False for record in zone_matches):
            comment = "В журнале отмечено «не выполнено»"
        else:
            comment = "В журнале нет отметки о выполнении"
        latest = zone_matches[-1] if zone_matches else None
        plans.append(
            {
                "item_id": item_id,
                "passed": False,
                "comment": comment[:2000],
                "employee": latest["employee"] if latest else "",
                "date": latest["date"] if latest else "",
            }
        )

    journal_dates = sorted(
        {
            record["date"]
            for record in evaluation["records"]
            if _is_iso_date(record["date"])
        }
    )
    eligible_dates = [
        value for value in journal_dates if value <= inspection_date.isoformat()
    ]
    if eligible_dates:
        earliest = date.fromisoformat(eligible_dates[0])
        suggested_period = max(1, (inspection_date - earliest).days + 1)
        suggested_period = min(365, suggested_period)
    else:
        suggested_period = days
    evaluation.update(
        {
            "found_dates": found_dates,
            "journal_dates": journal_dates,
            "suggested_period_days": suggested_period,
            "filled_passed": sum(1 for plan in plans if plan["passed"]),
            "filled_total": len(plans),
        }
    )
    return {"evaluation": evaluation, "items": plans}


def expiry_status(expiry_date: date, today: date) -> str:
    """Статус срока годности: expired / expiring (≤30 дней) / ok."""
    if expiry_date < today:
        return "expired"
    if (expiry_date - today).days <= 30:
        return "expiring"
    return "ok"
