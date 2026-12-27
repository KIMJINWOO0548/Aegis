import {useRef, useState} from 'react';
import {ArrowRight, RotateCcw, Undo2} from 'lucide-react';
import report from '../../docs/evidence/equipment-ai-v4-flow-checks.json';
import temporal from '../../docs/evidence/equipment-ai-v4-flow-profiles.json';
import FlowActionReview from './FlowActionReview';
import './flow-checks.css';

type Finding = {
  outcome: string;
  observedTicks: number;
  peakStreak: number;
  peakValue: number | null;
  bound: number | null;
  tick: number | null;
};
type Run = {initialKey: string; findings: Record<string, Finding>};
type Choice = {id: string; present: number; absent: number};
type Node = {state: string; candidates: string[]; choices: Choice[]};
type Step = {kind: 'read' | 'skip'; id: string} | {kind: 'review'};
type Row = {id: string; finding?: Finding; before: number; after: number};
type Signature = {signature: string; positiveTicks: number; negativeTicks: number; delta: number | null};
type Profile = {id: string; label: string; requires: Record<string, string>};
const definitions: Profile[] = temporal.profiles;
const labels: Record<string, string> = temporal.labels;

const nodes: Record<string, Node> = report.nodes;
const patterns: Record<string, string> = report.patterns;
const checks = Object.fromEntries(report.checks.map(check => [check.id, check]));
const codeFor = (finding?: Finding) => finding?.outcome === 'PRESENT' ? '1' : finding?.outcome === 'ABSENT' ? '0' : '?';

// Rebuild only from explicit actions. Undoing a cross-check removes the entire batch.
export function replayChecks(run: Run, steps: Step[]) {
  let key = run.initialKey;
  const rows: Row[] = [];
  for (const step of steps) {
    for (const id of step.kind === 'review' ? report.order : [step.id]) {
      const index = report.order.indexOf(id);
      if (key[index] !== '-') continue;
      const before = nodes[key].candidates.length;
      const finding = step.kind === 'skip' ? undefined : run.findings[id];
      const code = codeFor(finding);
      key = key.slice(0, index) + code + key.slice(index + 1);
      rows.push({id, finding, before, after: nodes[key].candidates.length});
    }
  }
  const node = nodes[key];
  // When no further split is useful, look for contradictions before stopping.
  // Explicit nonresponses and unavailable inputs must stay unknown.
  const auditedKey = node.state === 'NEXT' || node.state === 'CONFLICT' ? key : report.order.map((id, i) =>
    key[i] === '-' ? codeFor(run.findings[id]) : key[i]).join('');
  const auditState = nodes[auditedKey].state === 'CONFLICT' ? 'CONFLICT'
    : node.state === 'NEXT' ? 'PENDING' : auditedKey.includes('?') ? 'INCOMPLETE' : 'CONSISTENT';
  return {key, node, rows, auditedKey, auditState};
}

// The binary audit can consult unopened checks. Only explicit reads enter this review.
export function reviewProfiles(rows: Row[], findings: Record<string, Signature> | undefined, auditState: string) {
  const opened = new Map<string, Signature>();
  let profiles = definitions;
  let known = 0;
  for (const {id, finding} of rows) {
    if (!finding) continue;
    const item = findings?.[id];
    if (!item) continue;
    opened.set(id, item);
    if (finding.outcome === 'UNKNOWN' || item.signature === 'UNKNOWN') continue;
    if ((finding.outcome === 'ABSENT') !== (item.signature === 'ABSENT')) {
      profiles = [];
      continue;
    }
    known++;
    profiles = profiles.filter(profile => profile.requires[id] === item.signature);
  }
  const complete = known === report.order.length;
  const status = profiles.length === 0 || (complete && auditState === 'CONFLICT') ? 'CONFLICT'
    : !complete || auditState !== 'CONSISTENT' ? 'PENDING'
    : profiles.length === 1 ? 'MATCH' : 'AMBIGUOUS';
  return {opened, profiles, known, status};
}

