"""All review paths, including unanswered and contradictory evidence."""

from dataclasses import replace
from itertools import product

import pytest

from aegis.flow_checks import (
    CHECKS,
    ORDER,
    PATTERNS,
    Access,
    advance,
    inspect_state,
    start_review,
)


def test_audit_never_reopens_known_or_missing_records():
    from aegis.flow_checks import audit

    def read(name):
        assert name == "load"
        return "ABSENT"

    assert audit("11-?", read) == "110?"
    assert audit("11--", lambda _: "PRESENT") == "1111"
    assert audit("1-?0", pytest.fail) == "1-?0"
    assert audit("11--", lambda _: "UNKNOWN") == "11??"


def test_partial_record_cannot_hide_contradiction_at_an_ambiguous_stop():
    from aegis.flow_checks import audit

    for key in map("".join, product("-01?", repeat=4)):
        if inspect_state(key).state not in ("MATCH", "AMBIGUOUS"):
            continue

        def present(name, key=key):
            assert key[ORDER.index(name)] == "-"
            return "PRESENT"

        assert audit(key, present) == key.replace("-", "1")
    assert inspect_state("1?--").state == "AMBIGUOUS"
    assert inspect_state(audit("1?--", lambda _: "PRESENT")).state == "CONFLICT"


def grants():
    return {
        c.id: Access(
            revision=c.revision,
            readable=True,
            approved=True,
            quality_ok=True,
            expires_tick=601,
            source=c.source,
            role="LAB_REVIEWER",
        )
        for c in CHECKS
    }


def test_no_implicit_authority_or_cross_mode_access():
    assert start_review({}, tick=600) == "????"
    assert start_review(grants(), tick=600) == "----"
    assert start_review(grants(), tick=601) == "????"
    assert start_review(grants(), tick=600, mode="ADVISORY") == "????"
    assert inspect_state("????").state == "AMBIGUOUS"
    assert not inspect_state("????").choices


@pytest.mark.parametrize(
    "changes",
    [
        {"approved": False},
        {"readable": False},
        {"quality_ok": False},
        {"quality_ok": 1},
        {"revision": "revoked"},
        {"source": "substitute"},
        {"role": "OPERATOR"},
        {"expires_tick": True},
        {"expires_tick": 600},
    ],
)
def test_exclude_invalid_procedure_without_discarding_its_hypotheses(changes):
    access = grants()
    access["meter"] = replace(access["meter"], **changes)
    key = start_review(access, tick=600)
    assert key == "?---"
    assert inspect_state(key).candidates == inspect_state("----").candidates
    assert not any(c.id == "meter" for c in inspect_state(key).choices)


def test_ask_one_useful_question_and_charge_nonresponse_once():
    key = advance("----", "meter", "UNKNOWN")
    assert key == "?---"
    assert len(inspect_state(key).candidates) == len(PATTERNS)
    with pytest.raises(ValueError):
        advance(key, "meter", "ABSENT")
    assert advance(key, "supply", "PRESENT") == "?1--"
    assert inspect_state("?1--").state == "AMBIGUOUS"
    assert not inspect_state("?1--").choices


def test_an_independent_source_wins_ties_before_cost():
    # After a negative meter check, load and valve split the same number
    # of patterns, but load shares the reference used by the meter check.
    assert inspect_state("----").choices[0].id == "meter"
    node = inspect_state("0---")
    assert node.choices[0].id == "valve"
    assert node.choices[0].present == 2
    assert node.choices[0].absent == 3


def test_composite_pattern_is_provisional_and_further_evidence_can_refute_it():
    node = inspect_state("11--")
    assert node.state == "MATCH"
    assert node.candidates == ("MS",)
    assert inspect_state("111-").state == "CONFLICT"
    assert inspect_state("0-11").candidates == ("LV",)
    assert inspect_state("0000").candidates == ("NONE",)
    with pytest.raises(ValueError):
        advance("11--", "valve", "PRESENT")


@pytest.mark.parametrize("key", ["", "----0", "-1a-", " 1--", "----\n", None, 1000])
def test_invalid_states_never_return_suggestions(key):
    with pytest.raises(ValueError):
        inspect_state(key)


@pytest.mark.parametrize(
    "name,result", [("other", "PRESENT"), ("meter", "BAD"), ("meter", True)]
)
def test_invalid_check_does_not_mutate_state(name, result):
    with pytest.raises(ValueError):
        advance("----", name, result)


def test_exhaustive_candidate_preservation_minimax_and_stop():
    assert ORDER == ("meter", "supply", "load", "valve")
    for values in product("-01?", repeat=4):
        key = "".join(values)
        node = inspect_state(key)
        possible = {
            name
            for name, pattern in PATTERNS.items()
            if all(
                v in "-?" or (v == "1") == (signal in pattern)
                for signal, v in zip(ORDER, key, strict=True)
            )
        }
        assert set(node.candidates) == possible
        useful = {
            signal
            for signal, v in zip(ORDER, key, strict=True)
            if v == "-" and {signal in PATTERNS[p] for p in possible} == {True, False}
        }
        assert {c.id for c in node.choices} == useful
        if useful:
            assert node.state == "NEXT"
            worst = []
            for c in node.choices:
                left = inspect_state(advance(key, c.id, "PRESENT"))
                right = inspect_state(advance(key, c.id, "ABSENT"))
                assert (len(left.candidates), len(right.candidates)) == (
                    c.present,
                    c.absent,
                )
                assert not set(left.candidates).intersection(right.candidates)
                worst.append(max(c.present, c.absent))
            assert worst == sorted(worst)
        else:
            assert node.state == (
                "CONFLICT"
                if not possible
                else "MATCH"
                if len(possible) == 1
                else "AMBIGUOUS"
            )
