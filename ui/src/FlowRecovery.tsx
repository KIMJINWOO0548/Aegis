import {useState} from 'react';
import {CircleCheck, CirclePause, RotateCcw} from 'lucide-react';
import report from '../../docs/evidence/equipment-ai-v4-flow-recovery.json';
import './flow-recovery.css';

type Run = typeof report.runs[number];
const cases: Record<string, string> = {
  'recurring-extra': '네 번째 운전에서 재발',
  'poor-first': '첫 운전의 신호 품질 미달',
  verified: '같은 부하에서 회복',
  'no-load': '무부하 운전',
  'changed-setpoint': '목표 유량 변경',
  gap: '필수 신호 단절',
  transient: '일시적 안정',
  'late-deviation': '안정 이후 이탈',
  'missing-action': '조치 기록 누락',
  'dependent-meter': '공통 계측 경로',
  'control-abnormal': '제어 성능 이상',
  'cause-unresolved': '원인 해소 미확인',
  'product-unknown': '제품 품질 미확인',
  'neighbor-impact': '이웃 모듈 영향',
  incomplete: '관찰 조기 종료',
  'deadline-crossing': '검증 기한 초과',
  'recurring-partial': '검증 도중 재발',
};

const reasons: Record<string, string> = {
  UNCONFIRMED_ACTION: '독립 조치 기록 미확인',
  SHARED_MEASUREMENT: '독립 계측 근거 부족',
  CONTROL_NOT_CONFIRMED: '제어 성능 회복 미확인',
  CAUSE_NOT_CLEARED: '원인 해소 미확인',
  PRODUCT_NOT_CONFIRMED: '제품 품질 미확인',
  NEIGHBOR_IMPACT: '이웃 모듈에 영향',
  INCOMPLETE_OBSERVATION: '전체 관찰 기간 미충족',
  INSUFFICIENT_CYCLES: '비교 가능한 운전 부족',
  CONTEXT_MISMATCH: '운전 조건 불일치',
  LOW_QUALITY: '신호 품질 미달',
  GAP: '필수 신호 단절',
  SHORT_STABILITY: '연속 안정 시간 부족',
  LATE_DEVIATION: '안정 이후 이탈',
  RECURRENCE: '동일 이상 재발',
  WINDOW_INCOMPLETE: '구간 관찰 미완료',
};

function explain(codes: string[]) {
  return codes.map(code => reasons[code] ?? `알 수 없는 사유 (${code})`).join(' · ');
}

const requiredSeconds = report.criteria.stableTicks / report.hz;
const cycleCount = report.criteria.followups;
const minQuality = report.criteria.minQualityPct / 100;

function elapsed(ticks: number) {
  const seconds = ticks / report.hz;
  const remainder = Number((seconds % 60).toFixed(3));
  return [seconds >= 60 && `${Math.floor(seconds / 60)}분`, (remainder || !seconds) && `${remainder}초`]
    .filter(Boolean).join(' ');
}

function WindowEvidence({item}: {item: Run['windows'][number]}) {
  const initial = item.role === 'INITIAL';
  const excluded = item.role === 'EXCLUDED';
  const extra = item.role === 'EXTRA';
  const role = initial ? '조치 직후' : excluded ? '비교 제외' : extra ? '추가 관찰' : '필수 운전';
  const stable = item.longestStableTicks / report.hz;
  const recurrence = item.reasons.includes('RECURRENCE');
  const detail = explain(item.reasons) || (excluded ? '비교 범위 밖' : extra ? '추가 기록' : '구간 기준 충족');
  // Truncate near the threshold so a sub-95% reading never appears to pass.
  const quality = Math.floor(item.qualityRatio * 1000) / 10;
  return <li data-role={item.role} data-recurrence={recurrence}>
    <div className="fr-role"><b>{initial ? '초기' : item.id}</b>{role}</div>
    <div className="fr-quality" data-low={item.qualityRatio < minQuality}>
      <span className="fr-mobile">품질 </span><b>{quality.toFixed(1)}%</b>
    </div>
    <div className="fr-stability" data-low={stable < requiredSeconds}>
      <span className="fr-mobile">최장 안정</span>
      <span className="fr-track" aria-hidden="true">
        <span style={{width: `${Math.min(100, stable / requiredSeconds * 100)}%`}}/>
      </span>
      <b>{Number(stable.toFixed(2))}초</b>
    </div>
    <span className="fr-note" data-issue={item.reasons.length > 0}>{detail}</span>
  </li>;
}

