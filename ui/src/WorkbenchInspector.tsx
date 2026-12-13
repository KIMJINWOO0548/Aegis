import {memo, useState, type KeyboardEvent} from 'react';
import {Activity, ChevronLeft, ChevronRight, Fingerprint} from 'lucide-react';
import {Tabs} from 'radix-ui';
import {equipmentFeatures, flowForecastFeatures, formatValue, signalLabels, type ControlAdvisory, type Device, type EquipmentDiagnosis, type FlowEarlyWarning, type FlowEarlyWarningReason, type FlowForecast, type FlowForecastReason, type InferenceStatus, type Observation} from './data';
import './workbench-inspector.css';
import EquipmentTrace from './EquipmentTrace';

type Evidence = {
  bytes: Uint8Array;
  source: string;
  currentHash?: string;
  previousHash?: string;
  precedingHash?: string;
};

type InspectorProps = {
  device?: Device;
  observation?: Observation;
  followCurrent?: boolean;
  inference?: InferenceStatus;
  evidence?: Evidence;
  flowAvailable?: boolean;
  forecastAvailable?: boolean;
  flowPaused?: boolean;
  equipmentDiagnosis?: EquipmentDiagnosis;
};

const hexColumns = 8;
const pageSize = 128;
const hex = (value: number, width = 2) => value.toString(16).toUpperCase().padStart(width, '0');
const ascii = (byte: number) => byte >= 32 && byte <= 126 ? String.fromCharCode(byte) : '.';
const percent = new Intl.NumberFormat('en-US', {style: 'percent', maximumFractionDigits: 0});
const sha256Pattern = /^[a-f\d]{64}$/i;

const flowReasonText: Record<FlowEarlyWarningReason, string> = {
  WARMUP: '유효한 유량 표본을 모으고 있습니다.',
  INVALID_INPUT: '관측 태그의 누락이나 값·품질 오류로 유량 추세를 계산할 수 없습니다.',
  DISCONTINUITY: '수신이 끊겼거나 운전 설정·상태가 바뀌어 유량 추세를 다시 계산합니다.',
  INACTIVE: '현재 유량 추세 분석을 사용할 수 없습니다.',
};

const forecastReasonText: Record<FlowForecastReason, string> = {
  WARMUP: '예측에 필요한 유량 표본을 모으고 있습니다.',
  INVALID_INPUT: '관측 태그의 값과 품질을 확인하세요.',
  INACTIVE: '현재 관측에서는 위험을 판단할 수 없습니다.',
  CONFIGURATION_INVALID: '승인된 모델의 설정을 확인하세요.',
  MODEL_UNAVAILABLE: '승인된 모델 파일을 읽을 수 없습니다.',
  MODEL_HASH_MISMATCH: '승인된 모델 체크섬 검증에 실패했습니다.',
  MODEL_INVALID: '승인된 모델의 파일 형식과 입력 범위를 확인하세요.',
  SCORING_FAILED: '위험 점수 계산에 실패했습니다.',
};

function FlowForecastPanel({forecast, moduleName, available, paused}: {
  forecast: FlowForecast;
  moduleName: string;
  available: boolean;
  paused: boolean;
}) {
  const ready = available && forecast.state === 'READY' ? forecast : undefined;
  const reason = available && forecast.reason ? forecastReasonText[forecast.reason]
    : '현재 유량 관측에서 예측 점수를 기다리고 있습니다.';
  return <section className="wb-flow-advisory wb-flow-forecast" aria-labelledby="wb-flow-forecast-heading"
    lang="ko" data-state={available ? forecast.state : 'UNAVAILABLE'}>
    <header className="wb-flow-heading">
      <h3 id="wb-flow-forecast-heading">유량 위험 예측</h3>
      <span className="wb-flow-calculation">SHADOW · 검증 중</span>
    </header>
    <p className="wb-flow-context">
      <span title={moduleName}>모듈 {moduleName}</span>
      {ready && <time dateTime={ready.observedAtUtc} title={ready.observedAtUtc}>
        {new Date(ready.observedAtUtc).toISOString().slice(11, 19)} UTC
      </time>}
    </p>
    <p className="wb-flow-context">
      <span className="wb-mono">{forecast.modelVersion}</span>
      {paused && <span className="wb-flow-paused">일시 정지</span>}
    </p>
    <dl className="wb-flow-score">
      <div><dt><span className="wb-mono">5</span>초 위험 점수</dt><dd><strong>{ready?.riskScore.toFixed(2) ?? '—'}</strong>
        {ready && <small> / 1</small>}</dd></div>
      {ready && <div className="wb-flow-threshold"><dt>검증 기준</dt><dd className="wb-mono">{ready.threshold.toFixed(2)}</dd></div>}
    </dl>
    {ready ? <>
      <h4 className="wb-inspector-subheading">관측 근거 · 로그 오즈 기여도</h4>
      <dl className="wb-flow-evidence wb-flow-forecast-evidence">
        {ready.evidence.map(item=><div key={item.featureId}>
          <dt>{flowForecastFeatures[item.featureId].label}</dt>
          <dd>{formatValue(item.value)} {item.unit}<small>{item.contribution>0 ? '+' : ''}{formatValue(item.contribution)}</small></dd>
        </div>)}
      </dl>
    </> : <p className="wb-inspector-muted">{reason}</p>}
  </section>;
}

