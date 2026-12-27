"""Causality checks for synthetic, label-blind delivery replay."""

import json
from dataclasses import replace
from datetime import timedelta

import pytest

from scripts import benchmark_flow_delivery as lab


@pytest.fixture(scope="module")
def frames():
    seed, plan = next(row for row in lab.study.plans(controls=False) if row[0] == 4249)
    return list(lab.study.frames(seed, plan, "original"))


def test_registered_ordered_delays_replay_exactly_without_reading_future_rows(frames):
    seed, plan = next(row for row in lab.study.plans(controls=False) if row[0] == 4249)
    for name, condition in (
        ("base", "original"),
        ("limit", "delayed"),
        ("expiry", "expired"),
    ):
        arrivals = lab.wire(frames, name)
        result = lab.deliver(arrivals, 2000)
        assert result.frames == list(lab.study.frames(seed, plan, condition))
        assert all(
            batch.received_at >= result.receipts[batch.sequence] >= batch.observed_at
            for batch in result.frames
        )
        assert all(
            row.receivedAtUtc == batch.received_at
            for batch in result.frames
            for row in batch.rows
        )
        for t in (52000, 52500, 53001, 54000, 54001, 54057):
            cutoff = frames[0].observed_at + timedelta(milliseconds=t)
            prefix = [b for b in arrivals if b.received_at <= cutoff]
            partial = lab.deliver(prefix, 2000, as_of=cutoff)
            assert partial.frames == [
                b for b in result.frames if b.received_at <= cutoff
            ]
    assert frames[52].received_at != result.frames[52].received_at
    assert (
        result.frames[51].received_at
        == result.frames[52].received_at
        == result.frames[53].received_at
    )


def test_timeout_uses_the_oldest_waiting_receipt_and_never_reopens_skipped_rows(frames):
    arrivals = lab.wire(frames, "expiry")
    assert [f.sequence for f in arrivals[49:55]] == [49, 52, 50, 53, 51, 54]
    for budget, late in ((0, [50, 51]), (1000, [51]), (2000, [])):
        report = lab.deliver(arrivals, budget)
        assert report.late == late
        assert [r.sequence for r in report.frames] == [
            i for i in range(121) if i not in late
        ]
        if late:
            emitted = next(batch for batch in report.frames if batch.sequence == 52)
            assert emitted.received_at == frames[52].received_at + timedelta(
                milliseconds=budget
            )


def test_inclusive_timer_exact_duplicate_and_conflicting_copy(frames):
    first, second, third = frames[:3]
    deadline = third.received_at + timedelta(seconds=1)
    second = lab.retime(second, deadline)
    result = lab.deliver([first, third, third, second], 1000)
    assert [f.sequence for f in result.frames] == [0, 1, 2]
    assert result.frames[-1].received_at == deadline
    assert result.duplicates == 1 and not result.late
    assert lab.deliver([first, lab.retime(first, deadline)], 1000).frames == [first]
    with pytest.raises(ValueError, match="conflict"):
        lab.deliver([first, replace(first, rows=first.rows[:-1])], 1000)


def test_detection_clock_includes_processing_and_cannot_escape_a_cutoff(frames):
    wire = lab.wire(frames, "limit")
    cutoff = frames[0].observed_at + timedelta(seconds=48)
    report = lab.deliver(wire, 2000, compute_ms=1, as_of=cutoff)
    assert report.frames[-1].sequence == 44
    full = lab.deliver(wire, 2000, compute_ms=1)
    assert full.frames[45].received_at - frames[45].observed_at == timedelta(
        milliseconds=3001
    )
    assert full.receipts[45] == cutoff
    assert report.frames == [b for b in full.frames if b.received_at <= cutoff]


def test_strict_single_clock_and_run_identity(frames):
    a, b = frames[:2]
    for rows in (
        [a, lab.retime(b, b.observed_at - timedelta(milliseconds=1))],
        [b, a],
        [a, replace(b, run_id="different")],
        [a, replace(b, device_id="elsewhere")],
        [a, replace(b, observed_at=a.observed_at)],
    ):
        with pytest.raises(ValueError):
            lab.deliver(rows, 1000)
    for wait in (-1, 1.5, True):
        with pytest.raises(ValueError):
            lab.deliver([a], wait)


