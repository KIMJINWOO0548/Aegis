from dataclasses import replace

import pytest

from aegis.flow_recovery import Context, Evidence, Window, assess_recovery

N = 3600
BASE = Context("AUTO", "R1", "NOMINAL", 10.0)


def cycle(index, samples=(10.0,) * N, **kwargs):
    return Window(str(index), index * 6000, BASE, samples, **kwargs)


def history(**changes):
    return replace(
        Evidence(
            BASE,
            cycle(0),
            (cycle(1), cycle(2), cycle(3)),
            observed_until_tick=108000,
            action_confirmed=True,
            measurement_independent=True,
            control_normal=True,
            cause_cleared=True,
            product_ok=True,
            neighbors_ok=True,
        ),
        **changes,
    )


def test_requires_full_stable_minute_and_three_followup_cycles():
    result = assess_recovery(history())
    assert result.state == "VERIFIED"
    assert result.selected == ("1", "2", "3")
    assert result.reasons == ()
    assert result.recurrence_tick is None
    assert all(w.longest_stable_ticks == N for w in result.windows)


def test_absent_manifest_evidence_never_defaults_to_healthy():
    result = assess_recovery(Evidence(BASE, cycle(0), history().cycles))
    assert result.state == "INCONCLUSIVE"
    assert "UNCONFIRMED_ACTION" in result.reasons
    assert "INCOMPLETE_OBSERVATION" in result.reasons
    assert not result.windows


@pytest.mark.parametrize("band", ["", "IDLE", "NO_LOAD", "UNKNOWN"])
def test_no_load_is_not_a_valid_comparison_baseline(band):
    with pytest.raises(ValueError):
        assess_recovery(history(context=replace(BASE, load_band=band)))


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("action_confirmed", "UNCONFIRMED_ACTION"),
        ("measurement_independent", "SHARED_MEASUREMENT"),
        ("control_normal", "CONTROL_NOT_CONFIRMED"),
        ("cause_cleared", "CAUSE_NOT_CLEARED"),
        ("product_ok", "PRODUCT_NOT_CONFIRMED"),
        ("neighbors_ok", "NEIGHBOR_IMPACT"),
    ],
)
def test_required_axes_cannot_be_inferred_from_stable_flow(field, reason):
    for missing in (False, None, 1):
        result = assess_recovery(history(**{field: missing}))
        assert result.state == "INCONCLUSIVE"
        assert result.reasons == (reason,)


@pytest.mark.parametrize(
    "context",
    [
        replace(BASE, mode="MANUAL"),
        replace(BASE, recipe="R2"),
        replace(BASE, load_band="IDLE"),
        replace(BASE, target_lpm=9.9),
    ],
)
def test_other_context_cannot_verify_the_original_problem(context):
    wrong = replace(cycle(1), context=context)
    result = assess_recovery(history(cycles=(wrong, cycle(2), cycle(3))))
    assert result.windows[1].role == "EXCLUDED"
    assert result.state == "INCONCLUSIVE"
    assert result.selected == ("2", "3")
    retry = assess_recovery(history(cycles=(wrong, cycle(2), cycle(3), cycle(4))))
    assert retry.state == "VERIFIED"
    assert retry.selected == ("2", "3", "4")
    assert assess_recovery(
        history(initial=replace(cycle(0), context=context))
    ).state == ("INCONCLUSIVE")


def test_poor_first_cycle_cannot_be_replaced_by_a_better_fourth():
    poor = cycle(1, (None,) * 201 + (10.0,) * 3799)
    result = assess_recovery(history(cycles=(poor, cycle(2), cycle(3), cycle(4))))
    assert result.selected == ("1", "2", "3")
    assert result.windows[-1].role == "EXTRA"
    assert result.windows[1].quality_ratio == pytest.approx(3799 / 4000)
    assert result.reasons == ("LOW_QUALITY",)
    assert result.state == "INCONCLUSIVE"


def test_inclusive_limits_and_exact_quality():
    samples = (None,) * 200 + (9.75, 10.25) * 1900
    result = assess_recovery(history(initial=cycle(0, samples)))
    assert result.state == "VERIFIED"
    assert result.windows[0].quality_ratio == 0.95


