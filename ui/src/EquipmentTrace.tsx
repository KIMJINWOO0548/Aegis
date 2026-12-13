import { ChevronRight } from "lucide-react";
import { memo, useState } from "react";
import {
	type Device,
	type EquipmentDiagnosis,
	fresh,
	type Observation,
	signalLabels,
} from "./data";
import "./equipment-trace.css";

type Props = {
	/** Only the value returned by currentEquipmentDiagnosis, never the cached DTO. */
	diagnosis?: EquipmentDiagnosis;
	device?: Device;
	selected?: Observation;
	/** The unfiltered packet window may be full and no longer track the live frame. */
	followCurrent?: boolean;
};

type Ready = Extract<EquipmentDiagnosis, { state: "READY" }>;
type RecordsProps = Props & { diagnosis: Ready; device: Device; now?: number };

const inputs = {
	actualFlowLpm: "L/min",
	setpointFlowLpm: "L/min",
	supplyPressureKpa: "kPa",
	valveCommandPct: "%",
	valveFeedbackPct: "%",
} as const;

// The frame can be sampled faster than Date.parse's millisecond precision.
function utcStamp(value?: string) {
	return value
		?.replace(/(?:Z|[+-]00:00)$/, "")
		.replace(/(\.\d*?)0+$/, "$1")
		.replace(/\.$/, "");
}

function matchesFrame(
	row: Observation,
	frame: Ready["frameRef"],
	receipt: string,
) {
	// parseSnapshot retains these wire fields on equipment observations.
	const source = row as Observation &
		Partial<
			Pick<Ready["frameRef"], "deviceId" | "deviceStateVersion" | "modeId">
		>;
	return (
		source.deviceId === frame.deviceId &&
		source.deviceStateVersion === frame.deviceStateVersion &&
		source.modeId === frame.modeId &&
		source.observationId ===
			`${frame.runId}:${frame.sequence}:${source.signalKey}` &&
		utcStamp(source.observedAtUtc) === utcStamp(frame.observedAtUtc) &&
		utcStamp(source.receivedAtUtc) === utcStamp(receipt)
	);
}

function frameRows({
	diagnosis,
	device,
	selected,
	followCurrent,
	now = Date.now(),
}: RecordsProps) {
	const frame = diagnosis.frameRef;
	const receipt = device.connection?.lastReceivedAtUtc;
	if (
		(!selected && !followCurrent) ||
		!device.observations.length ||
		!receipt ||
		device.connection?.state !== "CONNECTED" ||
		device.diagnostics?.equipmentDiagnosis !== diagnosis ||
		frame.deviceId !== device.deviceId ||
		frame.modeId !== "PRODUCTION" ||
		!fresh(frame.observedAtUtc, now) ||
		!(now < Date.parse(diagnosis.validUntilUtc)) ||
		(selected && !matchesFrame(selected, frame, receipt))
	)
		return null;
	const rows = new Map<string, Observation>();
	for (const row of device.observations) {
		if (!matchesFrame(row, frame, receipt) || rows.has(row.signalKey))
			return null;
		rows.set(row.signalKey, row);
	}
	if (!selected) return rows;
	const current = rows.get(selected.signalKey);
	if (
		!current ||
		current.value !== selected.value ||
		current.unit !== selected.unit ||
		current.quality !== selected.quality
	)
		return null;
	return rows;
}

function reading(row: Observation | undefined, unit: string) {
	if (!row) return "미수신";
	if (row.unit !== unit) return "단위 불일치";
	if (row.quality !== "GOOD") return row.quality;
	if (!Number.isFinite(row.value)) return "값 없음";
	return `${row.value} ${unit}`;
}

export function TraceRecords(props: RecordsProps) {
	const rows = frameRows(props);
	if (!rows)
		return (
			<p className="wb-trace-status">
				{props.followCurrent
					? "현재 진단과 일치하는 원본을 확인할 수 없습니다."
					: "선택한 패킷과 현재 진단이 일치하지 않습니다. 필터를 지우고 센서 채널을 다시 선택하면 현재 진단을 볼 수 있습니다."}
			</p>
		);
	const { frameRef, evidence } = props.diagnosis;
	const needsHistory = evidence.some((item) =>
		item.featureId.includes("Delta"),
	);
	return (
		<div className="wb-trace-records">
			<div className="wb-trace-meta wb-mono">
				<span>
					{frameRef.deviceId} · #{frameRef.sequence}
				</span>
				<time dateTime={frameRef.observedAtUtc}>{frameRef.observedAtUtc}</time>
				<span>Run {frameRef.runId}</span>
			</div>
			<dl>
				{Object.entries(inputs).map(([key, unit]) => (
					<div key={key} data-raw-signal={key}>
						<dt>{signalLabels[key]}</dt>
						<dd className="wb-mono">{reading(rows.get(key), unit)}</dd>
					</div>
				))}
			</dl>
			{needsHistory && <p>변화량을 대조하려면 이전 기준값이 필요합니다.</p>}
			<p>
				독립 기준 유량과 하류 압력은 수집되지 않아 계측 편향과 부하 변화를
				구별할 수 없습니다.
			</p>
		</div>
	);
}

function Disclosure(props: RecordsProps) {
	const [open, setOpen] = useState(false);
	return (
		<details
			className="wb-equipment-trace"
			lang="ko"
			onToggle={(event) => setOpen(event.currentTarget.open)}
		>
			<summary>
				<ChevronRight aria-hidden="true" size={14} />
				{props.followCurrent ? "현재 진단 원본 관측값" : "선택 패킷 원본 관측값"}
			</summary>
			{open && <TraceRecords {...props} />}
		</details>
	);
}

export default memo(function EquipmentTrace({
	diagnosis,
	device,
	selected,
	followCurrent,
}: Props) {
	if (diagnosis?.state !== "READY" || !device) return null;
	return (
		<Disclosure
			key={`${device.deviceId}/${diagnosis.frameRef.runId}`}
			diagnosis={diagnosis}
			device={device}
			selected={selected}
			followCurrent={followCurrent}
		/>
	);
});
