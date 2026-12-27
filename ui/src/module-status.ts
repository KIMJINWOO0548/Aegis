import {
	type Device,
	fresh,
	isCurrent,
	type Snapshot,
	signalLabels,
} from "./data";

export type ModuleLevel = "danger" | "caution" | "unknown" | "normal";

type ModuleStatus = { level: ModuleLevel; reason: string };

const priority = { danger: 0, caution: 1, unknown: 2, normal: 3 };
const names = new Intl.Collator("ko", { numeric: true });

function classify(
	snapshot: Snapshot,
	device: Device,
	now: number,
	available: boolean,
	paused: boolean,
): ModuleStatus {
	const { diagnostics, observations, warnings } = device;
	const collection = device.ingestion?.collectionStatus;
	if (paused) return { level: "unknown", reason: "일시 정지" };
	if (
		snapshot.sourceMode === "FIXTURES" ||
		collection?.collectorMode === "FIXTURE"
	)
		return { level: "unknown", reason: "고정 자료" };
	if (!isCurrent(snapshot, device, now, available))
		return { level: "caution", reason: "실시간 수신 불가" };
	if (snapshot.sourceMode === "UNKNOWN")
		return { level: "unknown", reason: "출처 미확인" };
	if (
		collection?.workerStatus === "FAILED" ||
		collection?.workerStatus === "RESTARTING"
	)
		return { level: "caution", reason: "수집기 확인 필요" };
	if (!observations.length) return { level: "caution", reason: "신호 미수신" };

	// A reissued snapshot can contain only historical readings and old alerts.
	const received = device.connection?.lastReceivedAtUtc;
	if (
		(received && !fresh(received, now)) ||
		!observations.some(
			(o) => o.quality !== "STALE" && fresh(o.observedAtUtc, now),
		)
	)
		return { level: "caution", reason: "수신 지연" };

	if (
		warnings.some(
			(w) =>
				w.state === "OPEN" ||
				w.state === "ACKNOWLEDGED" ||
				w.state === "MANUAL_REVIEW",
		)
	)
		return { level: "danger", reason: "미종결 경보" };
	if (diagnostics?.enabled && diagnostics.evaluation === "ANOMALOUS")
		return { level: "danger", reason: "이상 감지" };

	for (const {
		signalKey,
		quality,
		value,
		observedAtUtc,
		thresholds,
	} of observations) {
		const label = signalLabels[signalKey] ?? signalKey;
		if (!fresh(observedAtUtc, now) || quality === "STALE")
			return { level: "caution", reason: `${label} 지연` };
		if (quality !== "GOOD" || value === null)
			return { level: "caution", reason: `${label} 품질 확인` };
		if (thresholds && (value < thresholds[0] || value > thresholds[1]))
			return { level: "caution", reason: `${label} 범위 이탈` };
	}
	if (diagnostics?.issues.length)
		return { level: "caution", reason: "진단 입력 확인" };
	if (!diagnostics?.enabled)
		return {
			level: "unknown",
			reason: diagnostics ? "진단 꺼짐" : "진단 미수신",
		};
	if (diagnostics.evaluation !== "NORMAL")
		return { level: "unknown", reason: "진단 대기" };
	return { level: "normal", reason: "정상 판정" };
}

export function rankedModules(
	snapshot: Snapshot | null,
	now: number,
	available: boolean,
	paused: boolean,
) {
	if (!snapshot) return [];
	return snapshot.devices
		.map((device) => ({
			device,
			...classify(snapshot, device, now, available, paused),
		}))
		.sort(
			(a, b) =>
				priority[a.level] - priority[b.level] ||
				names.compare(
					a.device.moduleId ?? a.device.deviceId,
					b.device.moduleId ?? b.device.deviceId,
				) ||
				a.device.deviceId.localeCompare(b.device.deviceId),
		);
}