function TemporalReading({id, item}: {id: string; item?: Signature}) {
  if (!item || item.signature === 'UNKNOWN') {
    return <div className="fck-temporal" data-signature="UNKNOWN">
      {item ? '시계열 근거 부족' : '시계열 기록 없음'} · 판단 보류
    </div>;
  }
  const {positiveTicks, negativeTicks, delta} = item;
  return <div className="fck-temporal" data-signature={item.signature}>
    <span>{labels[item.signature]}</span>
    {id === 'meter' && delta != null &&
      <span>끝−처음 <b>{delta > 0 ? '+' : ''}{delta.toFixed(3)} {checks[id].unit}</b></span>}
    <span>양/음 최장 연속 초과 <b>{(positiveTicks / temporal.hz).toFixed(2)}초 / {(negativeTicks / temporal.hz).toFixed(2)}초</b></span>
  </div>;
}

type HistoryProps = {rows: Row[]; scenario: string; seed: number; auditState: string};
export function History({rows, scenario, seed, auditState}: HistoryProps) {
  const disclosed = rows.some(row => row.finding);
  const record = disclosed ? temporal.runs.find(row => row.case === scenario && row.seed === seed) : undefined;
  const {profiles, known, status, opened} = reviewProfiles(rows, record?.findings, auditState);
  // replayChecks keeps the original finding objects. A second seed can have the same signature.
  const source: Run | undefined = status === 'MATCH' && record && record.match !== 'NONE'
    && record.match === profiles[0].id && opened.size === report.order.length && rows.length === report.order.length
    ? report.runs.find(run => run.case === scenario && run.seed === seed) : undefined;
  const verdict = status === 'MATCH' ? '세부 현상 일치' : status === 'CONFLICT' ? '근거 상충'
    : status === 'AMBIGUOUS' ? '복수 후보 · 판단 보류' : '판단 보류';
  return <>
    {disclosed && <section className="fck-profiles" data-status={status} data-known={known} aria-label="시계열 현상 가설">
      <h3 aria-live="polite" aria-atomic="true">현상 가설 <span>{verdict}</span> <b>{known}/{report.order.length}</b></h3>
      {known > 0 && status !== 'CONFLICT' && (profiles.length > 3 ?
        <details key={profiles.map(p => p.id).join(',')}>
          <summary>가능한 현상 {profiles.length}개 보기</summary>
          <ul>{profiles.map(p => <li key={p.id}>{p.label}</li>)}</ul>
        </details> :
        <ul className="fck-profile-list">
          {profiles.map(profile => <li key={profile.id}>{profile.label}</li>)}
        </ul>)}
      <p>{status === 'CONFLICT' ? '조회한 기록을 함께 설명할 수 없어 판정을 보류합니다.'
        : status === 'PENDING' ? '직접 펼친 기록 중 시계열을 구분할 수 있는 항목만 반영합니다. 네 항목을 모두 확인해야 합니다.'
        : '잔차의 방향과 지속시간으로 구분한 합성 현상입니다. 물리적 원인은 별도 확인이 필요합니다.'}</p>
    </section>}
    {record && source && rows.every(row => row.finding === source.findings[row.id]) &&
      <FlowActionReview key={`${scenario}-${seed}-${record.windowSha256}`} record={record}/>}
    <section className="fck-history" aria-label="점검 이력">
    <h3>점검 이력 <span>{rows.length}건</span></h3>
    {rows.length === 0 && <p>확인한 기록이 없습니다.</p>}
    <ol>{rows.map(({id, finding, before, after}, index) => {
      const result = finding?.outcome ?? 'UNKNOWN';
      const present = result === 'PRESENT';
      return <li key={id} data-check={id} data-result={result}>
        <div><b>{index + 1}</b> {checks[id].label}</div>
        <strong>{present ? '지속 이탈' : result === 'ABSENT' ? '지속 이탈 없음' : finding ? '근거 부족' : '응답 없음'}</strong>
        <div className="fck-measurement">
          <div className="fck-reading">
            {finding && finding.tick != null && finding.peakValue != null && finding.bound != null ?
              <>T{finding.tick} · 잔차 {finding.peakValue.toFixed(3)} {checks[id].unit} · 허용 ±{finding.bound.toFixed(3)}
                <span>최장 초과 {finding.peakStreak}틱 · 유효 관측 {finding.observedTicks}틱</span></> :
              '후보를 제외하지 않았습니다.'}
          </div>
          {finding && <TemporalReading id={id} item={opened.get(id)}/>}
        </div>
        <div className="fck-count">후보 {before} <ArrowRight size={13} aria-label="에서"/> {after}개</div>
      </li>;
    })}</ol>
    {disclosed && <p className="fck-explain">양·음은 잔차의 부호입니다. 유량계 변화량은 가장 오래 연속 초과한 구간의 끝값에서 시작값을 뺀 값입니다.</p>}
    </section>
  </>;
}