@pytest.mark.parametrize("bad", [None, False, float("nan"), float("inf"), 10.25001])
def test_disconnected_periods_do_not_add_up_to_a_minute(bad):
    split = (10.0,) * 1800 + (bad,) + (10.0,) * 1800
    result = assess_recovery(history(initial=cycle(0, split)))
    assert result.state == "INCONCLUSIVE"
    assert "SHORT_STABILITY" in result.reasons
    assert result.windows[0].longest_stable_ticks == 1800


def test_gap_is_disqualifying_even_if_another_minute_is_stable():
    result = assess_recovery(history(initial=cycle(0, (10.0,) * 4000, gap_ticks=(14,))))
    assert result.reasons == ("GAP",)
    assert result.windows[0].longest_stable_ticks == 3985


def test_late_loss_of_stability_blocks_confirmation_but_does_not_identify_cause():
    transient = cycle(1, (10.0,) * N + (11.0,))
    result = assess_recovery(history(cycles=(transient, cycle(2), cycle(3))))
    assert result.state == "INCONCLUSIVE"
    assert "LATE_DEVIATION" in result.reasons
    assert result.recurrence_tick is None


def test_late_independently_confirmed_recurrence_overrides_missing_evidence():
    evidence = history(neighbors_ok=False)
    fourth = replace(
        cycle(4, recurrence_tick=24001), context=replace(BASE, recipe="R2")
    )
    result = assess_recovery(replace(evidence, cycles=evidence.cycles + (fourth,)))
    assert result.state == "RECURRENT"
    assert result.recurrence_tick == 24001
    assert "NEIGHBOR_IMPACT" in result.reasons
    assert "RECURRENCE" in result.reasons


def test_confirmation_between_cycles_counts_and_future_confirmations_are_hidden():
    result = assess_recovery(history(recurrence_ticks=(26000, 4010, 108000)))
    assert result.state == "RECURRENT"
    assert result.recurrence_tick == 4010
    early = assess_recovery(history(observed_until_tick=4010, recurrence_ticks=(4010,)))
    assert early.recurrence_tick is None
    assert early.state == "INCONCLUSIVE"
    assert assess_recovery(history(recurrence_ticks=(108000,))).state == "VERIFIED"


def test_earliest_confirmed_recurrence_across_multiple_sources():
    first = cycle(1, recurrence_tick=6020)
    result = assess_recovery(
        history(cycles=(first, cycle(2), cycle(3)), recurrence_ticks=(6030, 6050))
    )
    assert result.recurrence_tick == 6020
    assert result.reasons.count("RECURRENCE") == 1


def test_no_access_to_future_observations_or_next_30_minute_period():
    evidence = history()
    end = Window("last", 107999, BASE, (10.0, 14.0), recurrence_tick=108000)
    extra = evidence.cycles + (end,)
    closed = assess_recovery(history(cycles=extra, observed_until_tick=109000))
    assert closed.state == "VERIFIED"
    assert closed.recurrence_tick is None
    assert closed.windows[-1].longest_stable_ticks == 1
    early = assess_recovery(history(cycles=extra, observed_until_tick=107999))
    assert early.state == "INCONCLUSIVE"
    assert len(early.windows) == 4
    assert early.reasons == ("INCOMPLETE_OBSERVATION",)
    last = replace(end, recurrence_tick=107999)
    seen = assess_recovery(history(cycles=evidence.cycles + (last,)))
    assert seen.state == "RECURRENT"


def test_cutoff_never_credits_an_incomplete_required_cycle():
    third = Window("last", 104400, BASE, (10.0,) * 3601)
    result = assess_recovery(history(cycles=(cycle(1), cycle(2), third)))
    assert result.state == "INCONCLUSIVE"
    assert "WINDOW_INCOMPLETE" in result.reasons


@pytest.mark.parametrize(
    "bad",
    [
        replace(cycle(2), cycle_id="1"),
        replace(cycle(2), start_tick=6010),
        replace(cycle(2), recurrence_tick=11999),
        replace(cycle(2), gap_ticks=(True,)),
        replace(cycle(2), cycle_id=" "),
    ],
)
def test_duplicate_unordered_and_invalid_evidence_is_rejected(bad):
    with pytest.raises(ValueError):
        assess_recovery(history(cycles=(cycle(1), bad, cycle(3))))
