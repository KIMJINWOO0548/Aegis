// Offline timing diagnostic only. A completed report is not a cadence pass.
// Run with node scripts/measure_trace_delivery.mjs <python> [--memory].
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { pulseReceiver } from "./measure_trace_frames.mjs";

const hz = 60;
const defaults = { slots: hz * 45, warmupMs: 3000, windowMs: 15000 };

function quantile(values, p) {
	if (!values.length) return null;
	return [...values].sort((a, b) => a - b)[Math.ceil(values.length * p) - 1];
}

function indexWrites(writes, { slots, warmupMs, windowMs }) {
	assert.ok(
		Number.isSafeInteger(slots) && slots > 0 && slots <= defaults.slots,
	);
	assert.ok(
		Number.isFinite(warmupMs) &&
			warmupMs >= 0 &&
			Number.isFinite(windowMs) &&
			windowMs > 0 &&
			(warmupMs + windowMs) * hz <= slots * 1000,
	);
	const writeFor = [];
	let previousEnd = 0;
	// Byte order identifies slots. Never subtract a Python stamp from a Node stamp.
	for (const [i, [count, begin, end]] of writes.entries()) {
		assert.ok(
			Number.isSafeInteger(count) &&
				count > 0 &&
				writeFor.length + count <= slots,
		);
		assert.ok(
			Number.isFinite(begin) &&
				Number.isFinite(end) &&
				begin >= previousEnd &&
				end >= begin,
		);
		const latestDue = ((writeFor.length + count - 1) * 1000) / hz;
		assert.ok(begin + 0.001 >= latestDue, "Slot sent before it was due");
		previousEnd = end;
		for (let k = 0; k < count; k++) writeFor.push(i);
	}
	assert.equal(writeFor.length, slots, "Incomplete clock output");
	return writeFor;
}

// Fix the source denominator by due slot, even when a write crosses an edge.
export function analyzeSource(writes, limits = defaults) {
	const { warmupMs, windowMs } = limits;
	const writeFor = indexWrites(writes, limits);
	const late = [];
	const calls = new Set();
	for (const [i, id] of writeFor.entries()) {
		const due = (i * 1000) / hz;
		if (due < warmupMs || due >= warmupMs + windowMs) continue;
		late.push(writes[id][1] - due);
		calls.add(id);
	}
	assert.ok(late.length, "Empty source window");
	return {
		scheduled: late.length,
		generations: calls.size,
		generatedTogether: late.length - calls.size,
		p95LatenessMs: quantile(late, 0.95),
		maxLatenessMs: quantile(late, 1),
	};
}