function FlowWarning({advisory, moduleName, available, paused}: {
  advisory: FlowEarlyWarning;
  moduleName: string;
  available: boolean;
  paused: boolean;
}) {
  const ready = available && advisory.state === 'READY' ? advisory : undefined;
  const reason = available && advisory.reason
    ? flowReasonText[advisory.reason]
    : '점수를 표시할 수 있는 유량 관측을 기다리고 있습니다.';
  const observedAtUtc = available ? advisory.observedAtUtc : null;
  const evidence = ready?.evidence;

  return <section className="wb-flow-advisory" aria-labelledby="wb-flow-warning-heading" lang="ko">
    <header className="wb-flow-heading">
      <h3 id="wb-flow-warning-heading">유량 조기 경보</h3>
      {paused && <span className="wb-flow-paused">일시 정지</span>}
    </header>
    <p className="wb-flow-context">
      <span title={moduleName}>모듈 {moduleName}</span>
      {observedAtUtc && <time dateTime={observedAtUtc} title={observedAtUtc}>
        {new Date(observedAtUtc).toISOString().slice(11, 19)} UTC
      </time>}
    </p>
    <dl className="wb-flow-score">
      <div><dt>이상 점수</dt><dd><strong>{ready?.score.toFixed(2) ?? '—'}</strong>
        {ready && <small> / 1</small>}</dd></div>
      {ready?.warning && <div className="wb-flow-alarm"><dt>상태</dt><dd>조기 경보</dd></div>}
    </dl>
    {ready && <p className="wb-flow-calculation">예상 절대 편차 ÷ 기준, 최대 <span className="wb-mono">1</span></p>}
    <h4 className="wb-inspector-subheading">관측 근거</h4>
    {evidence ? <dl className="wb-flow-evidence">
      <div><dt>현재 유량 편차</dt><dd>{formatValue(evidence.currentErrorLpm)} L/min</dd></div>
      <div><dt><span className="wb-mono">{formatValue(evidence.horizonSeconds)}</span>초 후 예상 편차</dt><dd>{formatValue(evidence.projectedErrorLpm)} L/min</dd></div>
      <div><dt>편차 변화율</dt><dd>{formatValue(evidence.slopeLpmPerSecond)} L/min/s</dd></div>
      <div><dt>편차 기준</dt><dd>{formatValue(evidence.limitLpm)} L/min</dd></div>
    </dl> : <p className="wb-inspector-muted">{reason}</p>}
  </section>;
}

const faultLabels: Record<Extract<EquipmentDiagnosis, {state:'READY'}>['faultClass'], string> = {
  VALVE_TRACKING_FAULT: '밸브 추종 이상 가설',
  SUPPLY_PRESSURE_FAULT: '공급 압력 저하 가설',
  SENSOR_FAULT: '센서 품질 이상 가설',
  DOWNSTREAM_LOAD_CHANGE: '하류 부하 변화 가설',
  NORMAL_SETPOINT_TRANSIENT: '정상 설정값 전환',
  NORMAL_STEADY: '정상 운전',
  UNRESOLVED: '원인 판단 보류',
};

const diagnosisReasons: Record<string, string> = {
  WARMUP: '진단에 필요한 관측을 모으고 있습니다.',
  DISCONTINUITY: '관측이 끊겨 진단 근거를 다시 모으고 있습니다.',
  INACTIVE: '현재 운전 모드에서 진단을 제공하지 않습니다.',
  INVALID_FRAME: '한 프레임에 속한 관측을 확인할 수 없습니다.',
  MISSING_INPUT: '진단에 필요한 태그가 없습니다.',
  SIGNAL_QUALITY: '진단에 사용한 센서의 품질 표기를 확인하세요.',
  UNAPPROVED_SETPOINT: '설정값 변경의 승인 근거가 없습니다.',
  INSUFFICIENT_EXCITATION: '밸브 명령 변화가 작아 추종 지연을 가리기 어렵습니다.',
  AMBIGUOUS: '관측만으로 가능한 원인들을 구분하기 어렵습니다.',
};

