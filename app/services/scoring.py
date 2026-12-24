"""Чистые функции подсчёта балла проверки (ТЗ, п. 6.1)."""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

PASS_PERCENT = 85


@dataclass(frozen=True)
class ScoreResult:
    earned_points: int
    max_points: int
    score_percent: int
    passed: bool


def round_half_up_percent(earned: int, maximum: int) -> int:
    """Процент с округлением half-up: 2 из 3 = 67, 5 из 8 = 63."""
    if maximum <= 0:
        return 0
    value = Decimal(earned) * Decimal(100) / Decimal(maximum)
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def calculate_score(items: Iterable) -> ScoreResult:
    """Считает балл по пунктам с атрибутами points, passed (и ai_check)."""
    rows = list(items)
    max_points = sum(int(item.points) for item in rows)
    earned_points = sum(int(item.points) for item in rows if item.passed)
    journal_failed = any(
        getattr(item, "ai_check", None) == "journal" and not item.passed
        for item in rows
    )
    score_percent = round_half_up_percent(earned_points, max_points)
    passed = bool(
        max_points > 0
        and score_percent >= PASS_PERCENT
        and not journal_failed
    )
    return ScoreResult(
        earned_points=earned_points,
        max_points=max_points,
        score_percent=score_percent,
        passed=passed,
    )


def score_dynamics(previous_percent: int | None, latest_percent: int | None) -> int | None:
    """Динамика: последний балл минус предыдущий; нет предыдущего — None."""
    if previous_percent is None or latest_percent is None:
        return None
    return latest_percent - previous_percent
