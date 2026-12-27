import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { inspectDrafts, compareHandoffs } from "./check_review_handoff.mjs";

const meter = { id: "meter", source: "주계 · 기준 유량" };
const supply = { id: "supply", source: "공급압 · 기준 유량" };
const valve = { id: "valve", source: "밸브 명령 · 위치 피드백" };
const load = { id: "load", source: "하류 압력 · 기준 유량" };
const accepted = (item) => ({ ...item, review: "SUPPORTED" });

test("the saved comparison balances across single and paired checks without counting viewports twice", () => {
  function evidence(name) {
    return JSON.parse(readFileSync(new URL(`../docs/evidence/${name}.json`, import.meta.url), "utf8"));
  }
  const report = evidence("equipment-ai-review-handoff");
  const profiles = evidence("equipment-ai-v4-flow-profiles").runs;
  const matched = profiles.filter((p) => p.match && p.match !== "NONE");
  const paired = matched.filter((p) => p.match.includes("+")).length;
  const singles = matched.length - paired;
  assert.deepEqual([singles, paired], [23, 9]);
  assert.equal(report.records, profiles.length);
  assert.equal(report.normal + report.unresolved + report.drafts, profiles.length);
  assert.equal(report.combinations, singles * 4 + paired * 16);
  assert.equal(report.itemOccurrences, singles * 4 + paired * 32);
  const { everyItem, anySupported, allSupported, perItem } = report.comparison;
  assert.equal(everyItem.included, report.itemOccurrences);
  assert.equal(perItem.included, report.itemOccurrences / 4);
  // A pair has six mixed combinations with exactly one supported item.
  assert.equal(anySupported.extra, paired * 6);
  assert.equal(anySupported.contradicted, paired * 2);
  assert.equal(allSupported.missed, paired * 6);
  const warnings = Object.values(report.warnings);
  assert.equal(report.sourceCases, matched.length * 6);
  for (const row of warnings) {
    assert.equal(row.affectedDrafts + row.unrelatedDrafts, matched.length);
    assert.equal(row.bySourceExtra + row.bySourceMissed, 0);
  }
  const affected = warnings.reduce((n, w) => n + w.affectedDrafts, 0);
  const shared = matched.filter((p) => p.match === "OFFSET_LOW+DROP").length;
  assert.equal(affected, 2 * (singles + paired * 2) - shared);
  assert.match(report.transcriptSha256, /^[0-9a-f]{64}$/);
  assert.equal(report.promotionEligible, false);
});

test("one person's counterevidence is local to its item", () => {
  const items = [{ ...meter, review: "CONTRADICTED" }, accepted(supply)];
  const counts = compareHandoffs([items]);
  assert.equal(counts.anySupported.contradicted, 1);
  assert.equal(counts.allSupported.missed, 1);
  assert.equal(counts.perItem.included, 1);
  assert.equal(counts.perItem.extra, 0);
  assert.equal(counts.perItem.missed, 0);
  assert.equal(items[0].review, "CONTRADICTED");
});

test("unreviewed and insufficient are not negative measurements", () => {
  const counts = compareHandoffs([
    [
      { ...meter, review: "PENDING" },
      { ...supply, review: "INSUFFICIENT" },
    ],
  ]);
  assert.equal(counts.everyItem.pending, 1);
  assert.equal(counts.everyItem.insufficient, 1);
  assert.equal(counts.everyItem.contradicted, 0);
  assert.equal(counts.perItem.included, 0);
  assert.throws(() => compareHandoffs([[{ ...meter, review: "APPROVED" }]]));
});

test("an independent source warning affects both users of the reference, not the valve", () => {
  const items = [meter, supply, load, valve].map(accepted);
  const counts = compareHandoffs([items], "기준 유량");
  assert.equal(counts.perItem.extra, 3);
  assert.equal(counts.bySource.included, 1);
  assert.equal(counts.bySource.extra, 0);
  assert.equal(counts.bySource.missed, 0);
  const split = compareHandoffs([[accepted(valve), accepted(load)]], "위치 피드백");
  assert.equal(split.bySource.included, 1);
  assert.equal(split.bySource.missed, 0);
  assert.equal(split.holdDraft.missed, 1);
});

test("relabelled dependencies cannot pass the independent source check", () => {
  const wrong = compareHandoffs([[accepted({ ...meter, source: valve.source })]], "기준 유량");
  assert.equal(wrong.bySource.extra, 1);
});

test("a missing browser capture is not a successful negative control", () => {
  assert.throws(() => inspectDrafts({ runs: [{ case: "absent", seed: 1 }] }, { runs: [] }, []), /capture/i);
});

test("the two catalogues must have exactly the same unique case and seed pairs", () => {
  const run = { case: "normal", seed: 1, match: "NONE" };
  const capture = { scenario: "normal", seed: 1, samples: [] };
  const checks = { runs: [run, run] };
  const temporal = { runs: [run, { ...run, seed: 2 }] };
  assert.throws(() => inspectDrafts(checks, temporal, [capture, capture]), /catalogue/i);
  assert.throws(() => inspectDrafts({ runs: [run] }, temporal, [capture]), /catalogue/i);
});

test("a review cannot substitute a different file or change a measured value", () => {
  const finding = { outcome: "PRESENT", peakValue: 2 };
  const signal = { signature: "OFFSET_HIGH" };
  const run = { case: "bias", seed: 1, findings: { meter: finding } };
  const checks = { runs: [run], checks: [{ ...meter, unit: "L/min", revision: "1", label: "대조" }] };
  const record = { ...run, match: "OFFSET_HIGH", findings: { meter: signal }, windowSha256: "0".repeat(64) };
  const temporal = {
    runs: [record],
    labels: { OFFSET_HIGH: "편차" },
    startTick: 0,
    endTickExclusive: 60,
    hz: 60,
  };
  const samples = ["PENDING", "SUPPORTED", "CONTRADICTED", "INSUFFICIENT"].map((review) => {
    const draft = {
      schema: "aegis-flow-review-1",
      mode: "SHADOW",
      source: "SYNTHETIC",
      case: run.case,
      seed: run.seed,
      windowSha256: record.windowSha256,
      profile: record.match,
      startTick: 0,
      endTickExclusive: 60,
      hz: 60,
      intervention: "UNVERIFIED",
      recovery: "UNVERIFIED",
      items: [
        {
          id: "meter",
          unit: "L/min",
          revision: "1",
          label: "대조",
          reading: finding,
          signal,
          observation: "편차",
          next: "대조",
          counter: "반증",
          followUp: "관찰",
          review,
        },
      ],
    };
    return { selected: [review], file: "aegis-review-bias-1.json", raw: JSON.stringify(draft) };
  });
  function verify() {
    return inspectDrafts(checks, temporal, [{ scenario: "bias", seed: 1, samples }]);
  }
  assert.equal(verify().combinations, 4);
  samples[2].file = "aegis-review-bias-2.json";
  assert.throws(verify);
  samples[2].file = samples[1].file;
  const changed = JSON.parse(samples[2].raw);
  changed.items[0].reading.peakValue = -2;
  samples[2].raw = JSON.stringify(changed);
  assert.throws(verify);
});