const inspectionLabels: Record<Extract<ControlAdvisory, {state:'EVALUATION_ONLY'}>['action']['kind'], string> = {
  INSPECT_VALVE: '밸브 위치와 추종 상태 확인',
  INSPECT_SUPPLY: '공급 압력 확인',
  VERIFY_SENSOR: '계측값과 센서 품질 확인',
  CHECK_LOAD: '하류 부하 상태 확인',
};

function EquipmentDiagnosisPanel({diagnosis, advisory}: {diagnosis:EquipmentDiagnosis;advisory?:ControlAdvisory}) {
  const stamp=diagnosis.frameRef.observedAtUtc;
  return <section className="wb-flow-advisory wb-equipment-diagnosis" aria-labelledby="wb-equipment-diagnosis-heading"
    lang="ko" data-state={diagnosis.state}>
    <header className="wb-flow-heading">
      <h3 id="wb-equipment-diagnosis-heading">설비 원인 진단</h3>
      <span className="wb-flow-calculation">SHADOW · 읽기 전용</span>
    </header>
    <p className="wb-flow-context">
      <strong>{diagnosis.state==='READY' ? faultLabels[diagnosis.faultClass] : diagnosis.state==='WARMING' ? '관측 수집 중' : '진단 대기'}</strong>
      <time dateTime={stamp} title={stamp}>{new Date(stamp).toISOString().slice(11,19)} UTC</time>
    </p>
    {diagnosis.reason && <p className="wb-inspector-muted">{diagnosisReasons[diagnosis.reason]}</p>}
    {diagnosis.evidence.length>0 && <dl className="wb-flow-evidence" aria-label="원인 판단 근거">
      {diagnosis.evidence.map(item=><div key={item.featureId}>
        <dt>{equipmentFeatures[item.featureId].label}</dt>
        <dd>{formatValue(item.value)} {item.unit==='count' ? '개' : item.unit}</dd>
      </div>)}
    </dl>}
    {advisory && <p className="wb-flow-context wb-control-advisory" data-state={advisory.state}>
      <strong>점검 권고</strong>
      <span>{advisory.state==='EVALUATION_ONLY' ? inspectionLabels[advisory.action.kind]
        : advisory.state==='NO_ACTION' ? '권고 없음' : '근거 부족으로 보류'}</span>
    </p>}
  </section>;
}