def test_first_alarm_prefix_does_not_change_with_future_values(frames):
    model, _ = lab.study.locked_model()
    key = lab.study.identity(4249)
    ordered = lab.deliver(lab.wire(frames, "expiry"), 2000).frames

    def inspect(tail):
        detector = lab.Probe(key, model)
        rows = ordered[:55] + tail
        for i, b in enumerate(rows):
            detector.accept(
                b,
                continuous=i > 0,
                fresh=(b.received_at - b.observed_at).total_seconds() <= 3,
            )
        return detector.trace_by_sequence

    before = inspect([])
    after = inspect([replace(b, rows=()) for b in ordered[55:]])
    assert before == {k: v for k, v in after.items() if k <= 54}
    assert before[54]["shadow"] == before[54]["v1"] == ("READY", True)
    assert before[54]["trend"] == before[54]["persistence"] == ("READY", False)


def test_first_ready_exception_is_closed_by_the_first_ready_negative():
    detector = lab.Probe(lab.study.identity(4249), None)
    positive, negative, waiting = ("READY", True), ("READY", False), ("WARMING", False)
    detector.sequence = 0

    def decide(v1, ml=negative):
        detector.sequence += 1
        return detector.combine(
            {"v1": v1, "shadow": ml, "persistence": negative, "union": ml}, negative
        )

    decide(waiting)
    fired = decide(positive)
    assert fired["firstReady"] == fired["singleV1"] == positive
    assert fired["withoutML"] == fired["withML"] == negative
    decide(waiting)
    assert decide(negative)["firstReady"] == negative
    later = decide(positive, positive)
    assert later["singleV1"] == later["withML"] == positive
    assert later["firstReady"] == negative


def test_repeated_late_row_is_counted_once_and_conflicts_are_rejected(frames):
    wire = lab.wire(frames, "expiry")
    rejected = next(b for b in wire if b.sequence == 50)
    copy = lab.retime(rejected, wire[-1].received_at)
    replay = lab.deliver([*wire, copy], 0)
    assert replay.late == [50, 51] and replay.duplicates == 1
    assert replay.frames == lab.deliver(wire, 0).frames
    with pytest.raises(ValueError, match="conflict"):
        lab.deliver([*wire, replace(copy, rows=())], 0)


def test_cutoff_requires_an_ordered_input_and_never_relabels_an_observation(frames):
    a, b, c = frames[:3]
    with pytest.raises(ValueError, match="clock"):
        lab.deliver([a, c, b], 2000, as_of=b.received_at)
    with pytest.raises(ValueError):
        lab.deliver([a, replace(b, rows=c.rows)], 2000)


def test_ready_fraction_includes_lost_labelled_slots():
    normal = {"readyFrames": 75, "labeledFrames": 80, "readiness": 75 / 80}
    result = lab.coverage(normal, 100)
    assert result["readiness"] == 75 / 80
    assert result["scheduledReadiness"] == 0.75
    assert result["unscoredFrames"] == 20
    assert "scheduledReadiness" not in normal


def test_onsets_are_paired_by_run_and_observation_time():
    stamp = "2026-03-01T00:00:28+00:00"
    run = {
        "deviceId": "test",
        "runId": "one",
        "models": {m: {"alertOnsets": []} for m in lab.Probe.methods},
    }
    run["models"]["withML"]["alertOnsets"] = [
        {"observedAtUtc": "2026-03-01T00:00:29+00:00", "receivedAtUtc": stamp}
    ]
    run["models"]["firstReady"]["alertOnsets"] = [{"observedAtUtc": stamp}]
    assert lab._onsets(run, stamp) == ["firstReady"]
    with pytest.raises(ValueError, match="pair"):
        lab._recovery_control([("spike", stamp, run)], [dict(run, runId="two")])