export function analyzeDelivery(writes, reads, limits = defaults) {
	const { slots, warmupMs, windowMs } = limits;
	const writeFor = indexWrites(writes, limits);

	const readFor = [];
	const groups = [];
	let first = 0;
	const receive = pulseReceiver(hz, (skipped) => {
		const end = readFor.length;
		assert.equal(end - first, skipped + 1);
		const at = reads[readFor[end - 1]][1] - reads[0][1];
		groups.push({ first, end, at, skipped });
		first = end;
	});
	let previous = -Infinity;
	for (const [i, [count, at]] of reads.entries()) {
		assert.ok(
			Number.isSafeInteger(count) &&
				count > 0 &&
				readFor.length + count <= slots,
		);
		assert.ok(Number.isFinite(at) && at >= previous);
		previous = at;
		for (let k = 0; k < count; k++) readFor.push(i);
		receive(count, at);
	}
	assert.equal(readFor.length, slots, "Incomplete callback record");
	const limit = warmupMs + windowMs;
	assert.ok(groups.at(-1).at >= limit, "Incomplete dispatch window");
	const window = groups.filter(({ at }) => at >= warmupMs && at < limit);
	assert.ok(window.length, "No dispatch in measurement window");
	const late = [],
		writeTimes = [],
		receiveGaps = [],
		dispatchGaps = [];
	let generatedTogether = 0,
		receivedTogether = 0,
		rateLimited = 0,
		splitWrites = 0,
		skipped = 0;
	for (const [index, group] of window.entries()) {
		if (index > 0) dispatchGaps.push(group.at - window[index - 1].at);
		skipped += group.skipped;
		for (let i = group.first; i < group.end; i++) {
			const [, begin, end] = writes[writeFor[i]];
			late.push(begin - (i * 1000) / hz);
			writeTimes.push(end - begin);
			const sameRead = readFor[i] === readFor[i - 1];
			const sameWrite = writeFor[i] === writeFor[i - 1];
			if (i > 0 && !sameRead) {
				if (sameWrite) splitWrites++;
				receiveGaps.push(reads[readFor[i]][1] - reads[readFor[i - 1]][1]);
			}
			// N bytes in a dispatch replace N-1 scheduled sends. Classify those
			// boundaries once, including any carried across the warm-up boundary.
			if (i === group.first) continue;
			if (!sameRead) rateLimited++;
			else if (sameWrite) generatedTogether++;
			else receivedTogether++;
		}
	}
	assert.equal(generatedTogether + receivedTogether + rateLimited, skipped);
	assert.equal(late.length, window.length + skipped);
	return {
		accepted: window.length,
		acceptedHz: (window.length * 1000) / windowMs,
		skipped,
		generatedTogether,
		receivedTogether,
		rateLimited,
		splitWrites,
		p95LatenessMs: quantile(late, 0.95),
		maxLatenessMs: quantile(late, 1),
		writeMaxMs: quantile(writeTimes, 1),
		receiveGapMaxMs: quantile(receiveGaps, 1),
		dispatchGapP95Ms: quantile(dispatchGaps, 0.95),
		dispatchGapMaxMs: quantile(dispatchGaps, 1),
		outside: dispatchGaps.filter(
			(ms) => ms < 500 / hz - 1 || ms > 1500 / hz + 1,
		).length,
	};
}

async function capture(python, memoryOnly) {
	const probe = fileURLToPath(
		new URL("./probe_trace_clock.py", import.meta.url),
	);
	const args = ["-I", "-S", probe];
	if (memoryOnly) args.push("--memory");
	const child = spawn(python, args, {
		windowsHide: true,
		stdio: ["ignore", "pipe", "pipe"],
	});
	const closed = once(child, "close");
	const reads = [];
	let meta = "",
		malformed = false;
	child.stderr.setEncoding("utf8");
	child.stderr.on("data", (chunk) => {
		meta += chunk;
	});
	child.stdout.on("data", (buf) => {
		reads.push([buf.length, performance.now()]);
		if (!buf.every((b) => b === 46)) malformed = true;
	});
	const timeout = setTimeout(() => child.kill(), 90000);
	try {
		const [code] = await closed;
		assert.ok(code === 0 && !malformed, "Clock probe interrupted or malformed");
		const writes = JSON.parse(meta);
		const source = analyzeSource(writes);
		if (memoryOnly) {
			assert.equal(reads.length, 0, "Unexpected output in memory control");
			return { source };
		}
		return { source, delivery: analyzeDelivery(writes, reads) };
	} finally {
		clearTimeout(timeout);
	}
}

if (
	process.argv[1] &&
	resolve(process.argv[1]) === fileURLToPath(import.meta.url)
) {
	const memoryOnly = process.argv[3] === "--memory";
	assert.ok(
		process.argv.length === (memoryOnly ? 4 : 3),
		"Usage: node scripts/measure_trace_delivery.mjs <python> [--memory]",
	);
	const trials = [];
	for (let i = 0; i < 4; i++)
		trials.push(await capture(process.argv[2], memoryOnly));
	console.log(
		JSON.stringify(
			{
				schemaVersion: "trace-clock-probe-1",
				transport: memoryOnly ? "memory" : "pipe",
				hz,
				...defaults,
				trials,
			},
			null,
			2,
		),
	);
}
