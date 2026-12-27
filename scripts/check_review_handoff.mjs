/** Synthetic handoff audit only. No production consumer or work order is involved. */
import assert from "node:assert/strict";
import { createHash } from "node:crypto";

// Direct operands of the four residuals, independently of the displayed labels.
// The six channels are the original sources, not six independent fault votes.
const direct = {
  주계: ["meter"],
  "기준 유량": ["meter", "supply", "load"],
  공급압: ["supply"],
  "하류 압력": ["load"],
  "밸브 명령": ["valve"],
  "위치 피드백": ["valve"],
};
const opinions = ["PENDING", "SUPPORTED", "CONTRADICTED", "INSUFFICIENT"];
const supported = (item) => item.review === "SUPPORTED";

export function compareHandoffs(groups, warning = null) {
  const select =
    warning === null
      ? {
          everyItem: () => true,
          anySupported: (_, items) => items.some(supported),
          allSupported: (_, items) => items.every(supported),
          perItem: supported,
        }
      : {
          perItem: supported,
          holdDraft: (item, items) => supported(item) && !items.some(affected),
          bySource: (item) => supported(item) && !affected(item),
        };
  function affected(item) {
    // Compare the frozen catalogue metadata with the separately specified operands.
    return item.source.split(" · ").includes(warning);
  }
  const counts = {};
  for (const [method, include] of Object.entries(select)) {
    const count = { included: 0, extra: 0, missed: 0, contradicted: 0, insufficient: 0, pending: 0 };
    for (const items of groups) {
      for (const item of items) {
        assert.ok(opinions.includes(item.review), "Unknown review");
        const expected =
          item.review === "SUPPORTED" && (warning === null || !direct[warning].includes(item.id));
        if (include(item, items)) {
          count.included++;
          if (!expected) count.extra++;
          if (item.review !== "SUPPORTED") count[item.review.toLowerCase()]++;
        } else if (expected) count.missed++;
      }
    }
    counts[method] = count;
  }
  return counts;
}

export function inspectDrafts(checks, temporal, captures) {
  assert.equal(captures.length, checks.runs.length, "Incomplete browser capture");
  const keys = (runs) => new Set(runs.map((r) => JSON.stringify([r.case, r.seed])));
  const ids = keys(checks.runs);
  assert.equal(ids.size, checks.runs.length, "Duplicate checks catalogue entry");
  assert.equal(ids.size, temporal.runs.length, "Profile catalogue size mismatch");
  assert.deepEqual(ids, keys(temporal.runs), "Catalogue identity mismatch");
  const groups = [],
    endorsed = [];
  let normal = 0,
    unresolved = 0;
  for (const [i, run] of checks.runs.entries()) {
    const { scenario, seed, samples } = captures[i];
    assert.deepEqual([scenario, seed], [run.case, run.seed]);
    const records = temporal.runs.filter((r) => r.case === scenario && r.seed === seed);
    assert.equal(records.length, 1);
    const [record] = records;
    if (!record.match || record.match === "NONE") {
      assert.equal(samples.length, 0);
      if (record.match) normal++;
      else unresolved++;
      continue;
    }
    const positive = checks.checks.filter((c) => run.findings[c.id].outcome === "PRESENT");
    assert.ok(positive.length);
    const unique = new Set();
    const baseline = samples.length && JSON.parse(samples[0].raw);
    for (const { selected, file, raw } of samples) {
      assert.equal(file, `aegis-review-${scenario}-${seed}.json`);
      const draft = JSON.parse(raw);
      assert.deepEqual(
        [draft.schema, draft.mode, draft.source],
        ["aegis-flow-review-1", "SHADOW", "SYNTHETIC"],
      );
      assert.deepEqual(
        [draft.case, draft.seed, draft.windowSha256, draft.profile],
        [scenario, seed, record.windowSha256, record.match],
      );
      assert.deepEqual(
        [draft.startTick, draft.endTickExclusive, draft.hz],
        [temporal.startTick, temporal.endTickExclusive, temporal.hz],
      );
      assert.deepEqual([draft.intervention, draft.recovery], ["UNVERIFIED", "UNVERIFIED"]);
      assert.deepEqual(
        draft.items.map((item) => item.id),
        positive.map((c) => c.id),
      );
      assert.deepEqual(
        draft.items.map((item) => item.review),
        selected,
      );
      unique.add(selected.join("/"));
      const items = draft.items.map((item, index) => {
        const check = positive[index];
        assert.deepEqual([item.unit, item.revision, item.label], [check.unit, check.revision, check.label]);
        assert.deepEqual(item.reading, run.findings[item.id]);
        assert.deepEqual(item.signal, record.findings[item.id]);
        assert.equal(item.observation, temporal.labels[item.signal.signature]);
        for (const key of ["counter", "next", "followUp"]) assert.ok(item[key]?.trim());
        const first = baseline.items[index];
        assert.deepEqual(item, { ...first, review: item.review }, "Opinion changed recorded evidence");
        return { id: item.id, review: item.review, source: check.source };
      });
      groups.push(items);
      if (items.every(supported)) endorsed.push(items);
    }
    assert.equal(unique.size, opinions.length ** positive.length, "Missing opinion combination");
    assert.equal(samples.length, unique.size, "Repeated combination");
  }
  const combinations = compareHandoffs(groups);
  const warnings = {};
  for (const [source, affected] of Object.entries(direct)) {
    const touched = endorsed.filter((items) => items.some((item) => affected.includes(item.id))).length;
    const { perItem, holdDraft, bySource } = compareHandoffs(endorsed, source);
    assert.equal(bySource.extra + bySource.missed, 0);
    warnings[source] = {
      affectedDrafts: touched,
      unrelatedDrafts: endorsed.length - touched,
      ignoredWarningExtra: perItem.extra,
      wholeDraftMissed: holdDraft.missed,
      bySourceExtra: bySource.extra,
      bySourceMissed: bySource.missed,
    };
  }
  assert.equal(combinations.perItem.extra + combinations.perItem.missed, 0);
  return {
    schema: "review-handoff-audit-1",
    mode: "SHADOW",
    source: "SYNTHETIC",
    promotionEligible: false,
    records: captures.length,
    normal,
    unresolved,
    drafts: endorsed.length,
    combinations: groups.length,
    itemOccurrences: groups.flat().length,
    reviewedItems: endorsed.flat().length,
    comparison: combinations,
    sourceCases: endorsed.length * Object.keys(warnings).length,
    warnings,
    transcriptSha256: createHash("sha256").update(JSON.stringify(captures)).digest("hex"),
  };
}

