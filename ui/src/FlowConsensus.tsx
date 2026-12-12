import {useState} from 'react';
import {Eye, EyeOff, TriangleAlert} from 'lucide-react';
import report from '../../docs/evidence/equipment-ai-v4-flow-consensus.json';
import './flow-consensus.css';

const methods = {
  referenceOnly: '기준계 단독', v4: '기존 압력 대조', interval2: '두 계기 구간',
  median3: '세 계기 중앙값', interval3: '세 계기 구간 · 고장 1개',
  interval3Max2: '세 계기 구간 · 고장 2개',
};
type Scenario = keyof typeof report.snapshots;
type Sample = typeof report.snapshots[Scenario];
type Arm = 'interval2' | 'interval3' | 'interval3Max2';
type Scores = typeof report.totals;
const choices: [Arm, string][] = [
  ['interval2', '2계기 · 1고장'], ['interval3', '3계기 · 1고장'], ['interval3Max2', '3계기 · 2고장'],
];
const extra: Record<string,string> = {
  'beyond-model-pair': '같은 세 계측값 · 반대 참값',
  'common-mode-bias': '두 계기 동시 편향',
  'latent-witness-bias': '추가 계기 편향',
  'shared-witness': '추가 계기 출처 공유',
  'stale-witness': '추가 계기 시각 지연',
};
const directions: Record<string,string> = {
  BELOW:'하방 이탈', ABOVE:'상방 이탈', IN_BAND:'허용폭 안', UNKNOWN:'판단 보류',
};
const explanations: Record<string,string> = {
  AMBIGUOUS_DIRECTION: '가능한 유량이 판정 경계에 걸칩니다. 독립 계측으로 범위를 좁혀야 합니다.',
  METER_DISAGREEMENT: '계기 사이에 불일치가 있습니다. 고장 수 가정을 확인하고 각 계기의 교정 기록을 대조하세요.',
  CONSISTENT_INTERVALS: '모든 유효한 가설에서 같은 방향이 나옵니다. 공통 교정 오류가 없는지도 확인하세요.',
  NO_FEASIBLE_INTERVAL: '허용한 고장 수로 관측을 설명할 수 없습니다. 오차 한계와 계기 상태를 확인하세요.',
  UNVERIFIED_REFERENCE_BOUND: '기준계의 오차 보증을 확인할 수 없습니다.',
  UNVERIFIED_INDEPENDENCE: '계측 출처가 겹칩니다. 독립적인 신호 경로를 확인하세요.',
  INVALID_READING: '계측 시각 또는 품질이 일치하지 않습니다. 원래 표본을 확인하세요.',
};

function verdict(actual: number, target: number, direction: string) {
  if (direction === 'UNKNOWN') return '판단 보류';
  const expected = Math.abs(actual - target) <= report.toleranceLpm ? 'IN_BAND' :
    actual > target ? 'ABOVE' : 'BELOW';
  if (expected === direction) return '일치';
  if (expected === 'IN_BAND') return '거짓 이탈';
  return direction === 'IN_BAND' ? '거짓 정상' : '반대 방향';
}

export function ConsensusDetail({sample,arm,reveal}: {sample: Sample; arm: Arm; reveal: boolean}) {
  const result = sample[arm];
  const direction = sample.directions[arm];
  const {lowerLpm,upperLpm} = result;
  const target = sample.targetLpm;
  const readings = [
    ['주계', sample.primaryLpm], ['기준계', sample.referenceLpm], ['추가 계기', sample.witnessLpm],
  ] as const;
  const extent = Math.max(0.55, ...readings.map(([,v])=>Math.abs(v-target))) + 0.05;
  const position = (flow: number) => `${50 + (flow-target)*50/extent}%`;
  const truths = 'alternativeActualLpm' in sample
    ? [sample.actualLpm,sample.alternativeActualLpm] : [sample.actualLpm];
  const hasBounds = lowerLpm != null && upperLpm != null;
  return <section className="fc-inspect" aria-label="선택한 관측의 판별 근거">
    <div className="fc-plot">
      <header><h3>계측값 비교</h3><span>목표 {target.toFixed(2)} ± {report.toleranceLpm} L/min</span></header>
      <div className="fc-ruler" aria-hidden="true">
        <span>{(target-extent).toFixed(2)}</span><span>{target.toFixed(2)}</span><span>{(target+extent).toFixed(2)}</span>
      </div>
      {readings.map(([label,value],i)=>{
        const excluded = i===2 && arm==='interval2';
        return <div className="fc-reading" key={label} data-inactive={excluded}>
          <span>{label}</span>
          <div className="fc-track" aria-hidden="true">
            <i style={{left:position(target-report.toleranceLpm),right:position(target-report.toleranceLpm)}}/>
            {!excluded && <b style={{left:position(value)}}/>}
          </div>
          <strong>{excluded?'미사용':value.toFixed(3)}</strong>
        </div>;
      })}
      <p>음영은 목표 허용폭입니다. 하류 압력 {sample.downstreamKpa.toFixed(2)} kPa는 부하에 따라 달라져 유량 투표에서 제외합니다.</p>
    </div>
    <div className="fc-result" aria-live="polite">
      <header><h3>조건부 판단</h3><span>시드 {sample.seed}</span></header>
      <strong data-held={direction==='UNKNOWN'}>{directions[direction]}</strong>
      {hasBounds && <span className="fc-limits">{lowerLpm.toFixed(3)} ~ {upperLpm.toFixed(3)} L/min</span>}
      <p>{explanations[result.reason] ?? result.reason}</p>
      {reveal && <div className="fc-reveal">
        {truths.map((value,i)=>{
          const label = verdict(value,target,direction);
          return <div key={value} data-wrong={direction!=='UNKNOWN' && label!=='일치'}>
            <span>{i===0?'채점 참값':'같은 관측의 다른 참값'}</span>
            <b>{value.toFixed(3)} L/min</b><strong>{label}</strong>
          </div>;
        })}
      </div>}
    </div>
  </section>;
}

