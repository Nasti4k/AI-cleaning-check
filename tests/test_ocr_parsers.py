from datetime import date

from app.services.ocr_parsers import evaluate_journal, expected_dates, expiry_status, parse_date


def test_parse_date_formats():
    assert parse_date("2026-12-23") == "2026-12-23"
    assert parse_date("23.12.2026") == "2026-12-23"
    assert parse_date("23-12-2026") == "2026-12-23"
    assert parse_date("23/12/2026") == "2026-12-23"
    assert parse_date(" 23.12.2026 ") == "2026-12-23"
    assert parse_date("не дата") is None
    assert parse_date("32.13.2026") is None
    assert parse_date("") is None
    assert parse_date(None) is None


def test_expected_dates_last_seven_days_including_today():
    today = date(2026, 12, 23)
    days = expected_dates(today)
    assert len(days) == 7
    assert days[0] == "2026-12-17"
    assert days[-1] == "2026-12-23"


def test_evaluate_journal_normalizes_and_finds_missing_days():
    today = date(2026, 12, 23)
    records = [
        {"date": "22.12.2026", "employee": "Мария", "zone": "Санузлы"},
        {"date": "2026-12-23", "employee": "Мария", "zone": "Кухня"},
        {"date": "2026-12-20", "employee": "", "zone": ""},
        {"date": "не дата", "employee": "Ольга", "zone": ""},
    ]
    result = evaluate_journal(records, today)
    assert result["expected_dates"][0] == "2026-12-17"
    assert result["missing_dates"] == [
        "2026-12-17",
        "2026-12-18",
        "2026-12-19",
        "2026-12-21",
    ]
    normalized = result["records"]
    assert {"date": "не дата", "employee": "Ольга", "zone": ""} in normalized
    assert {"date": "2026-12-22", "employee": "Мария", "zone": "Санузлы"} in normalized
    assert {"date": "2026-12-23", "employee": "Мария", "zone": "Кухня"} in normalized


def test_evaluate_journal_no_missing_when_all_days_present():
    today = date(2026, 12, 23)
    records = [{"date": day, "employee": "Мария", "zone": "Вход"} for day in expected_dates(today)]
    result = evaluate_journal(records, today)
    assert result["missing_dates"] == []


def test_journal_missing_days_outside_period_do_not_count():
    today = date(2026, 12, 23)
    records = [
        {"date": "2026-12-01", "employee": "Мария", "zone": "Вход"},
        {"date": "2026-12-23", "employee": "Мария", "zone": "Вход"},
    ]
    result = evaluate_journal(records, today)
    assert "2026-12-01" not in result["expected_dates"]
    assert len(result["missing_dates"]) == 6


def test_expiry_status_boundaries():
    today = date(2026, 12, 23)
    assert expiry_status(date(2026, 12, 22), today) == "expired"
    assert expiry_status(date(2026, 12, 23), today) == "expiring"
    assert expiry_status(date(2027, 1, 22), today) == "expiring"
    assert expiry_status(date(2027, 1, 23), today) == "ok"