// The regular smoke test checks a real file download. Here capture the exact
// serialized blobs instead of writing hundreds of same-name files in Chrome.
async function captureInBrowser(records) {
  const select = async (field, value) => {
    field.value = value;
    field.dispatchEvent(new Event("change", { bubbles: true }));
    await Promise.resolve();
    if (field.value !== value) throw new Error("Selection rejected");
  };
  const create = URL.createObjectURL;
  const click = HTMLAnchorElement.prototype.click;
  const created = new Map();
  let downloaded;
  const captures = [];
  try {
    URL.createObjectURL = (data) => {
      const url = create.call(URL, data);
      created.set(url, data);
      return url;
    };
    HTMLAnchorElement.prototype.click = function () {
      if (downloaded || !created.has(this.href)) throw new Error("Unexpected or stale download");
      downloaded = { file: this.download, blob: created.get(this.href) };
    };
    for (const [scenario, seed] of records) {
      await select(document.querySelector('select[aria-label="재생 기록"]'), scenario);
      const seedButton = [...document.querySelectorAll(".dl-seeds button")].find(
        (b) => b.textContent === String(seed),
      );
      seedButton.click();
      await Promise.resolve();
      if (seedButton.getAttribute("aria-pressed") !== "true") throw new Error("Seed not selected");
      const lab = document.querySelector(".fck-lab");
      for (let step = 0; step < 4 && lab.dataset.key.includes("-"); step++) {
        const read = lab.querySelector(".fck-actions button");
        if (!read) throw new Error("Cannot open remaining checks");
        read.click();
        await Promise.resolve();
      }
      if (lab.dataset.key.includes("-")) throw new Error("Checks not completed");
      const samples = [];
      captures.push({ scenario, seed, samples });
      const panel = lab.querySelector(".fck-review");
      if (!panel) continue;
      panel.querySelector("summary").click();
      const fields = [...panel.querySelectorAll("select")];
      if (fields.some((f) => f.value !== "PENDING")) throw new Error("Opinion leaked across records");
      let combinations = [[]];
      for (const field of fields) {
        combinations = combinations.flatMap((prefix) =>
          Array.from(field.options, (o) => [...prefix, o.value]),
        );
      }
      for (const selected of combinations) {
        for (const [i, value] of selected.entries()) await select(fields[i], value);
        created.clear();
        downloaded = null;
        panel.querySelector("button").click();
        if (downloaded?.blob.type !== "application/json") throw new Error("No JSON download");
        samples.push({ selected, file: downloaded.file, raw: await downloaded.blob.text() });
      }
    }
    return captures;
  } finally {
    URL.createObjectURL = create;
    HTMLAnchorElement.prototype.click = click;
  }
}

export async function checkReviewHandoff(page, checks, temporal, diskSample) {
  const captures = await page.evaluate(
    captureInBrowser,
    checks.runs.map((run) => [run.case, run.seed]),
  );
  const control = captures.find((c) => c.scenario === "pressure-and-sensor" && c.seed === 1701);
  const sample = control.samples.find((s) => s.selected.join("/") === "CONTRADICTED/SUPPORTED");
  assert.equal(sample.raw, diskSample, "Browser capture differs from downloaded JSON");
  return inspectDrafts(checks, temporal, captures);
}
