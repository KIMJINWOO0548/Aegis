import {lazy, memo, Suspense, useState} from 'react';
import {ArrowRight, ChevronRight, CircleGauge, FlaskConical, GitBranch, SlidersHorizontal, TriangleAlert, Waves} from 'lucide-react';
import report from '../../docs/evidence/equipment-ai-v4-residuals.json';
import stress from '../../docs/evidence/equipment-ai-v4-direction-stress.json';
import FlowPreview from './FlowPreview';
import './diagnosis-lab.css';

const FlowConsensus = lazy(() => import('./FlowConsensus'));
const FlowRecovery = lazy(() => import('./FlowRecovery'));
const FlowChecks = lazy(() => import('./FlowChecks'));
const FlowDetection = lazy(() => import('./FlowDetection'));

type Run = typeof report.runs[number];
const cases: Record<string, string> = {
  'valve-lag': '밸브 지연 + 부하 증가', 'valve-stiction': '밸브 고착 + 부하 증가',
  'pressure-and-sensor': '공급압 저하 + 계측 편향', 'setpoint-and-bias': '목표 변경 + 계측 편향',
  'sensor-drift': '센서 드리프트 −', 'sensor-drift-positive': '센서 드리프트 +',
  'sensor-bias': '센서 편향 −', 'sensor-bias-positive': '센서 편향 +',
  'sensor-missing': '센서 결측', 'downstream-load': '하류 부하 증가',
  'supply-loss': '공급압 저하', 'supply-fluctuation': '공급압 변동', 'supply-interlock': '공급압 인터록',
  'valve-lag-unexcited': '밸브 지연 · 명령 고정', 'normal-steady': '정상 운전',
  'normal-setpoint-up': '승인 목표 상승', 'normal-setpoint-down': '승인 목표 하강',
};
const profiles: Record<string, string> = {
  'latent-reference-bias+load': '기준계 편향 + 부하 변화',
  'latent-reference-bias': '숨은 기준계 편향', 'primary-bias+load': '주계 편향 + 부하 변화',
  'masked-deviation': '가려진 실제 이탈', 'fabricated-deviation': '가짜 이탈',
  'primary-bias': '주계 편향', 'shared-origin': '공통 계측 경로', 'unverified-pair': '같은 관측 · 반대 참값',
  'near-tolerance': '허용폭 부근', 'tolerance-edge': '허용폭 경계', nominal: '기준 조건',
};
const stages = [
  {feature:'r_supply', id:'SUPPLY_PRESSURE_CHANGE', label:'공급압', icon:CircleGauge,
    check:'공급압과 같은 시각의 기준 유량을 대조하세요. 이웃 모듈도 같은 시점에 변했는지 확인하세요.'},
  {feature:'r_valve', id:'VALVE_TRACKING', label:'밸브 추종', icon:SlidersHorizontal,
    check:'명령 변화 직후의 위치 피드백과 예상 응답을 대조하세요. 지연과 고착은 이 근거만으로 구별하기 어렵습니다.'},
  {feature:'r_meter', id:'METER_DISAGREEMENT', label:'유량계 차이', icon:Waves,
    check:'두 계기의 교정 이력과 신호 경로를 확인하세요. 어느 계기에 편향이 있는지는 아직 알 수 없습니다.'},
  {feature:'r_load', id:'DOWNSTREAM_LOAD_CHANGE', label:'하류 부하', icon:GitBranch,
    check:'같은 유량에서 하류 압력이 어떻게 달라졌는지 확인하세요. 부하 변경 이력과 기준계 오차도 대조하세요.'},
];
const seeds = [...new Set(report.runs.map(row => row.seed))];
const ms = (tick: number) => `${Math.round(tick * 1000 / report.hz)} ms`;
const labels = (ids: string[]) => ids.map(id => stages.find(item => item.id === id)?.label ?? id).join(' · ');

