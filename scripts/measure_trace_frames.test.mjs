import assert from "node:assert/strict";
import test from "node:test";
import { assessTrace, conditions, nextSlot, pulseReceiver } from "./measure_trace_frames.mjs";

test("two orders balance every rate and disclosure state", () => {
	assert.deepEqual(conditions.slice(4), conditions.slice(0, 4).reverse());
	assert.deepEqual(
		conditions.slice(0, 4).map(({ hz, open }) => [hz, open]),
		[
			[1, false],
			[1, true],
			[60, true],
			[60, false],
		],
	);
});

test("a delayed producer skips slots instead of replaying a burst", () => {
	assert.equal(nextSlot(0, 0, 60), 1);
	assert.equal(nextSlot(1, 500, 60), 31);
	assert.equal(nextSlot(1, 499, 60), 31);
	assert.equal(nextSlot(1, 2400, 1), 3);
});

test("clock pulses count missed deadlines and never send a catch-up burst", () => {
	const sent = [];
	const pulse = pulseReceiver(60, (skipped) => sent.push(skipped));
	pulse(1, 10);
	pulse(3, 60);
	pulse(1, 61);
	pulse(1, 76);
	pulse(1, 93);
	assert.deepEqual(sent, [0, 2, 1, 0]);
});

function sample(hz = 60, open = true) {
	const begin = 100000;
	const frames = Array.from({ length: 901 }, (_, i) => (i * 1000) / 60);
	const sent = Array.from({ length: hz * 15 }, (_, i) => ({
		sequence: i + 1000,
		stamp: new Date(begin + Math.round((1000 * i) / hz)).toISOString(),
		at: begin + (1000 * i) / hz,
		value: 10 + i / 1000,
		skipped: 0,
		delivered: true,
	}));
	const shown = sent
		.filter((_, i) => i % Math.max(1, (hz / 8) | 0) === 0)
		.map(({ stamp, value, sequence }) => ({
			at: Date.parse(stamp) + 10,
			stamp,
			value: String(value),
			sequence: open ? sequence : null,
			raw: open ? `${value} L/min` : null,
		}));
	return {
		hz,
		open,
		sent,
		capture: {
			begin,
			frames,
			shown,
			warmed: true,
			visible: true,
			bad: 0,
			tasks: [],
		},
	};
}

test("counts intervals, not callbacks, and distinct UI updates separately from send rate", () => {
	for (const condition of conditions.slice(0, 4)) {
		const { hz, open } = condition;
		const result = assessTrace(sample(hz, open));
		assert.deepEqual(result.failures, []);
		assert.equal(result.frames, 900);
		assert.equal(result.fps, 60);
		assert.equal(result.sent, hz * 15);
		assert.equal(result.actualHz, hz);
		assert.equal(result.distinctShown, hz === 1 ? 15 : 129);
	}
});

test("16.8 ms frame limit tolerates floating subtraction only", () => {
	for (const gap of [16.8, 16.801]) {
		const input = sample();
		input.capture.frames = input.capture.frames.map((_, i) => i * gap);
		const result = assessTrace(input);
		assert.equal(result.p95, gap);
		assert.equal(result.failures.includes("FRAME_P95"), gap > 16.8);
	}
});

test("average FPS cannot mask a single stall; long tasks remain separate", () => {
	const input = sample();
	input.capture.frames[10] += 10;
	input.capture.tasks = [{ at: 100200, duration: 65 }];
	const result = assessTrace(input);
	assert.equal(result.fps, 60);
	assert.equal(result.over25, 1);
	assert.equal(result.taskMax, 65);
	assert.ok(result.failures.includes("FRAME_GAP"));
});

test("report contains aggregates only, not timestamps, packet IDs or event records", () => {
	const input = sample();
	input.capture.tasks = [{ at: 100200, duration: 55 }];
	const row = assessTrace(input);
	assert.equal(row.taskCount, 1);
	assert.equal(row.taskMax, 55);
	for (const key of [
		"begin",
		"firstShown",
		"lastShown",
		"lag",
		"tasks",
		"shown",
		"raw",
	]) {
		assert.ok(!(key in row), key);
	}
});

test("a missing edge send or absent counters cannot be counted as a pass", () => {
	const input = sample();
	input.sent.pop();
	assert.ok(assessTrace(input).failures.includes("SEND_CADENCE"));
	const missing = sample();
	delete missing.capture.bad;
	assert.ok(assessTrace(missing).failures.length);
});

test("hidden, cold, truncated and uninstrumented windows do not pass", () => {
	for (const patch of [
		{ visible: false },
		{ warmed: false },
		{ tasks: null },
		{ frames: [] },
		{ frames: [0, 16.7] },
		{ bad: 1 },
	]) {
		const input = sample();
		Object.assign(input.capture, patch);
		assert.ok(assessTrace(input).failures.length);
	}
});

test("missing, skipped, bunched or failed sends and warm-up-only output fail", () => {
	for (const change of [
		(sent) => sent.splice(250, 5),
		(sent) => {
			sent[300].delivered = false;
		},
		(sent) => {
			sent[200].skipped = 1;
		},
		(sent) => {
			sent[400].at = sent[399].at + 1;
		},
		(sent) => {
			sent[1].sequence = sent[0].sequence;
		},
		(sent) => {
			for (const row of sent) row.at -= 30000;
		},
	]) {
		const input = sample();
		change(input.sent);
		assert.ok(assessTrace(input).failures.includes("SEND_CADENCE"));
	}
});

test("rejects stale, missing, mixed or regressing displayed evidence in either mode", () => {
	for (const change of [
		(seen) => seen.splice(1),
		(seen) => seen.splice(0),
		(seen) => {
			seen[4].sequence = 9999;
		},
		(seen) => {
			seen[4].raw = "9.875 L/min";
		},
		(seen) => {
			seen[4].stamp = "unknown";
		},
		(seen) => {
			seen[4].value = "0";
		},
		(seen) => {
			seen[4].at += 3001;
		},
		(seen) => {
			seen[4] = { ...seen[2], at: seen[4].at };
		},
	]) {
		const input = sample();
		change(input.capture.shown);
		assert.ok(assessTrace(input).failures.includes("DISPLAY_INTEGRITY"));
	}
	const closed = sample(1, false);
	closed.capture.shown[3].value = "10";
	assert.ok(assessTrace(closed).failures.includes("DISPLAY_INTEGRITY"));
});
