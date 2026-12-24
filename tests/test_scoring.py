from types import SimpleNamespace

from app.services.scoring import calculate_score, round_half_up_percent, score_dynamics


def _item(
    points: int,
    passed: bool | None,
    ai_check: str = "none",
    answer_bool: bool | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        points=points,
        passed=passed,
        ai_check=ai_check,
        answer_bool=answer_bool,
    )


def test_full_score_passes():
    result = calculate_score([_item(10, True), _item(5, True)])
    assert result.max_points == 15
    assert result.earned_points == 15
    assert result.score_percent == 100
    assert result.passed is True


def test_partial_score_and_half_up_rounding():
    result = calculate_score([_item(2, True), _item(1, False)])
    assert result.score_percent == 67
    assert round_half_up_percent(5, 8) == 63
    assert round_half_up_percent(1, 2) == 50
    assert round_half_up_percent(0, 5) == 0
    assert round_half_up_percent(5, 0) == 0


def test_journal_card_is_excluded_from_score_but_can_fail_inspection():
    optional = calculate_score(
        [_item(90, True), _item(10, None, ai_check="journal")]
    )
    assert optional.max_points == 90
    assert optional.earned_points == 90
    assert optional.score_percent == 100
    assert optional.passed is True

    missing_dates = calculate_score(
        [_item(90, True), _item(10, False, ai_check="journal", answer_bool=False)]
    )
    assert missing_dates.score_percent == 100
    assert missing_dates.passed is False

    manual_yes = calculate_score(
        [_item(90, True), _item(10, True, ai_check="journal", answer_bool=True)]
    )
    assert manual_yes.score_percent == 100
    assert manual_yes.passed is True

    failed_regular = calculate_score(
        [_item(80, True), _item(20, False), _item(10, True, ai_check="journal")]
    )
    assert failed_regular.score_percent == 80
    assert failed_regular.passed is False


def test_score_boundary_85_and_empty_template():
    exactly_85 = calculate_score([_item(85, True), _item(15, False)])
    assert exactly_85.score_percent == 85
    assert exactly_85.passed is True

    below_85 = calculate_score([_item(84, True), _item(16, False)])
    assert below_85.passed is False

    empty = calculate_score([])
    assert empty.max_points == 0
    assert empty.score_percent == 0
    assert empty.passed is False


def test_score_dynamics():
    assert score_dynamics(70, 85) == 15
    assert score_dynamics(90, 80) == -10
    assert score_dynamics(80, 80) == 0
    assert score_dynamics(None, 80) is None
    assert score_dynamics(80, None) is None
