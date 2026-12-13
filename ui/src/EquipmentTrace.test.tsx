import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { currentEquipmentDiagnosis, parseSnapshot } from "./data";
import EquipmentTrace, { TraceRecords } from "./EquipmentTrace";

const observedAtUtc = "2026-12-13T01:02:03.123456Z";
const now = Date.parse(observedAtUtc) + 100;
const runId = "b8e088cc-712a-4b43-ae5a-9fc49b98ab6b";
const sequence = "9007199254740993";

function sample() {
	const frameRef = {
		deviceId: "loop-1",
		runId,
		sequence,
		observedAtUtc,
		modeId: "PRODUCTION",
		deviceStateVersion: 17,
	};
	const receivedAtUtc = "2026-12-13T01:02:03.150Z";
	const observations = [
		["actualFlowLpm", 9.876543, "L/min"],
		["setpointFlowLpm", 10, "L/min"],
		["supplyPressureKpa", 250.34, "kPa"],
		["valveCommandPct", 54, "%"],
		["valveFeedbackPct", 51, "%"],
	].map(([signalKey, value, unit]) => ({
		...frameRef,
		signalKey,
		value,
		unit,
		quality: "GOOD",
		receivedAtUtc,
		observationId: `${runId}:${sequence}:${signalKey}`,
	}));
	const snapshot = parseSnapshot({
		schemaVersion: "dashboard-1",
		generatedAtUtc: receivedAtUtc,
		sourceMode: "EMULATORS",
		upstreamState: "CONNECTED",
		message: null,
		inference: { state: "NOT_REGISTERED", message: "" },
		devices: [
			{
				deviceId: frameRef.deviceId,
				equipmentId: null,
				moduleId: null,
				connection: { state: "CONNECTED", lastReceivedAtUtc: receivedAtUtc },
				ingestion: null,
				observations,
				warnings: [],
				review: null,
				nativeSequence: null,
				engineState: "RUNNING",
				diagnostics: {
					enabled: true,
					evaluation: "NORMAL",
					issues: [],
					equipmentDiagnosis: {
						schemaVersion: "equipment-diagnosis-1",
						modelVersion: "equipment-rca-rules-v1",
						diagnosisId: "trace-1",
						featureSchemaVersion: "equipment-rca-features-1",
						state: "READY",
						frameRef,
						faultClass: "VALVE_TRACKING_FAULT",
						faultConfidence: null,
						reason: null,
						validUntilUtc: new Date(now + 1000).toISOString(),
						evidence: [
							{ featureId: "flowErrorLpm", value: -0.123457, unit: "L/min" },
							{ featureId: "valveTrackingErrorPct", value: 3, unit: "%" },
							{ featureId: "pressureDeltaKpa", value: -2, unit: "kPa" },
						],
					},
				},
			},
		],
	});
	const device = snapshot.devices[0];
	const diagnosis = currentEquipmentDiagnosis(
		snapshot,
		device,
		now,
		true,
		false,
	);
	if (diagnosis?.state !== "READY") throw Error("Missing test diagnosis");
	return { device, diagnosis, selected: device.observations[0], snapshot, now };
}

describe("SHADOW observation trace", () => {
	it("follows the current frame only without a pinned or filtered observation", () => {
		const props = sample();
		const view = (selected?: typeof props.selected) =>
			renderToStaticMarkup(
				<TraceRecords {...props} selected={selected} followCurrent />,
			);
		expect(view()).toContain("9.876543");
		expect(view({ ...props.selected, observationId: "earlier" })).not.toContain(
			"data-raw-signal",
		);
		props.device.observations[2].observedAtUtc = "2026-12-13T01:02:03.123455Z";
		expect(view()).not.toContain("data-raw-signal");
		props.device.observations.length = 0;
		expect(view()).not.toContain("data-raw-signal");
	});

	it("defers records until opened and displays original precision, identity and limits", () => {
		const props = sample();
		const closed = renderToStaticMarkup(<EquipmentTrace {...props} />);
		expect(closed).toContain("원본 관측값");
		expect(closed).not.toContain("9.876543");
		const open = renderToStaticMarkup(<TraceRecords {...props} />);
		for (const text of [
			runId,
			sequence,
			observedAtUtc,
			"9.876543",
			"250.34",
			"기준 유량",
			"하류 압력",
			"이전",
		]) {
			expect(open).toContain(text);
		}
		expect(open.match(/data-raw-signal=/g)).toHaveLength(5);
	});

	it("hides the disclosure for paused, expired and disconnected sessions", () => {
		const props = sample();
		for (const [transport, paused, elapsed] of [
			[true, true, 0],
			[false, false, 0],
			[true, false, 1000],
		] as const) {
			const diagnosis = currentEquipmentDiagnosis(
				props.snapshot,
				props.device,
				now + elapsed,
				transport,
				paused,
			);
			expect(
				renderToStaticMarkup(
					<EquipmentTrace {...props} diagnosis={diagnosis} />,
				),
			).toBe("");
		}
	});

	it.each([
		{ deviceId: "other" },
		{ modeId: "SETUP" },
		{ deviceStateVersion: 18 },
		{ observedAtUtc: "2026-12-13T01:02:03.123455Z" },
		{ receivedAtUtc: "2026-12-13T01:02:03.151Z" },
		{ observationId: `${runId}:9007199254740992:actualFlowLpm` },
		{ observationId: `old:${sequence}:actualFlowLpm` },
		{ value: 12 },
		{ quality: "BAD" },
		{ unit: "kg" },
	])(
		"does not join an older or inconsistent packet to the current frame %j",
		(patch) => {
			const props = sample();
			const selected = { ...props.selected, ...patch };
			const html = renderToStaticMarkup(
				<TraceRecords {...props} selected={selected} />,
			);
			expect(html).toContain("wb-trace-status");
			expect(html).not.toContain("data-raw-signal");
		},
	);

	it("rejects a new run, expired disclosure or missing selection", () => {
		const props = sample();
		const later = sample();
		later.diagnosis.frameRef.runId = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa";
		for (const patch of [
			{ device: later.device },
			{ now: now + 1000 },
			{ selected: undefined },
		]) {
			expect(
				renderToStaticMarkup(<TraceRecords {...props} {...patch} />),
			).not.toContain("data-raw-signal");
		}
	});

	it("withholds bad readings, nonfinite numbers and missing channels without inventing values", () => {
		const props = sample();
		props.device.observations[2].quality = "BAD";
		props.device.observations[3].value = Number.NaN;
		props.device.observations.pop();
		const html = renderToStaticMarkup(<TraceRecords {...props} />);
		expect(html).not.toMatch(/250\.34|NaN|51 %/);
		expect(html).toContain("BAD");
		expect(html).toContain("미수신");
	});
});
