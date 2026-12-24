from datetime import date
from types import SimpleNamespace

from app.services.ocr_parsers import (
    evaluate_journal,
    expected_dates,
    expiry_status,
    parse_date,
    plan_journal_fill,
)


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


def test_expected_dates_period_is_configurable():
    today = date(2026, 12, 23)
    days = expected_dates(today)
    assert len(days) == 7
    assert days[0] == "2026-12-17"
    assert days[-1] == "2026-12-23"

    custom = expected_dates(today, 3)
    assert custom == ["2026-12-21", "2026-12-22", "2026-12-23"]
    assert expected_dates(today, 0) == []


def test_evaluate_journal_normalizes_and_finds_missing_days():
    today = date(2026, 12, 23)
    records = [
        {"date": "22.12.2026", "employee": "Мария", "zone": "Санузлы", "done": True},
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
    assert {
        "date": "не дата",
        "employee": "Ольга",
        "zone": "",
        "done": None,
        "note": "",
    } in normalized
    assert {
        "date": "2026-12-22",
        "employee": "Мария",
        "zone": "Санузлы",
        "done": True,
        "note": "",
    } in normalized
    assert {
        "date": "2026-12-23",
        "employee": "Мария",
        "zone": "Кухня",
        "done": None,
        "note": "",
    } in normalized


def test_evaluate_journal_no_missing_when_all_days_present():
    today = date(2026, 12, 23)
    records = [
        {"date": day, "employee": "Мария", "zone": "Вход"}
        for day in expected_dates(today, 3)
    ]
    result = evaluate_journal(records, today, days=3)
    assert result["missing_dates"] == []


def test_journal_missing_days_outside_period_do_not_count():
    today = date(2026, 12, 23)
    records = [
        {"date": "2026-12-01", "employee": "Мария", "zone": "Вход"},
        {"date": "2026-12-23", "employee": "Мария", "zone": "Вход"},
    ]
    result = evaluate_journal(records, today, days=3)
    assert "2026-12-01" not in result["expected_dates"]
    assert len(result["missing_dates"]) == 2


def test_plan_journal_fill_matches_zone_employee_done_and_period():
    items = [
        SimpleNamespace(id="bath", zone="Санузлы", text="Сантехника чистая"),
        SimpleNamespace(id="kitchen", zone="Кухня", text="Столешницы чистые"),
        SimpleNamespace(id="stairs", zone="Лестницы", text="Перила чистые"),
        SimpleNamespace(id="hall", zone="Вход", text="Полы чистые"),
    ]
    records = [
        {
            "date": "2026-12-23",
            "employee": "Мария Иванова",
            "zone": "Санузлы",
            "done": True,
        },
        {
            "date": "2026-12-22",
            "employee": "Мария",
            "zone": "Кухня",
            "done": False,
        },
        {
            "date": "2026-12-21",
            "employee": "Ольга",
            "zone": "Лестницы",
            "done": True,
        },
        {
            "date": "2026-12-10",
            "employee": "Мария",
            "zone": "Вход",
            "done": True,
        },
    ]
    result = plan_journal_fill(
        records,
        items,
        employee_names=["Мария"],
        inspection_date=date(2026, 12, 23),
        days=3,
    )
    plans = {row["item_id"]: row for row in result["items"]}
    assert plans["bath"]["passed"] is True
    assert plans["bath"]["employee"] == "Мария Иванова"
    assert "23.12.2026" in plans["bath"]["comment"]
    assert plans["kitchen"]["passed"] is False
    assert "не выполнено" in plans["kitchen"]["comment"]
    assert plans["stairs"]["passed"] is False
    assert "не найден в команде" in plans["stairs"]["comment"]
    assert plans["hall"]["passed"] is False
    assert "нет записи" in plans["hall"]["comment"]

    evaluation = result["evaluation"]
    assert evaluation["expected_dates"] == [
        "2026-12-21",
        "2026-12-22",
        "2026-12-23",
    ]
    assert evaluation["found_dates"] == ["2026-12-21", "2026-12-22", "2026-12-23"]
    assert evaluation["filled_passed"] == 1
    assert evaluation["filled_total"] == 4


def test_plan_journal_fill_accepts_any_workspace_employee():
    item = SimpleNamespace(id="bath", zone="Санузлы", text="Сантехника чистая")
    records = [
        {
            "date": "2026-12-23",
            "employee": "Иван Петров",
            "zone": "Санузлы",
            "done": True,
        }
    ]
    result = plan_journal_fill(
        records,
        [item],
        employee_names=["Мария", "Иван Петров"],
        inspection_date=date(2026, 12, 23),
        days=1,
    )
    assert result["items"][0]["passed"] is True
    assert result["items"][0]["employee"] == "Иван Петров"


def test_expiry_status_boundaries():
    today = date(2026, 12, 23)
    assert expiry_status(date(2026, 12, 22), today) == "expired"
    assert expiry_status(date(2026, 12, 23), today) == "expiring"
    assert expiry_status(date(2027, 1, 22), today) == "expiring"
    assert expiry_status(date(2027, 1, 23), today) == "ok"
