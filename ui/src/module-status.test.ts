import { describe, expect, it } from "vitest";
import type { Device, Observation, Snapshot } from "./data";
import { rankedModules } from "./module-status";

const stamp = "2026-10-22T00:00:00Z";
const now = Date.parse(stamp);
const past = new Date(now - 3000).toISOString();
const reading: Observation = {
	observationId: "o1",
	signalKey: "actualFlowLpm",
	unit: "L/min",
	value: 10,
	quality: "GOOD",
	observedAtUtc: stamp,
};
const normal = { enabled: true, evaluation: "NORMAL", issues: [] };
const open = { id: "w1", state: "OPEN", createdAtUtc: past };
const device: Device = {
	deviceId: "d1",
	equipmentId: "rig",
	moduleId: "m1",
	connection: { state: "CONNECTED" },
	ingestion: null,
	observations: [reading],
	diagnostics: normal,
	warnings: [],
	review: null,
	engineState: "ARCHIVE_NOT_CONFIGURED",
	nativeSequence: null,
};
const snapshot: Snapshot = {
	schemaVersion: "dashboard-1",
	generatedAtUtc: stamp,
	upstreamState: "CONNECTED",
	sourceMode: "EMULATORS",
	message: null,
	devices: [device],
	inference: { state: "NOT_REGISTERED", message: "" },
};

function status(changes: Partial<Device>) {
	return rankedModules(
		{ ...snapshot, devices: [{ ...device, ...changes }] },
		now,
		true,
		false,
	)[0];
}

describe("module status", () => {
	it.each(["OPEN", "ACKNOWLEDGED", "MANUAL_REVIEW"])(
		"keeps live %s warnings ahead of threshold excursions",
		(state) => {
			expect(
				status({
					warnings: [{ ...open, state }],
					observations: [{ ...reading, thresholds: [1, 5] }],
				}).level,
			).toBe("danger");
		},
	);

	it("requires enabled evaluation and never promotes a SHADOW score", () => {
		const abnormal = { ...normal, evaluation: "ANOMALOUS" };
		expect(status({ diagnostics: abnormal }).level).toBe("danger");
		expect(status({ diagnostics: { ...abnormal, enabled: false } }).level).toBe(
			"unknown",
		);
		expect(status({ diagnostics: null }).level).toBe("unknown");
		expect(
			status({ diagnostics: { ...normal, evaluation: "INSUFFICIENT_DATA" } })
				.level,
		).toBe("unknown");
		expect(
			status({
				warnings: [{ ...open, state: "RESOLVED" }],
				diagnostics: {
					...normal,
					flowForecast: {
						schemaVersion: "flow-forecast-1",
						modelVersion: "flow-risk-logistic-v1",
						mode: "SHADOW",
						state: "READY",
						observedAtUtc: stamp,
						riskScore: 0.99,
						threshold: 0.32,
						reason: null,
						evidence: [],
					},
				},
			}).level,
		).toBe("normal");
	});

	it("never turns cached alerts into live danger", () => {
		const alarm = { ...device, warnings: [open] };
		const live = { ...snapshot, devices: [alarm] };
		expect(rankedModules(live, now, true, true)[0].level).toBe("unknown");
		expect(
			rankedModules({ ...live, sourceMode: "FIXTURES" }, now, true, false)[0]
				.level,
		).toBe("unknown");
		expect(rankedModules(live, now, false, false)[0].level).toBe("caution");
		expect(rankedModules(live, now + 3000, true, false)[0].level).toBe(
			"caution",
		);
		expect(
			status({ ...alarm, connection: { state: "DISCONNECTED" } }).level,
		).toBe("caution");
		expect(
			status({ ...alarm, observations: [{ ...reading, observedAtUtc: past }] })
				.level,
		).toBe("caution");
		expect(status({ ...alarm, observations: [] }).level).toBe("caution");
	});

	it("honors collector expiry even with a recent sample and an open warning", () => {
		const result = status({
			warnings: [open],
			ingestion: {
				archiveEnabled: true,
				lastCommittedSequence: 1,
				lastObservedAtUtc: stamp,
				pendingBatches: null,
				observedLagMs: 5,
				collectionStatus: {
					collectorMode: "ISOLATED",
					declaredOrigin: "SYNTHETIC",
					receiptProvenance: "ACCEPTED",
					lastReceivedAtUtc: new Date(now - 500).toISOString(),
					receivedAgeMs: 500,
					freshness: "CURRENT",
					validUntilUtc: stamp,
					lastCommittedAtUtc: stamp,
					pendingBatches: null,
					workerStatus: "RUNNING",
					workerReason: null,
				},
			},
		});
		expect(result.level).toBe("caution");
	});

	it("checks other signals and diagnostic issues before reporting normal", () => {
		const delayed = {
			...reading,
			observationId: "o2",
			signalKey: "setpointFlowLpm",
			observedAtUtc: past,
		};
		expect(status({ observations: [reading, delayed] }).level).toBe("caution");
		const issues = [
			{ signalKey: reading.signalKey, reasonCode: "GAP", message: "지연" },
		];
		expect(status({ diagnostics: { ...normal, issues } }).level).toBe(
			"caution",
		);
	});

	it.each(["BAD", "STALE", "MISSING"])(
		"does not show %s as normal",
		(quality) => {
			expect(status({ observations: [{ ...reading, quality }] }).level).toBe(
				"caution",
			);
		},
	);

	it("uses only supplied thresholds with inclusive endpoints", () => {
		const check = (value: number) =>
			status({ observations: [{ ...reading, thresholds: [8, 12], value }] });
		expect(check(8).level).toBe("normal");
		expect(check(12).level).toBe("normal");
		expect(check(7.99).level).toBe("caution");
		expect(check(12.01).reason).toContain("실측 유량");
	});

	it("sorts by severity, module name and unique ID without mutating input", () => {
		expect(rankedModules(null, now, false, false)).toEqual([]);
		const devices = [
			device,
			{ ...device, deviceId: "d2", diagnostics: null },
			{ ...device, deviceId: "d3", observations: [] },
			{ ...device, deviceId: "d4", moduleId: "m2", warnings: [open] },
			{ ...device, deviceId: "d6", warnings: [open] },
			{ ...device, deviceId: "d5", warnings: [open] },
		];
		const previous = [...devices];
		const rows = rankedModules({ ...snapshot, devices }, now, true, false);
		expect(rows.map((row) => row.device.deviceId)).toEqual([
			"d5",
			"d6",
			"d4",
			"d3",
			"d2",
			"d1",
		]);
		expect(rows.every((row) => /[가-힣]/.test(row.reason))).toBe(true);
		expect(devices).toEqual(previous);
	});
});
