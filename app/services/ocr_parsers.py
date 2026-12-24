"""Чистые парсеры для OCR журнала уборки и сроков годности (ТЗ, п. 6.4, 8.2)."""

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
    """Последние `days` дней включая сегодня, по возрастанию."""
    start = today - timedelta(days=days - 1)
    return [(start + timedelta(days=offset)).isoformat() for offset in range(days)]


def evaluate_journal(
    records: list[dict],
    today: date,
    *,
    days: int = 7,
) -> dict:
    """Нормализует записи журнала и считает пропущенные дни периода."""
    expected = expected_dates(today, days)
    normalized: list[dict[str, str]] = []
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
            }
        )
    normalized.sort(key=lambda item: item["date"])
    missing = [day for day in expected if day not in recognized]
    return {
        "records": normalized,
        "expected_dates": expected,
        "missing_dates": missing,
    }


def expiry_status(expiry_date: date, today: date) -> str:
    """Статус срока годности: expired / expiring (≤30 дней) / ok."""
    if expiry_date < today:
        return "expired"
    if (expiry_date - today).days <= 30:
        return "expiring"
    return "ok"
