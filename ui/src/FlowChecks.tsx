import {useRef, useState} from 'react';
import {ArrowRight, RotateCcw, Undo2} from 'lucide-react';
import report from '../../docs/evidence/equipment-ai-v4-flow-checks.json';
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

function History({rows}: {rows: Row[]}) {
  return <section className="fck-history" aria-label="점검 이력">
    <h3>점검 이력 <span>{rows.length}건</span></h3>
    {rows.length === 0 && <p>확인한 기록이 없습니다.</p>}
    <ol>{rows.map(({id, finding, before, after}, index) => {
      const result = finding?.outcome ?? 'UNKNOWN';
      const present = result === 'PRESENT';
      return <li key={id} data-check={id} data-result={result}>
        <div><b>{index + 1}</b> {checks[id].label}</div>
        <strong>{present ? '지속 이탈' : result === 'ABSENT' ? '지속 이탈 없음' : finding ? '근거 부족' : '응답 없음'}</strong>
        <div className="fck-reading">
          {finding && finding.tick != null && finding.peakValue != null && finding.bound != null ?
            <>T{finding.tick} · 잔차 {finding.peakValue.toFixed(3)} {checks[id].unit} · 허용 ±{finding.bound.toFixed(3)}
              <span>최장 초과 {finding.peakStreak}틱 · 유효 관측 {finding.observedTicks}틱</span></> :
            '후보를 제외하지 않았습니다.'}
        </div>
        <div className="fck-count">후보 {before} <ArrowRight size={13} aria-label="에서"/> {after}개</div>
      </li>;
    })}</ol>
  </section>;
}

function Comparison() {
  const {adaptive, fixed, total} = report.summary;
  return <div className="fck-compare">
    <h3>합성 시험 {total}건 · 점검 순서 비교</h3>
    {[{label:'추천 순서', data:adaptive}, {label:'고정 순서', data:fixed}].map(({label, data}) => {
      return <p key={label}>{label} <b>중앙값 {data.medianChecks}회</b>
        <span>직접 조회 {data.opened} · 자동 대조 {data.automatic}</span>
        <span>일치 {data.correct} · 오판 {data.wrong} · 미결 {data.unresolved}</span></p>;
    })}
    <p>SHADOW 재생 결과입니다. 유량계·공급압·하류 부하 점검은 공통 기준계를 사용합니다. 현장 점검 시간과 원인 확정 정확도는 검증되지 않았습니다.</p>
  </div>;
}

function Session({run}: {run: Run}) {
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
  const title = check ? check.label : conflict ? '근거 충돌' : matched ? '증상 조합 일치' : '판단 보류';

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
    <History rows={rows}/>
    <Comparison/>
  </section>;
}

export default function FlowChecks({scenario, seed}: {scenario: string; seed: number}) {
  const run = report.runs.find(row => row.case === scenario && row.seed === seed);
  if (!run) return <p role="status">해당 실행의 점검 기록이 없습니다.</p>;
  return <Session key={`${scenario}-${seed}`} run={run}/>;
}