def test_same_slope_in_other_direction_exposes_first_ready_tradeoff():
    model, _ = lab.study.locked_model()
    checked = []
    for seed, plan in lab.study.plans(controls=False):
        if plan.fault.direction != -1 or plan.fault.rate_milli_lpm_per_second != 200:
            continue
        key = lab.study.identity(seed)
        packets = list(lab.study.frames(seed, plan, "expired"))
        row = lab._score_run(
            key, packets, lab.study.labels_for(seed, plan), lab.Probe(key, model)
        )
        leads = {
            name: model_run["events"][0]["receivedLeadSeconds"]
            for name, model_run in row["models"].items()
        }
        assert leads["firstReady"] == leads["singleV1"]
        assert leads["withML"] == leads["withoutML"] > 0
        assert leads["firstReady"] - leads["withML"] == pytest.approx(1.007)
        checked.append(seed)
    assert checked == list(range(4213, 4219))


def test_saved_report_and_held_outcomes(tmp_path):
    report = lab.build_report()
    stored = json.loads(
        (lab.ROOT / "docs/evidence/equipment-ai-flow-delivery.json").read_bytes()
    )
    assert report == stored
    assert report["mode"] == "SHADOW" and report["promotionEligible"] is False
    assert [r["seed"] for r in report["focus"]] == list(range(4249, 4255))
    for event in report["focus"]:
        per_second = {tick["sequence"]: tick for tick in event["ticks"]}
        assert all(per_second[n]["availableMs"] == 54001 for n in (51, 52, 53))
        assert all(per_second[n]["signals"]["shadow"] == "WARMING" for n in (52, 53))
        assert per_second[54]["signals"] == {
            "persistence": "READY",
            "shadow": "POSITIVE",
            "trend": "READY",
            "v1": "POSITIVE",
        }
        assert set(per_second[55]["signals"].values()) == {"POSITIVE"}
        leads = event["leadSeconds"]
        assert leads["withML"] == leads["singleV1"] == leads["firstReady"]
        assert leads["withML"] > leads["withoutML"] > 0
    conditions = report["conditions"]
    for name, expected in (("base", 72), ("limit", 48), ("expiry", 36)):
        group = conditions[name]
        assert group["events"]["withML"]["timelyEvents"] == expected
        assert group["events"]["withoutML"]["timelyEvents"] == expected
    assert conditions["expiry"]["stale"] == 7 * 72
    assert conditions["expiry"]["mlVersus"]["firstReady"]["later"] == 6
    assert conditions["expiry"]["mlVersus"]["withoutML"]["earlier"] == 6
    assert conditions["limit"]["stale"] == 0
    assert conditions["processing"]["stale"] == 7 * 72
    assert conditions["discard"]["latePackets"] == 2 * 72
    assert conditions["waitOne"]["latePackets"] == 72
    assert conditions["gap"]["missing"] == 7 * 72
    assert conditions["base"]["controls"]["singleV1"]["falseStarts"] == 20
    assert conditions["base"]["controls"]["withML"]["falseStarts"] == 10
    assert conditions["base"]["controls"]["withoutML"]["falseStarts"] == 10
    assert (
        conditions["gap"]["events"]["withML"]["scheduledReadiness"]
        == conditions["expiry"]["events"]["withML"]["scheduledReadiness"]
    )
    assert (
        conditions["gap"]["events"]["withML"]["readiness"]
        > conditions["expiry"]["events"]["withML"]["readiness"]
    )
    recovery = report["recoveryControl"]
    assert recovery["runs"] == 24
    assert recovery["controls"]["firstReady"]["falseStarts"] == 14
    assert recovery["controls"]["withML"]["falseStarts"] == 10
    pairs = recovery["pulsePairs"]
    assert len(pairs) == len({row["deviceId"] for row in pairs}) == 12
    for kind, total in (("spike", 4), ("pulse2", 5), ("pulse3", 5)):
        assert sum(row["kind"] == kind for row in pairs) == 4
        assert recovery["falseStartsByKind"][kind]["firstReady"] == total
    for row in pairs:
        assert row["baseAt28"] == ["singleV1"]
        assert set(row["gapAt28"]) == {"firstReady", "singleV1"}
    for group in conditions.values():
        for row in group["events"].values():
            assert row["scheduledFrames"] == 8496
            assert row["readyFrames"] <= row["labeledFrames"] <= row["scheduledFrames"]
            assert row["timelyEvents"] + row["lateEvents"] + row["missedEvents"] == 72
    out = tmp_path / "result.json"
    lab.write_report(out, report)
    with pytest.raises(FileExistsError):
        lab.write_report(out, report)
