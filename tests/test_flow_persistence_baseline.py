from datetime import UTC, datetime, timedelta

import pytest

from scripts.flow_persistence_baseline import SustainedExceedance

START = datetime(2026, 1, 1, tzinfo=UTC)


def at(seconds):
    return START + timedelta(seconds=seconds)


def test_warns_at_two_elapsed_seconds_and_stays_active():
    detector = SustainedExceedance()

    assert not detector.accept(at(0), -1.5)
    assert not detector.accept(at(1.5), -1.5)
    assert not detector.accept(at(1.999), -1.5)
    assert detector.accept(at(2), -1.5)
    assert detector.accept(at(3), -1.5)


@pytest.mark.parametrize("residual", [1.49, None, float("nan"), float("inf")])
def test_below_limit_or_invalid_residual_clears_active_warning(residual):
    detector = SustainedExceedance()
    for elapsed in (0, 1, 2):
        active = detector.accept(at(elapsed), 2.0)
    assert active

    assert not detector.accept(at(3), residual)
    assert not detector.accept(at(4), 2.0)
    assert not detector.accept(at(5), 2.0)
    assert detector.accept(at(6), 2.0)


@pytest.mark.parametrize(("resume", "continuous"), [(3, False), (3.501, True)])
def test_interruption_does_not_bridge_old_samples_but_uses_current_frame(
    resume, continuous
):
    detector = SustainedExceedance()
    for elapsed in (0, 1, 2):
        active = detector.accept(at(elapsed), 2.0)
    assert active

    assert not detector.accept(at(resume), 2.0, continuous=continuous)
    assert not detector.accept(at(resume + 1), 2.0)
    assert detector.accept(at(resume + 2), 2.0)


def test_ignored_orders_do_not_interrupt_or_create_a_warning():
    detector = SustainedExceedance()

    assert not detector.accept(at(0), 2.0)
    assert not detector.accept(at(1), 2.0)
    assert not detector.accept(at(1), 2.0)
    assert not detector.accept(at(0.5), None, continuous=False)
    assert detector.accept(at(2), 2.0)
    assert detector.accept(at(1.5), None)


def test_rejects_a_naive_timestamp():
    with pytest.raises(ValueError, match="timezone"):
        SustainedExceedance().accept(START.replace(tzinfo=None), 2.0)