export function RecoveryEvidence({run}: {run: Run}) {
  const verified = run.state === 'VERIFIED';
  const recurrent = run.state === 'RECURRENT';
  const Icon = verified ? CircleCheck : recurrent ? RotateCcw : CirclePause;
  const description = verified
    ? '같은 조건에서 초기 구간과 후속 운전의 기준을 충족했고 관찰 기간에 재발이 없었습니다.'
    : explain(run.reasons) || '검증 근거 부족';
  return <>
    <div className="fr-verdict" data-state={run.state} role="status" aria-atomic="true">
      <div><Icon size={20} aria-hidden="true"/>
        <strong>{verified ? '회복 확인' : recurrent ? '재발 확인' : '판단 보류'}</strong>
        {recurrent && run.recurrenceTick != null &&
          <span className="fr-timing">조치 후 {elapsed(run.recurrenceTick)}</span>}
      </div>
      <p>{description}</p>
    </div>
    <section className="fr-record" aria-label="구간별 회복 근거">
      <header>
        <h3>초기 관찰과 후속 운전</h3>
        <span>비교 대상 <b>{run.selected.length} / {cycleCount}</b></span>
      </header>
      <p>같은 운전 조건에서 신호 품질 {report.criteria.minQualityPct}% 이상, 단절 없이 유량이 목표 ±{report.criteria.toleranceLpm} L/min 안에 {requiredSeconds}초 이상 유지돼야 합니다.</p>
      <div className="fr-columns" aria-hidden="true">
        <span>관찰 구간</span><span>신호 품질</span><span>최장 연속 안정 / {requiredSeconds}초</span><span>구간 근거</span>
      </div>
      <ol className="fr-windows">
        {run.windows.map(item => <WindowEvidence key={item.id} item={item}/>)}
      </ol>
      <p>비교 가능한 첫 세 운전은 이후 기록으로 대체하지 않습니다. 추가 관찰에서 확인된 재발도 판정에 반영합니다.</p>
    </section>
  </>;
}

export default function FlowRecovery() {
  const [name, setName] = useState('recurring-extra');
  const run = report.runs.find(row => row.case === name);
  const counts = report.summary;
  return <section className="fr-lab" aria-label="회복 검증">
    <div className="dl-controls">
      <label>회복 검증 사례
        <select aria-label="회복 검증 사례" value={name} onChange={event => setName(event.target.value)}>
          {report.runs.map(row => <option key={row.case} value={row.case}>{cases[row.case] ?? row.case}</option>)}
        </select>
      </label>
      {run && <span>관찰 {elapsed(run.observedTicks)} / {elapsed(report.deadlineTicks)} · {report.hz} Hz</span>}
    </div>
    {run ? <RecoveryEvidence run={run}/> : <p role="status">이 사례의 검증 기록이 없습니다.</p>}
    <section className="fr-summary" aria-label="합성 시험 집계">
      <span>전체 <b>{counts.total}</b>건</span>
      <span>회복 확인 <b>{counts.verified}</b></span>
      <span>판단 보류 <b>{counts.inconclusive}</b></span>
      <span>재발 확인 <b>{counts.recurrent}</b></span>
      <span>잘못된 종결 <b>{counts.falseClosures}</b></span>
      <span>회복 확인 누락 <b>{counts.missedVerified}</b></span>
    </section>
    <p>이 판정은 관찰한 기간에 한합니다. 조치가 회복을 일으켰는지는 별도 비교가 필요합니다.</p>
  </section>;
}
