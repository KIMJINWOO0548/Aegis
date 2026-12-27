// Control for the 60 Hz SignalR benchmark. No WebSocket, Chrome, gateway or worker.
// A successful exit means the measurement completed. This is not a cadence gate.
// Run from the repository root with node scripts/measure_trace_clock.mjs <python>.
import { strict as assert } from "node:assert";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { fileURLToPath } from "node:url";
import { pulseReceiver } from "./measure_trace_frames.mjs";

const python = process.argv[2];
if (!python || process.argv.length !== 3) {
	throw new Error("Usage: node scripts/measure_trace_clock.mjs <python>");
}
const clock = fileURLToPath(new URL("./trace_clock.py", import.meta.url));
const hz = 60;
const warmupMs = 3000;
const windowMs = 15000;

async function capture() {
	const child = spawn(python, ["-I", "-S", clock], {
		windowsHide: true,
		stdio: ["ignore", "pipe", "ignore"],
	});
	const exit = once(child, "exit");
	const slots = [];
	let first = null,
		batch = 0,
		count = 0,
		stamp = 0,
		ended = false;
	const accept = pulseReceiver(hz, (skipped) => {
		assert.equal(count, 1 + skipped);
		// N input callbacks with K bytes become one dispatch. K-N slots arrived
		// in batches. The other N-1 callbacks were closer than half a period.
		slots.push({ at: stamp - first, skipped, batch, short: skipped - batch });
		batch = 0;
		count = 0;
	});
	const timeout = setTimeout(() => child.kill(), 40000);
	child.stdout.on("data", (buf) => {
		if (ended) return;
		stamp = performance.now();
		first ??= stamp;
		batch += buf.length - 1;
		count += buf.length;
		accept(buf.length, stamp);
		if (stamp - first >= warmupMs + windowMs + 50) {
			ended = true;
			child.kill();
		}
	});
	try {
		await exit;
	} finally {
		clearTimeout(timeout);
	}
	assert.ok(ended, "Clock stopped before the observation window ended");
	// Attribute skipped slots to their eventual dispatch, just like assessTrace.
	const win = slots.filter(
		(x) => x.at >= warmupMs && x.at < warmupMs + windowMs,
	);
	assert.ok(win.length > 1, "Not enough dispatches to calculate intervals");
	const sum = (k) => win.reduce((s, x) => s + x[k], 0);
	assert.equal(sum("skipped"), sum("batch") + sum("short"));
	const gaps = win
		.slice(1)
		.map((x, i) => x.at - win[i].at)
		.sort((a, b) => a - b);
	const outside = gaps.filter(
		(x) => x < 500 / hz - 1 || x > 1500 / hz + 1,
	).length;
	return {
		accepted: win.length,
		acceptedHz: (win.length * 1000) / windowMs,
		skipped: sum("skipped"),
		batchedExtra: sum("batch"),
		closeTogether: sum("short"),
		outside,
		gapP95: gaps[Math.ceil(gaps.length * 0.95) - 1],
		gapMax: gaps.at(-1),
	};
}
const trials = [];
for (let i = 0; i < 4; i++) trials.push(await capture());
console.log(JSON.stringify({ warmupMs, windowMs, rate: hz, trials }, null, 2));