function Diagnosis({device, observation, inference, flowAvailable = false, forecastAvailable = false, flowPaused = false,
  equipmentDiagnosis, followCurrent}: Omit<InspectorProps, 'evidence'>) {
  const diagnosis = inference?.state === 'ACTIVE' ? inference.diagnosis : undefined;
  const attributions = [...(diagnosis?.attribution ?? [])].sort((a, b) => b.importance - a.importance).slice(0, 4);
  const issue = device?.diagnostics?.issues.find(item => item.signalKey === observation?.signalKey);
  const review = device?.review;
  const observed = observation ? Date.parse(observation.observedAtUtc) : NaN;
  const event = observation && review?.events.find(item =>
    item.relatedSignalKeys.includes(observation.signalKey) && observed >= Date.parse(item.startAtUtc) && observed <= Date.parse(item.lastAtUtc));

  return <section className="wb-inspector-section" aria-labelledby="wb-ml-heading">
    <header className="wb-inspector-heading">
      <Activity size={15} aria-hidden="true"/>
      <h2 id="wb-ml-heading">ML Diagnostics</h2>
    </header>
    <div className="wb-inspector-body">
      {equipmentDiagnosis && <EquipmentDiagnosisPanel diagnosis={equipmentDiagnosis}
        advisory={device?.diagnostics?.controlAdvisory}/>}
      {equipmentDiagnosis && <EquipmentTrace diagnosis={equipmentDiagnosis} device={device}
        followCurrent={followCurrent} selected={followCurrent ? undefined : observation}/>}
      {device?.diagnostics?.flowForecast && <FlowForecastPanel forecast={device.diagnostics.flowForecast}
        moduleName={device.moduleId ?? device.deviceId} available={forecastAvailable} paused={flowPaused}/>}
      {device?.diagnostics?.earlyWarning && <FlowWarning advisory={device.diagnostics.earlyWarning}
        moduleName={device.moduleId ?? device.deviceId} available={flowAvailable} paused={flowPaused}/>}
      <h3 className="wb-inspector-subheading">Feature Attribution</h3>
      {attributions.length > 0 ? <ul className="wb-attribution-list">
        {attributions.map((item, position) => {
          const occurrence = attributions.slice(0, position).filter(other => other.feature === item.feature).length;
          return <li key={`${item.feature}:${occurrence}`}>
          <div><span>{item.feature}</span><strong>{percent.format(item.importance)}</strong></div>
          <meter aria-label={item.feature} min={0} max={1} value={item.importance}/>
        </li>;
        })}
      </ul> : <p className="wb-inspector-muted" lang="ko">{inference?.state === 'NOT_REGISTERED' ? '등록된 ML 모델이 없습니다.' : '수신된 특성 기여도가 없습니다.'}</p>}
      {diagnosis?.summary && <p className="wb-inspector-summary">{diagnosis.summary}</p>}
      {diagnosis && diagnosis.tags.length > 0 && <ul className="wb-inspector-tags" aria-label="AI 진단 태그">
        {[...new Set(diagnosis.tags)].map(tag => <li key={tag}>{tag}</li>)}
      </ul>}
      {(issue || event) && <div className="wb-inspector-context" lang="ko">
        <h3 className="wb-inspector-subheading">{issue ? '최근 모듈 진단' : '신호 검토'}</h3>
        {issue ? <p className="wb-inspector-summary">{issue.message}</p> : event && <p className="wb-inspector-summary">
          선택한 관측값이 미해결 편차 구간에 포함됩니다. 구간 최대 편차는 <strong>{formatValue(event.peakDeviationLpm)} L/min</strong>입니다.
        </p>}
        <ul className="wb-inspector-tags" aria-label="검토 태그">
          {issue && <li>{issue.reasonCode}</li>}
          {event && <li>UNRESOLVED</li>}
          {observation && <li>{signalLabels[observation.signalKey] ?? observation.signalKey}</li>}
        </ul>
      </div>}
    </div>
  </section>;
}

function HexDump({evidence, identity}: {evidence?: Evidence;identity?: string}) {
  const [cursor, setCursor] = useState<{identity?: string;page: number;selected?: number}>();
  const page = cursor?.identity === identity ? cursor?.page ?? 0 : 0;
  const selected = cursor?.identity === identity ? cursor?.selected : undefined;
  const {bytes, source} = evidence ?? {};

  if (!bytes?.length) return <p className="wb-inspector-muted" lang="ko">{evidence ? '표시할 바이트가 없습니다.' : '증거를 확인할 패킷을 선택하세요.'}</p>;

  const start = page * pageSize;
  const end = Math.min(start + pageSize, bytes.length);
  const offsets = Array.from({length: Math.ceil((end - start) / hexColumns)}, (_, row) => start + row * hexColumns);
  const focusIndex = selected !== undefined && selected >= start && selected < end ? selected : start;

  function moveByte(event: KeyboardEvent<HTMLFieldSetElement>) {
    const target = event.target as HTMLButtonElement;
    if (target.dataset.byteIndex === undefined) return;

    const index = Number(target.dataset.byteIndex);
    const positions: Record<string, number> = {
      ArrowLeft: index - 1,
      ArrowRight: index + 1,
      ArrowUp: index - hexColumns,
      ArrowDown: index + hexColumns,
      Home: index - index % hexColumns,
      End: index - index % hexColumns + hexColumns - 1,
    };
    if (!Object.hasOwn(positions, event.key)) return;

    const next = Math.min(end - 1, Math.max(start, positions[event.key]));
    event.preventDefault();
    setCursor({identity,page,selected:next});
    event.currentTarget.querySelector<HTMLButtonElement>(`[data-byte-index="${next}"]`)?.focus();
  }

  function movePage(next: number) {
    setCursor({identity,page:next});
  }

  return <>
    <p className="wb-evidence-source"><span>{source}</span><strong>{bytes.length} B</strong></p>
    <fieldset className="wb-hex" aria-label="16진 바이트" onKeyDown={moveByte}>
      <div className="wb-hex-row wb-hex-header" aria-hidden="true">
        <span>OFFSET</span><span>HEX</span><span>ASCII</span>
      </div>
      {offsets.map(offset => {
        const row = Array.from(bytes.subarray(offset, Math.min(offset + hexColumns, end)));
        return <div className="wb-hex-row" key={offset}>
          <span className="wb-hex-offset" aria-hidden="true">{hex(offset, 4)}</span>
          <div className="wb-hex-bytes">
            {row.map((byte, column) => {
              const index = offset + column;
              const printable = byte >= 32 && byte <= 126 ? `, ASCII ${byte === 32 ? 'space' : ascii(byte)}` : '';
              return <button type="button" key={index} tabIndex={focusIndex === index ? 0 : -1}
                aria-label={`Offset ${hex(index, 4)}, byte ${hex(byte)}${printable}`} aria-pressed={selected === index}
                data-byte-index={index} onClick={() => setCursor({identity,page,selected:index})}>{hex(byte)}</button>;
            })}
          </div>
          <div className="wb-hex-ascii" aria-hidden="true">
            {row.map((byte, column) => {
              const address = offset + column;
              return <span key={address} data-highlighted={selected === address}>{ascii(byte)}</span>;
            })}
          </div>
        </div>;
      })}
    </fieldset>
    {bytes.length > pageSize && <div className="wb-hex-pager" lang="ko">
      <span>{start + 1}–{end} / {bytes.length}</span>
      <button type="button" aria-label="이전 바이트 페이지" disabled={!page} onClick={() => movePage(page - 1)}><ChevronLeft size={14} aria-hidden="true"/></button>
      <button type="button" aria-label="다음 바이트 페이지" disabled={end === bytes.length} onClick={() => movePage(page + 1)}><ChevronRight size={14} aria-hidden="true"/></button>
    </div>}
  </>;
}