export function RunEvidence({run}: {run: Run}) {
  const {snapshot, firstSupportTicks} = run;
  const candidates: string[] = snapshot.candidates;
  const starts: Record<string, number | undefined> = firstSupportTicks;
  const missing = snapshot.state === 'UNKNOWN';
  const inactive = snapshot.state === 'UNEXCITED';
  const summary = missing ? '계측 누락 · 판단 보류' : inactive ? '명령 변화 부족 · 추종 판단 보류'
    : snapshot.state === 'COMPETING' ? '근거 충돌 · 판단 보류'
    : snapshot.candidates.length ? labels(snapshot.candidates) : '지속 이탈 없음';
  const ordered = stages.filter(item => starts[item.id] != null)
    .sort((a,b) => Number(starts[a.id]) - Number(starts[b.id]));
  return <>
    <section className="dl-path" aria-label="유량 계통별 최초 근거">
      {stages.map(({id, label, icon: Icon}) => {
        const start = starts[id];
        return <div key={id} data-active={start != null}>
          <span className="dl-symbol"><Icon size={21} aria-hidden="true"/></span>
          <b>{label}</b>
          <span>{start != null ? `+${ms(start)}` : missing ? '판단 보류' :
            inactive && id === 'VALVE_TRACKING' ? '자극 부족' : '후보 없음'}</span>
        </div>;
      })}
    </section>
    <FlowPreview key={`${run.case}:${run.seed}`} data={run.preview} onset={report.startTick} hz={report.hz}/>
    <div className="dl-grid">
      <section className="dl-values">
        <header><h3>잔차 근거</h3><span>주입 기준 +{ms(snapshot.offsetTick)} · T{snapshot.tick}</span></header>
        {missing ? <p className="dl-hold">유량계 입력이 없어 이 시점의 수치를 표시할 수 없습니다.</p> :
          <table><thead><tr><th>관측 항목</th><th>잔차</th><th>허용폭</th><th>연속 초과</th></tr></thead>
            <tbody>{stages.map(stage => {
              const item = snapshot.evidence.find(e => e.feature === stage.feature);
              if (!item) return null;
              return <tr key={stage.id} data-active={candidates.includes(stage.id)}>
                <th scope="row">{stage.label}</th>
                <td>{item.observable ? `${item.value.toFixed(3)} ${item.unit}` : '—'}</td>
                <td>±{item.bound.toFixed(3)}</td>
                <td>{item.observable ? `${item.consecutive} 틱` : '자극 부족'}</td>
              </tr>;
            })}</tbody>
          </table>}
        <p>같은 방향으로 허용폭을 6틱 연속 벗어나면 후보로 표시합니다. 최초 근거 시각은 고장 발생 순서를 뜻하지 않습니다.</p>
      </section>
      <section className="dl-detail">
        <header><h3>판단과 다음 확인</h3><span>{snapshot.state}</span></header>
        <h4 aria-live="polite">{summary}</h4>
        {ordered.map(stage => <p key={stage.id}><ChevronRight size={14} aria-hidden="true"/>{stage.check}</p>)}
        {!ordered.length && <p>{missing ? '수집 품질과 마지막 유효 시각을 확인하세요.' :
          inactive ? '명령이 자연스럽게 변했던 이전 기록에서 위치 응답을 확인하세요.' :
          '관측 구간만으로 고장이 없거나 회복됐다고 확정할 수 없습니다.'}</p>}
        {run.expected.length > 0 && <div className="dl-truth">시험 라벨 <strong>{labels(run.expected)}</strong></div>}
      </section>
    </div>
  </>;
}

export function StressComparison(){
  return <section className="dl-stress">
    <div className="dl-warning"><TriangleAlert size={18} aria-hidden="true"/>
      <div><strong>승격 차단 · 기준계 편향과 부하 변화가 겹치면 반대 방향을 확정할 수 있습니다.</strong>
        <p>같은 합성 관측을 두 방식으로 판별했습니다. 각 행은 같은 시드를 공유하며, 보류도 전체 표본에 포함합니다.</p></div>
    </div>
    {/* biome-ignore lint/a11y/noNoninteractiveTabindex: Keyboard users need to scroll the wide table horizontally. */}
    <section className="dl-scroll" tabIndex={0} aria-label="방식별 계측 반례 비교">
      <table>
        <thead><tr><th>계측 조건</th><th>표본</th><th>기준계 단독 정답</th><th>v4 정답</th><th>판단 보류</th><th>반대 방향</th><th>거짓 정상</th><th>거짓 이탈</th></tr></thead>
        <tbody>{Object.entries(profiles).map(([key, label]) => {
          const item = stress.cases[key as keyof typeof stress.cases];
          const {v4} = item;
          return <tr key={key}><th scope="row">{label}</th><td data-name="표본">{v4.total}</td>
            <td data-name="기준계 정답">{item.referenceOnly.correct}</td>
            <td data-name="v4 정답">{v4.correct}</td>
            <td data-name="판단 보류">{v4.unknown}</td>
            <td data-name="반대 방향" data-error={v4.opposite>0}>{v4.opposite}</td>
            <td data-name="거짓 정상" data-error={v4.falseInBand>0}>{v4.falseInBand}</td>
            <td data-name="거짓 이탈" data-error={v4.falseDeviation>0}>{v4.falseDeviation}</td>
          </tr>;
        })}</tbody>
      </table>
    </section>
    <p>오판과 판단 보류 열은 v4 기준입니다. 기준계 단독은 같은 품질 검사를 거쳐 기준 유량의 오차 구간으로 방향을 판별합니다.</p>
  </section>;
}

