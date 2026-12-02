import {memo, useState, type KeyboardEvent} from 'react';
import {Activity, ChevronLeft, ChevronRight, Fingerprint} from 'lucide-react';
import {Tabs} from 'radix-ui';
import {formatValue, signalLabels, type Device, type InferenceStatus, type Observation} from './data';
import './workbench-inspector.css';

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
  inference?: InferenceStatus;
  evidence?: Evidence;
};

const hexColumns = 8;
const pageSize = 128;
const hex = (value: number, width = 2) => value.toString(16).toUpperCase().padStart(width, '0');
const ascii = (byte: number) => byte >= 32 && byte <= 126 ? String.fromCharCode(byte) : '.';
const percent = new Intl.NumberFormat('en-US', {style: 'percent', maximumFractionDigits: 0});
const sha256Pattern = /^[a-f\d]{64}$/i;

function Diagnosis({device, observation, inference}: Pick<InspectorProps, 'device' | 'observation' | 'inference'>) {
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
      <h3 className="wb-inspector-subheading">Feature Attribution</h3>
      {attributions.length > 0 ? <ul className="wb-attribution-list">
        {attributions.map((item, index) => <li key={`${item.feature}:${index}`}>
          <div><span>{item.feature}</span><strong>{percent.format(item.importance)}</strong></div>
          <meter aria-label={item.feature} min={0} max={1} value={item.importance}/>
        </li>)}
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

  function moveByte(event: KeyboardEvent<HTMLDivElement>) {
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
    <div className="wb-hex" role="group" aria-label="16진 바이트" onKeyDown={moveByte}>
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
            {row.map((byte, column) => <span key={column} data-highlighted={selected === offset + column}>{ascii(byte)}</span>)}
          </div>
        </div>;
      })}
    </div>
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

export default memo(function WorkbenchInspector({device, observation, inference, evidence}: InspectorProps) {
  const hexKey = observation
    ? `${device?.deviceId}/${observation.signalKey}/${observation.observationId}/${observation.observedAtUtc}`
    : evidence?.source;

  return <aside className="wb-inspector" id="wb-packet-inspector" aria-label="Packet inspector" lang="en">
    <Diagnosis device={device} observation={observation} inference={inference}/>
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