function HashChain({evidence}: {evidence?: Evidence}) {
  const {currentHash, previousHash, precedingHash, source} = evidence ?? {};
  const previous = previousHash && sha256Pattern.test(previousHash) ? previousHash.toLowerCase() : undefined;
  const preceding = precedingHash && sha256Pattern.test(precedingHash) ? precedingHash.toLowerCase() : undefined;
  const linkStatus = !previous || !preceding ? 'UNAVAILABLE' : previous === preceding ? 'VALID' : 'MISMATCH';

  return <>
    <p className="wb-evidence-source"><span>{source ?? 'SHA-256'}</span><strong className="wb-hash-state" data-state={linkStatus}>{linkStatus}</strong></p>
    <ol className="wb-hash-chain">
      <li><span>Current Hash</span><code>{currentHash ?? '—'}</code></li>
      <li><span>Prev Hash</span><code>{previous ?? '—'}</code></li>
      <li><span>Preceding Packet Hash</span><code>{preceding ?? '—'}</code></li>
    </ol>
    {linkStatus === 'UNAVAILABLE' && <p className="wb-inspector-muted" lang="ko">이전 패킷과의 연결 근거가 없습니다.</p>}
  </>;
}

export default memo(function WorkbenchInspector({device, observation, inference, evidence, flowAvailable,
  forecastAvailable, flowPaused, equipmentDiagnosis, followCurrent}: InspectorProps) {
  const hexKey = observation
    ? `${device?.deviceId}/${observation.signalKey}/${observation.observationId}/${observation.observedAtUtc}`
    : evidence?.source;

  return <aside className="wb-inspector" id="wb-packet-inspector" aria-label="Packet inspector" lang="en">
    <Diagnosis device={device} observation={observation} inference={inference}
      flowAvailable={flowAvailable} forecastAvailable={forecastAvailable} flowPaused={flowPaused}
      equipmentDiagnosis={equipmentDiagnosis} followCurrent={followCurrent}/>
    <section className="wb-inspector-section" aria-labelledby="wb-evidence-heading">
      <header className="wb-inspector-heading">
        <Fingerprint size={15} aria-hidden="true"/>
        <h2 id="wb-evidence-heading">Raw Evidence &amp; Integrity</h2>
      </header>
      <Tabs.Root defaultValue="hex">
        <Tabs.List className="wb-evidence-tabs" aria-label="Evidence views">
          <Tabs.Trigger value="hex">HEX DUMP</Tabs.Trigger>
          <Tabs.Trigger value="hash">HASH CHAIN</Tabs.Trigger>
        </Tabs.List>
        <Tabs.Content className="wb-evidence-panel" value="hex"><HexDump identity={hexKey} evidence={evidence}/></Tabs.Content>
        <Tabs.Content className="wb-evidence-panel" value="hash"><HashChain evidence={evidence}/></Tabs.Content>
      </Tabs.Root>
    </section>
  </aside>;
});