function Comparison() {
  const {adaptive, fixed, total} = report.summary;
  const validation = temporal.validation;
  return <div className="fck-compare">
    <h3>합성 시험 {total}건 · 점검 순서 비교</h3>
    {[{label:'추천 순서', data:adaptive}, {label:'고정 순서', data:fixed}].map(({label, data}) => {
      return <p key={label}>{label} <b>중앙값 {data.medianChecks}회</b>
        <span>직접 조회 {data.opened} · 자동 대조 {data.automatic}</span>
        <span>일치 {data.correct} · 오판 {data.wrong} · 미결 {data.unresolved}</span></p>;
    })}
    <div className="fck-validation">
      <h3>별도 합성 검증 {validation.total}건 · 세부 현상 일치</h3>
      {[{name:'이탈 유무', counts:validation.binary}, {name:'이탈 방향', counts:validation.direction}, {name:'시계열', counts:validation.temporal}].map(({name, counts}) =>
        <p key={name}>{name} <span>일치 {counts.correct} · 미결 {counts.unresolved} · 오판 {counts.wrong}</span></p>)}
      <p>판단 보류 대조군 <span>시계열 판정 {validation.controls.temporalAccepted}/{validation.controls.total} · 고유 잔차 기록 {validation.controls.distinctWindows}건</span></p>
    </div>
    <p>SHADOW 재생 결과입니다. 유량계·공급압·하류 부하 점검은 공통 기준계를 사용합니다. 현장 점검 시간과 원인 확정 정확도는 검증되지 않았습니다.</p>
  </div>;
}

