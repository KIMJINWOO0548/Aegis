import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

// Loopback SignalR workload. Browser callbacks and visible revisions are
// different measurements. Neither counts worker samples or physical paints.
const forward = [
	{ hz: 1, open: false },
	{ hz: 1, open: true },
	{ hz: 60, open: true },
	{ hz: 60, open: false },
];
export const conditions = [...forward, ...forward.slice().reverse()];
const limits = {
	warmupMs: 3000,
	durationMs: 15000,
	minFps: 59.9,
	p95Ms: 16.8,
	frameGapMs: 25,
	maxUpdateMs: 2000,
	minSendRatio: 0.99,
	maxSendRatio: 1.01,
};

// Skip any deadline less than half a period after this dispatch. Do not
// recoup time lost to scheduler pauses with a run of immediate callbacks.
export function nextSlot(slot, elapsed, hz) {
	return Math.max(slot + 1, Math.ceil((elapsed * hz) / 1000 + 0.5));
}

const intervals = (values) => values.slice(1).map((t, i) => t - values[i]);
function percentile(values, p) {
	if (!values.length) return null;
	const sorted = [...values].sort((a, b) => a - b);
	return sorted[Math.ceil(values.length * p) - 1];
}

export function assessTrace({ hz, open, sent, capture }) {
	const { begin, frames, shown, warmed, visible, tasks, bad } = capture;
	const failures = [];
	// Remove subtraction noise below 1 ns (e.g. 16.800000000017 ms).
	const gaps = intervals(frames).map((ms) => Math.round(ms * 1e6) / 1e6);
	const duration = frames.at(-1) - frames[0];
	const end = begin + duration;
	const fps = duration > 0 ? (1000 * gaps.length) / duration : null;
	const p95 = percentile(gaps, 0.95);
	const over25 = gaps.filter((ms) => ms > limits.frameGapMs).length;
	if (
		!warmed ||
		!visible ||
		!Number.isSafeInteger(bad) ||
		!Array.isArray(tasks) ||
		!(duration >= limits.durationMs) ||
		!gaps.every((gap) => gap > 0)
	)
		failures.push("INVALID_WINDOW");
	if (!(fps >= limits.minFps)) failures.push("FPS");
	if (p95 === null || p95 > limits.p95Ms) failures.push("FRAME_P95");
	if (over25) failures.push("FRAME_GAP");

	// Exclude setup and warm-up sends even if their observations are still on
	// screen in the first few frames. Attribute each sampled revision by stamp.
	const window = sent.filter((item) => item.at >= begin && item.at < end);
	const sends = intervals(window.map((item) => item.at));
	const delivered = window.filter((item) => item.delivered).length;
	const actualHz = duration > 0 ? (delivered * 1000) / duration : null;
	const spanHz =
		window.length > 1
			? (1000 * (window.length - 1)) / (window.at(-1).at - window[0].at)
			: null;
	const skipped = window.reduce((total, row) => total + row.skipped, 0);
	const byStamp = new Map(sent.map((item) => [item.stamp, item]));
	const period = 1000 / hz;
	if (
		skipped ||
		!window.length ||
		window.length !== delivered ||
		byStamp.size !== sent.length ||
		!(
			spanHz >= hz * limits.minSendRatio && spanHz <= hz * limits.maxSendRatio
		) ||
		delivered < Math.floor((duration * hz) / 1000) ||
		delivered > Math.ceil((duration * hz) / 1000) ||
		sends.some((ms) => ms < period * 0.5 - 1 || ms > period * 1.5 + 1) ||
		window.some(
			(row, i) => i > 0 && row.sequence !== window[i - 1].sequence + 1,
		)
	)
		failures.push("SEND_CADENCE");

	const seen = new Set(),
		delays = [];
	let last = null,
		mismatches = bad;
	for (const item of shown) {
		const source = byStamp.get(item.stamp);
		if (
			!source?.delivered ||
			item.value !== String(source.value) ||
			(open
				? item.sequence !== source.sequence ||
					item.raw !== `${source.value} L/min`
				: item.sequence !== null || item.raw !== null) ||
			(last && item.at < last.at) ||
			(last && source.sequence <= last.sequence)
		) {
			mismatches++;
			continue;
		}
		// A value first displayed before measurement is left-censored.
		if (source.at >= begin && source.at < end) {
			seen.add(source.sequence);
			delays.push(item.at - source.at);
		}
		last = { at: item.at, sequence: source.sequence };
	}
	const updateMax = Math.max(
		...intervals([begin, ...shown.map((s) => s.at), end]),
	);
	const delayP99 = percentile(delays, 0.99);
	if (
		mismatches ||
		seen.size < 2 ||
		updateMax > limits.maxUpdateMs ||
		delayP99 === null ||
		delayP99 > limits.maxUpdateMs ||
		delays.some((d) => d < 0 || d >= 3000)
	)
		failures.push("DISPLAY_INTEGRITY");
	return {
		hz,
		open,
		duration: Number.isFinite(duration) ? duration : null,
		warmed,
		visible,
		failures,
		sent: delivered,
		actualHz,
		spanHz,
		skipped,
		dispatchMin: sends.length ? Math.min(...sends) : null,
		dispatchP95: percentile(sends, 0.95),
		dispatchMax: percentile(sends, 1),
		frames: gaps.length,
		fps,
		p95,
		p99: percentile(gaps, 0.99),
		max: percentile(gaps, 1),
		over25,
		taskCount: tasks?.length ?? null,
		taskMax: tasks ? Math.max(0, ...tasks.map((task) => task.duration)) : null,
		bad: mismatches,
		distinctShown: seen.size,
		updateMax,
		delayP99,
		displayHz: duration > 0 ? (seen.size * 1000) / duration : null,
	};
}

