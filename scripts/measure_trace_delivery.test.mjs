import assert from "node:assert/strict";
import test from "node:test";
import { analyzeDelivery, analyzeSource } from "./measure_trace_delivery.mjs";

// [number of bytes, write start (ms), write end (ms)], then [bytes, read time (ms)].
const writes = [
	[1, 0, 0],
	[2, 35, 36],
	[1, 50, 51],
	[1, 68, 68],
	[1, 84, 84],
	[1, 100, 101],
];
const reads = [
	[1, 0],
	[3, 80],
	[1, 83],
	[1, 93],
	[1, 110],
];
const limits = { slots: 7, warmupMs: 0, windowMs: 100 };
const analyze = (w = writes, r = reads, window = limits) =>
	analyzeDelivery(w, r, window);

test("partitions each skipped byte by its adjacent boundary", () => {
	const result = analyze();
	assert.equal(result.accepted, 3);
	assert.equal(result.skipped, 3);
	assert.equal(result.generatedTogether, 1);
	assert.equal(result.receivedTogether, 1);
	assert.equal(result.rateLimited, 1);
	assert.equal(result.splitWrites, 0);
	assert.equal(result.writeMaxMs, 1);
	assert.equal(result.receiveGapMaxMs, 80);
	assert.equal(result.dispatchGapMaxMs, 80);
	assert.ok(Math.abs(result.maxLatenessMs - (35 - 1000 / 60)) < 0.001);
});

test("a split write contributes no fictitious sender batching", () => {
	const r = analyze(writes, [
		[1, 0],
		[1, 80],
		[2, 83],
		[2, 93],
		[1, 110],
	]);
	assert.equal(r.generatedTogether, 0);
	assert.equal(r.receivedTogether, 2);
	assert.equal(r.rateLimited, 1);
	assert.equal(r.splitWrites, 1);
	assert.equal(r.skipped, 3);
});

test("carries pending slots into the measurement window, excludes its right edge", () => {
	const result = analyze(writes, reads, {
		slots: 7,
		warmupMs: 90,
		windowMs: 20,
	});
	assert.equal(result.accepted, 1);
	assert.equal(result.skipped, 1);
	assert.equal(result.rateLimited, 1);
	assert.equal(result.generatedTogether, 0);
	assert.equal(result.dispatchGapMaxMs, null);
});

test("counts clean dispatches and uses no absolute cross-process origin", () => {
	const w = Array.from({ length: 7 }, (_, i) => [1, 17 * i, 17 * i + 0.1]);
	const r = Array.from({ length: 7 }, (_, i) => [1, 50000 + 17 * i]);
	const result = analyze(w, r);
	assert.equal(result.accepted, 6);
	assert.equal(result.skipped, 0);
	assert.equal(result.acceptedHz, 60);
	assert.equal(result.dispatchGapMaxMs, 17);
});

test("uses scheduled slot identity for source-only controls, including split edges", () => {
	const all = analyzeSource(writes, limits);
	assert.equal(all.scheduled, 6);
	assert.equal(all.generations, 5);
	assert.equal(all.generatedTogether, 1);
	// Slot 2 shares a write with slot 1 but only slot 2 is in this interval.
	const partial = analyzeSource(writes, {
		slots: 7,
		warmupMs: 30,
		windowMs: 20,
	});
	assert.equal(partial.scheduled, 1);
	assert.equal(partial.generatedTogether, 0);
	assert.throws(() =>
		analyzeSource(writes, { slots: 7, warmupMs: 80, windowMs: 80 }),
	);
	assert.throws(() => analyzeSource(writes.slice(0, -1), limits));
});

test("rejects incomplete, nonmonotonic, malformed and censored traces", () => {
	assert.throws(() => analyze(writes.slice(0, -1), reads));
	assert.throws(() => analyze(writes, reads.slice(1)));
	assert.throws(() => analyze([[1, 1, 0], ...writes.slice(1)]));
	assert.throws(() => analyze([[1, 0, 40], ...writes.slice(1)]));
	assert.throws(() => analyze([[1, 0, 0], [2, 15, 17], ...writes.slice(2)]));
	assert.throws(() => analyze(writes, [[1, 81], ...reads.slice(1)]));
	assert.throws(() => analyze(writes, [[1, NaN], ...reads.slice(1)]));
	assert.throws(() => analyze(writes, [[0, 0], ...reads]));
	assert.throws(() => analyze(writes, reads, { ...limits, windowMs: 111 }));
	assert.throws(() => analyze(writes, reads, { ...limits, windowMs: 0 }));
});