export function ConsensusScores({scores,arm}: {scores: Scores; arm?: Arm}) {
  const total = scores.interval3.total;
  return <div className="fc-score">
    <table>
      <thead><tr><th>판별 방식</th><th>정답 · 보류 · 오판 분포</th><th>정답</th><th>보류</th><th>오판</th></tr></thead>
      <tbody>{(Object.keys(methods) as (keyof Scores)[]).map(key=>{
        const row=scores[key];
        const wrong = row.opposite + row.falseInBand + row.falseDeviation;
        return <tr key={key} data-selected={arm===key} aria-current={arm===key ? 'true':undefined}>
          <th scope="row">{methods[key]}</th>
          <td><div className="fc-bar" aria-hidden="true">
            <span style={{width:`${100*row.correct/total}%`}}/>
            <span style={{width:`${100*row.unknown/total}%`}}/>
            <span style={{width:`${100*wrong/total}%`}}/>
          </div></td>
          <td>{row.correct}</td><td>{row.unknown}</td><td data-wrong={wrong>0}>{wrong}</td>
        </tr>;
      })}</tbody>
    </table>
    {arm && <p>선택 방식의 오판 내역 · 반대 방향 {scores[arm].opposite}건 · 거짓 정상 {scores[arm].falseInBand}건 · 거짓 이탈 {scores[arm].falseDeviation}건</p>}
  </div>;
}

export default function FlowConsensus({profiles}: {profiles: Record<string,string>}) {
  const [scenario,setScenario] = useState<Scenario>('latent-reference-bias+load');
  const [arm,setArm] = useState<Arm>('interval3');
  const [reveal,setReveal] = useState(false);
  const [group,setGroup] = useState<'all'|'original'|'case'>('all');
  const scores = group==='case' ? report.cases[scenario] : group==='all' ? report.totals : report.originalTotals;
  return <div className="fc-lab">
    <div className="dl-controls">
      <label>관측 조건<select value={scenario} onChange={event=>{
        setScenario(event.target.value as Scenario);
        setReveal(false);
      }}>
        {[profiles,extra].map((options,i)=><optgroup key={i===0?'original':'extra'} label={i===0?'기존 반례':'추가 반례'}>
          {Object.entries(options).map(([key,label])=><option key={key} value={key}>{label}</option>)}
        </optgroup>)}
      </select></label>
      <fieldset className="dl-switch" aria-label="계기 수와 허용할 최대 고장 수">
        {choices.map(([key,label])=><button key={key} type="button" aria-pressed={arm===key} onClick={()=>setArm(key)}>{label}</button>)}
      </fieldset>
      <button className="fc-disclose" aria-pressed={reveal} type="button" onClick={()=>setReveal(!reveal)}>
        {reveal?<EyeOff size={15} aria-hidden="true"/>:<Eye size={15} aria-hidden="true"/>}
        {reveal?'참값 숨기기':'참값 확인'}
      </button>
    </div>
    <ConsensusDetail sample={report.snapshots[scenario]} arm={arm} reveal={reveal}/>
    <div className="fc-bench">
      <header>
        <h3>방식별 비교 <small>각 {scores.interval3.total.toLocaleString('ko-KR')}개 관측</small></h3>
        <div className="dl-switch">
          {(['all','original','case'] as const).map(key=><button key={key} type="button"
            aria-pressed={group===key} onClick={()=>setGroup(key)}>
            {{all:'전체',original:'기존 11종',case:'선택 조건'}[key]}</button>)}
        </div>
      </header>
      <ConsensusScores scores={scores} arm={arm}/>
    </div>
    <div className="dl-warning"><TriangleAlert size={16} aria-hidden="true"/>
      <p>승격 차단 · 세 계기 방식에는 독립 가상 계기를 추가했습니다. 두 계기가 함께 틀리면 최대 한 고장 가정에서 오판이 발생합니다. 각 조건은 같은 시드를 공유합니다.</p>
    </div>
  </div>;
}