// Executed in the page. Never poll layout, take screenshots or call back to
// the driver inside the measured window. The UI publishes at most every 125ms.
async function captureFrames(open, limits) {
	const shown = [],
		frames = [],
		tasks = [];
	let visible =
		document.visibilityState === "visible" && !document.wasDiscarded;
	const interrupted = () => {
		visible = false;
	};
	document.addEventListener("visibilitychange", interrupted);
	document.addEventListener("freeze", interrupted);
	const record = (entries) => {
		for (const entry of entries)
			tasks.push({
				at: performance.timeOrigin + entry.startTime,
				duration: entry.duration,
			});
	};
	const supported =
		globalThis.PerformanceObserver?.supportedEntryTypes?.includes("longtask");
	const observer = supported
		? new PerformanceObserver((list) => record(list.getEntries()))
		: null;
	let bad = 0,
		begin,
		start,
		previous,
		warmed = false;
	try {
		await document.fonts.ready;
		const diagnosis = ".wb-equipment-diagnosis[data-state=READY] time";
		const before = document.querySelector(diagnosis)?.dateTime;
		await new Promise((resolve) => setTimeout(resolve, limits.warmupMs));
		observer?.observe({ type: "longtask" });
		await new Promise((resolve) => {
			function sample(t) {
				const at = Date.now();
				const stamp = document.querySelector(diagnosis)?.dateTime;
				if (start === undefined) {
					start = t;
					begin = at;
					warmed = Boolean(before && stamp && before !== stamp);
				}
				frames.push(t - start);
				const panel = document.querySelector(".wb-equipment-trace");
				const value = document.querySelector(
					".wb-signal-value strong",
				)?.textContent;
				const raw =
					panel?.querySelector('[data-raw-signal="actualFlowLpm"] dd')
						?.textContent ?? null;
				const meta = panel?.querySelector(".wb-trace-meta span")?.textContent;
				const sequence = meta ? Number(meta.match(/#(\d+)$/)?.[1]) : null;
				if (
					!stamp ||
					!value ||
					panel?.open !== open ||
					at - Date.parse(stamp) >= 3000 ||
					panel?.querySelectorAll("[data-raw-signal]").length !==
						(open ? 5 : 0) ||
					(open &&
						panel?.querySelector(".wb-trace-meta time")?.dateTime !== stamp)
				)
					bad++;
				if (
					!previous ||
					stamp !== previous.stamp ||
					value !== previous.value ||
					raw !== previous.raw ||
					sequence !== previous.sequence
				) {
					previous = { at, stamp, value, raw, sequence };
					shown.push(previous);
				}
				if (t - start >= limits.durationMs) resolve();
				else requestAnimationFrame(sample);
			}
			requestAnimationFrame(sample);
		});
		await new Promise((resolve) => requestAnimationFrame(resolve));
		if (observer) record(observer.takeRecords());
		return {
			begin,
			frames,
			shown,
			visible,
			warmed,
			bad,
			tasks: supported
				? tasks.filter(
						(task) =>
							task.at + task.duration >= begin &&
							task.at < begin + frames.at(-1),
					)
				: null,
		};
	} finally {
		observer?.disconnect();
		document.removeEventListener("visibilitychange", interrupted);
		document.removeEventListener("freeze", interrupted);
	}
}

export function pulseReceiver(hz, send) {
	let last = -Infinity;
	let pending = 0;
	return (count, at) => {
		pending += count;
		if (at - last < 500 / hz) return;
		last = at;
		send(pending - 1);
		pending = 0;
	};
}

function startFeed(ws, hz, first, traceSnapshot, python, errors) {
	const sent = [];
	function send(skipped) {
		const sequence = first + sent.length;
		const update = traceSnapshot(sequence);
		const value = (9000 + sequence) / 1000;
		update.devices[0].observations[0].value = value;
		const data =
			JSON.stringify({ type: 1, target: "snapshot", arguments: [update] }) +
			"\x1e";
		const row = {
			sequence,
			value,
			stamp: update.generatedAtUtc,
			at: Date.now(),
			skipped,
			delivered: false,
		};
		sent.push(row);
		if (ws.readyState === 1 && ws.bufferedAmount < 65536) {
			ws.send(data, (error) => {
				row.delivered = !error;
			});
		}
	}
	if (hz === 60 && python) {
		const script = fileURLToPath(new URL("./trace_clock.py", import.meta.url));
		const clock = spawn(python, ["-I", "-S", script], {
			windowsHide: true,
			stdio: ["ignore", "pipe", "ignore"],
		});
		let stopped = false;
		const pulse = pulseReceiver(hz, send);
		clock.stdout.on("data", (buf) => {
			if (!stopped) pulse(buf.length, performance.now());
		});
		clock.on("error", () => errors.push("CLOCK_ERROR"));
		clock.on("exit", () => {
			if (!stopped) errors.push("CLOCK_STOPPED");
		});
		return {
			sent,
			stop() {
				stopped = true;
				clock.kill();
			},
		};
	}
	const start = performance.now();
	let timer,
		slot = 0,
		skipped = 0;
	function tick() {
		const elapsed = performance.now() - start;
		const due = (slot * 1000) / hz;
		if (elapsed < due) {
			timer = setTimeout(tick, Math.ceil(due - elapsed));
			return;
		}
		send(skipped);
		const next = nextSlot(slot, performance.now() - start, hz);
		skipped = next - slot - 1;
		slot = next;
		timer = setTimeout(
			tick,
			Math.max(1, Math.ceil(start + (slot * 1000) / hz - performance.now())),
		);
	}
	tick();
	return { sent, stop: () => clearTimeout(timer) };
}

async function bounded(job) {
	let timer;
	try {
		return await Promise.race([
			job,
			new Promise((_, reject) => {
				timer = setTimeout(
					() => reject(Error("Trace measurement timed out or tab suspended")),
					limits.warmupMs + limits.durationMs + 10000,
				);
			}),
		]);
	} finally {
		clearTimeout(timer);
	}
}

async function checkPause(page, click, sent) {
	await click(page, "Pause live stream");
	await page.waitForSelector(".wb-equipment-trace", { hidden: true });
	const first = sent.length;
	await new Promise((resolve) => setTimeout(resolve, 1250));
	const pause = sent.slice(first).filter((row) => row.delivered);
	if (!pause.length || (await page.$(".wb-equipment-trace, [data-raw-signal]")))
		throw Error("Trace visible or no data sent while paused");
	await click(page, "Resume live stream");
	await page.waitForFunction(
		(stamp) => {
			const current = document.querySelector(
				".wb-equipment-diagnosis time",
			)?.dateTime;
			return current && current >= stamp;
		},
		{},
		pause[0].stamp,
	);
	return { sentWhilePaused: pause.length, hidden: true, resumed: true };
}

export async function runTraceFrames({
	browser,
	origin,
	wss,
	traceSnapshot,
	click,
	errors,
	python,
}) {
	const page = await browser.newPage();
	page.setDefaultTimeout(15000);
	page.on("pageerror", () => errors.push("PAGE_ERROR"));
	page.on("console", (message) => {
		if (message.type() === "error") errors.push("CONSOLE_ERROR");
	});
	const runs = [];
	const report = {
		limits,
		clock60Hz: python ? "python-perf-counter" : "node-timeout",
		runs,
		conditions,
		pause: null,
		scope:
			"Headless Chrome rAF, loopback synthetic SignalR, one five-channel trace. Not a worker, archive, physical refresh or release test.",
	};
	try {
		await page.setViewport({ width: 1440, height: 900, deviceScaleFactor: 1 });
		await page.goto(`${origin}/`, { waitUntil: "networkidle2" });
		await page.waitForSelector(".wb-row-button");
		const [ws] = wss.clients;
		if (!ws || wss.clients.size !== 1)
			throw Error("Expected one loopback client");
		let next = 1000;
		for (const { hz, open } of conditions) {
			const feed = startFeed(ws, hz, next, traceSnapshot, python, errors);
			try {
				const panel = ".wb-equipment-trace";
				await page.waitForSelector(`${panel} > summary`, { visible: true });
				if ((await page.$eval(panel, (el) => el.open)) !== open)
					await page.click(`${panel} > summary`);
				await page.waitForSelector("[data-raw-signal]", {
					hidden: !open,
					visible: open,
				});
				const capture = await bounded(
					page.evaluate(captureFrames, open, limits),
				);
				const row = assessTrace({ hz, open, sent: feed.sent, capture });
				runs.push(row);
				console.log(JSON.stringify(row));
				if (row.failures.length)
					errors.push(`Trace run ${runs.length}: ${row.failures.join(", ")}`);
				if (runs.length === conditions.length)
					report.pause = await checkPause(page, click, feed.sent);
			} finally {
				feed.stop();
				next += feed.sent.length;
			}
		}
	} catch (error) {
		errors.push(
			error.name === "TimeoutError" || error.message?.includes("timed out")
				? "TRACE_TIMEOUT"
				: "TRACE_INTERRUPTED",
		);
	} finally {
		await page.close();
	}
	return report;
}
