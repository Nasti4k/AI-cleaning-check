from datetime import UTC, datetime, timedelta

from app.services.task_state import can_transition, is_overdue, is_reopen


def test_open_transitions():
    assert can_transition("open", "in_progress") is True
    assert can_transition("open", "closed", has_after_photo=True) is True
    assert can_transition("open", "closed", has_after_photo=False) is False


def test_in_progress_transitions():
    assert can_transition("in_progress", "closed", has_after_photo=True) is True
    assert can_transition("in_progress", "closed", has_after_photo=False) is False
    assert can_transition("in_progress", "open") is False


def test_closed_reopen_only_with_inspector():
    assert can_transition("closed", "in_progress") is True
    assert is_reopen("closed", "in_progress") is True
    assert is_reopen("open", "in_progress") is False
    assert can_transition("closed", "closed", has_after_photo=True) is False
    assert can_transition("closed", "open") is False


def test_overdue_is_computed():
    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    past = now - timedelta(hours=1)
    future = now + timedelta(hours=1)
    assert is_overdue(past, "open", now) is True
    assert is_overdue(past, "in_progress", now) is True
    assert is_overdue(past, "closed", now) is False
    assert is_overdue(future, "open", now) is False