function Session({run}: {run: Run & {case: string; seed: number}}) {
  const [steps, setSteps] = useState<Step[]>([]);
  const [preferred, setPreferred] = useState('');
  const heading = useRef<HTMLHeadingElement>(null);
  const {key, node, rows, auditState} = replayChecks(run, steps);
  const choices = node.choices.filter(option => key[report.order.indexOf(option.id)] === '-');
  const selected = choices.find(option => option.id === preferred) ?? choices[0];
  const check = selected && checks[selected.id];
  const blocked = report.order.filter((_, i) => run.initialKey[i] === '?');
  const unknown = key.includes('?') || auditState === 'INCOMPLETE';
  const matched = auditState === 'CONSISTENT';
  const conflict = auditState === 'CONFLICT';
  const title = check ? check.label : conflict ? '근거 충돌' : !matched ? '판단 보류'
    : key.includes('-') ? '증상 조합 잠정 일치' : '증상 조합 일치';

  function change(next: Step[]) {
    setPreferred('');
    setSteps(next);
    heading.current?.focus({preventScroll: true});
  }

  return <section className="fck-lab" data-state={node.state} data-audit={auditState} data-key={key} aria-label="점검 순서 재생">
    <div className="fck-grid">
      <section className="fck-inspect">
        <header>
          <h3 className="fck-title" ref={heading} tabIndex={-1}>{title}</h3>
          <div>
            <button type="button" disabled={!steps.length} onClick={() => change(steps.slice(0, -1))}>
              <Undo2 size={14} aria-hidden="true"/>이전 단계
            </button>
            <button type="button" disabled={!steps.length} onClick={() => change([])}>
              <RotateCcw size={14} aria-hidden="true"/>처음부터
            </button>
          </div>
        </header>
        {check ? <>
          <p>{check.purpose}</p>
          <p className="fck-source">근거 · {check.source} <span>{check.revision}</span></p>
          <fieldset className="fck-options" aria-label="점검별 결과에 따라 남는 후보 수">
            <div className="fck-columns" aria-hidden="true"><span>점검 선택</span><span>지속 이탈</span><span>미검출</span></div>
            {choices.map(({id, present, absent}, i) =>
              <button type="button" key={id} data-check={id} aria-pressed={id === check.id}
                aria-label={`${checks[id].label}${i === 0 ? ' 추천' : ''}, 지속 이탈 시 ${present}개, 미검출 시 ${absent}개`}
                onClick={() => setPreferred(id)}>
                <span>{checks[id].label}{i === 0 && <em>추천</em>}</span>
                <b>{present}개</b><b>{absent}개</b>
              </button>)}
          </fieldset>
          <p>숫자는 각 결과에서 남는 후보 수입니다. 두 값 중 큰 쪽이 가장 작은 점검을 먼저 추천합니다.</p>
          <div className="fck-actions">
            <button type="button" onClick={() => change([...steps, {kind:'read', id:check.id}])}>기록 확인</button>
            <button type="button" onClick={() => change([...steps, {kind:'skip', id:check.id}])}>응답 없음</button>
            <span>모의 대기 {check.waitSeconds}초 · 비용 {check.cost}점</span>
          </div>
        </> : <>
          <p>{conflict ? '확인한 기록을 모두 설명하는 증상 조합이 없습니다. 미등록 이상이나 계측 오류를 검토해야 합니다.'
            : matched ? '자동 대조를 포함한 모든 기록이 한 가지 증상 조합과 일치합니다. 실제 원인은 별도 확인이 필요합니다.'
            : key === '????' ? '판별에 사용할 수 있는 기록이 없습니다. 신호 품질과 운전 조건을 확인하세요.'
            : auditState === 'INCOMPLETE' ? '일부 근거를 확인하지 못해 남은 후보를 검증할 수 없습니다.'
            : '현재 기록으로는 남은 후보를 더 구분할 수 없습니다.'}</p>
          {key.includes('-') && <div className="fck-actions">
            <button type="button" onClick={() => change([...steps, {kind:'review'}])}>나머지 근거 대조</button>
          </div>}
        </>}
      </section>
      <section className="fck-summary">
        <h3 aria-live="polite" aria-atomic="true">남은 증상 조합 <b>{conflict ? 0 : node.candidates.length}개</b></h3>
        <ul className="fck-candidates">
          {!conflict && node.candidates.map(name => <li key={name}>{patterns[name]}</li>)}
        </ul>
        {conflict && <p>일치하는 후보 없음</p>}
        {blocked.length > 0 && <p>처음부터 확인 불가 · {blocked.map(id => checks[id].label).join(', ')}</p>}
        {unknown && <p className="fck-hold">미확인 근거가 남았습니다. 결측과 무응답은 후보를 줄이지 않습니다.</p>}
      </section>
    </div>
    <History rows={rows} scenario={run.case} seed={run.seed} auditState={auditState}/>
    <Comparison/>
  </section>;
}

export default function FlowChecks({scenario, seed}: {scenario: string; seed: number}) {
  const run = report.runs.find(row => row.case === scenario && row.seed === seed);
  if (!run) return <p role="status">해당 실행의 점검 기록이 없습니다.</p>;
  return <Session key={`${scenario}-${seed}`} run={run}/>;
}