function DiagnosisLab() {
  const [view, setView] = useState<'runs'|'checks'|'stress'|'consensus'|'recovery'|'detection'>('runs');
  const [scenario, setScenario] = useState('valve-lag');
  const [seed, setSeed] = useState(seeds[0]);
  const run = report.runs.find(row => row.case === scenario && row.seed === seed);
  const totals = report.summary;
  return <section className="diagnosis-lab" lang="ko" aria-label="장비 진단 실험실">
    <div className="dl-head">
      <div><h2><FlaskConical size={19} aria-hidden="true"/>장비 진단 실험실</h2>
        <span>유량·압력 합성 시험 · SHADOW · 읽기 전용 재생</span></div>
      <div className="dl-switch">
        <button type="button" aria-pressed={view==='runs'} onClick={()=>setView('runs')}>사건 분석</button>
        <button type="button" aria-pressed={view==='detection'} onClick={()=>setView('detection')}>감지 비교</button>
        <button type="button" aria-pressed={view==='checks'} onClick={()=>setView('checks')}>점검 순서</button>
        <button type="button" aria-pressed={view==='stress'} onClick={()=>setView('stress')}>계측 반례</button>
        <button type="button" aria-pressed={view==='consensus'} onClick={()=>setView('consensus')}>계측 비교</button>
        <button type="button" aria-pressed={view==='recovery'} onClick={()=>setView('recovery')}>회복 검증</button>
      </div>
    </div>
    {view === 'detection' ? <Suspense fallback={<p role="status">감지 비교를 불러오는 중…</p>}>
      <FlowDetection/>
    </Suspense> : view === 'recovery' ? <Suspense fallback={<p role="status">회복 근거를 불러오는 중…</p>}>
      <FlowRecovery/>
    </Suspense> : view === 'consensus' ? <Suspense fallback={<p role="status">계측 비교를 불러오는 중…</p>}>
      <FlowConsensus profiles={profiles}/>
    </Suspense> : view === 'stress' ? <StressComparison/> : <>
      <div className="dl-controls">
        <label>{view==='checks'?'재생 기록':'시험 시나리오'}<select aria-label={view==='checks'?'재생 기록':'시험 시나리오'} value={scenario} onChange={e=>setScenario(e.target.value)}>
          {Object.entries(cases).map(([key, label],i)=><option key={key} value={key}>
            {view==='checks'?`기록 ${String(i+1).padStart(2,'0')}`:label}
          </option>)}
        </select></label>
        <div className="dl-seeds">시드 <div className="dl-switch">{seeds.map(value =>
          <button key={value} type="button" aria-pressed={value===seed} onClick={()=>setSeed(value)}>{value}</button>)}</div>
        </div>
        <span>{report.hz} Hz · {(report.endTickExclusive-report.startTick)/report.hz} s</span>
      </div>
      {view === 'checks' ? <Suspense fallback={<p role="status">점검 기록을 불러오는 중…</p>}>
        <FlowChecks key={`${scenario}:${seed}`} scenario={scenario} seed={seed}/>
      </Suspense> : <>
      {run ? <RunEvidence run={run}/> : <p role="status">해당 실행의 기록이 없습니다.</p>}
      <footer>
        <div>전체 고장 시험 · 첫 후보 집합 일치 <b>{totals.firstSetExactRuns}/{totals.targetRuns}</b>
          <ArrowRight size={14} aria-hidden="true"/> 구간 내 일치 <b>{totals.everExactRuns}/{totals.targetRuns}</b></div>
        <button type="button" onClick={()=>setView('stress')}><TriangleAlert size={14} aria-hidden="true"/>승격 차단 근거 보기<ChevronRight size={14} aria-hidden="true"/></button>
      </footer>
      </>}
    </>}
  </section>;
}

export default memo(DiagnosisLab);
