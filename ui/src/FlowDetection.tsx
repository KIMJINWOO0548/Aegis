import {useState} from 'react';
import report from '../../docs/evidence/equipment-ai-flow-ablation.json';
import './flow-detection.css';

type Condition = keyof typeof report.conditions;
const conditions: Record<Condition, string> = {
  original:'기본 수신', missing:'사건 중 유량 결측', delayed:'수신 지연 · 3초', expired:'수신 만료 · 3.001초',
};
const descriptions: Record<Condition, string> = {
  original:'기록된 수신 시각으로 비교합니다.',
  missing:'이탈 시작 1초 뒤부터 실측 유량이 3초간 없습니다. 사건 자체는 평가에 남깁니다.',
  delayed:'이탈 직후 7개 표본이 3초 뒤 도착합니다. 신호는 유효하지만 조치 기준을 넘길 수 있습니다.',
  expired:'이탈 직후 7개 표본이 유효 시한을 1ms 넘겨 도착합니다. 이후 유효한 입력으로 다시 판단합니다.',
};
const disturbances = {
  clean:'교란 없음', spike:'유량 하강 1초', pulse2:'유량 하강 2초', pulse3:'유량 하강 3초',
  bias:'계기 편향 포함', missing:'결측 포함',
};
const {controls} = report;

function Row({label, left, right}: {label:string; left:string|number; right:string|number}) {
  return <tr><th scope="row">{label}</th><td>{left}</td><td>{right}</td></tr>;
}

function Headers({label}: {label:string}) {
  return <thead><tr><th scope="col">{label}</th><th scope="col">ML 제외</th><th scope="col">ML 포함</th></tr></thead>;
}

function NormalControls() {
  const from = controls.metrics.withoutML;
  const to = controls.metrics.withML;
  return <section className="fd-panel" aria-label="정상 대조군">
    <header><h3>정상 대조군 · 오경보 시작</h3><span>별도 {report.controlSeeds[1] - report.controlSeeds[0] + 1}회</span></header>
    <table aria-label="교란별 오경보 시작 건수">
      <Headers label="운전 조건"/>
      <tbody>{Object.entries(disturbances).map(([kind, label]) => {
        const row = controls.falseStartsByKind[kind as keyof typeof disturbances];
        return <Row key={kind} label={label} left={row.withoutML} right={row.withML}/>;
      })}</tbody>
      <tfoot>
        <Row label="공통 정상 시간당" left={from.commonFalseStartsPerNormalHour.toFixed(2)} right={to.commonFalseStartsPerNormalHour.toFixed(2)}/>
        <Row label="미확인 구간 시작" left={from.unlabeledStarts} right={to.unlabeledStarts}/>
      </tfoot>
    </table>
    <p>두 방식이 함께 판단한 정상 시간은 <b>{controls.commonReadyNormalSeconds.toLocaleString('ko-KR')}초</b>입니다.
      편향·결측 중 시작한 경보는 정상 오경보에서 제외합니다. 수집 조건을 바꿔도 이 대조군은 같습니다.</p>
  </section>;
}

export function DetectionResults({condition}: {condition:Condition}) {
  const {metrics, comparison, changed} = report.conditions[condition];
  const {withoutML:from, withML:to} = metrics;
  return <section className="fd-panel" data-condition={condition} aria-label="같은 사건 감지 결과">
    <header><h3>조치 기준 전 감지</h3><span>같은 사건 {from.events}건</span></header>
    <table aria-label="ML 포함 여부에 따른 감지 결과">
      <Headers label="감지 지표"/>
      <tbody>
        <Row label="사전 감지" left={`${from.timelyEvents}/${from.events}`} right={`${to.timelyEvents}/${to.events}`}/>
        <Row label="지연" left={from.lateEvents} right={to.lateEvents}/>
        <Row label="미탐" left={from.missedEvents} right={to.missedEvents}/>
        <Row label="판단 가능 비율" left={`${(from.readiness*100).toFixed(2)}%`} right={`${(to.readiness*100).toFixed(2)}%`}/>
        <Row label="수신 선행 중앙값" left={`${from.medianTimelyReceivedLeadSeconds.toFixed(3)}초`} right={`${to.medianTimelyReceivedLeadSeconds.toFixed(3)}초`}/>
      </tbody>
    </table>
    <div className="fd-pairs" aria-live="polite">
      <h4>ML 포함 시 <strong>추가 감지 {comparison.gained}건</strong> · 놓친 사건 {comparison.lost}건</h4>
      <p>두 방식 모두 제때 감지한 {comparison.bothTimely}건</p>
      <div className="fd-track" aria-hidden="true">
        <i style={{flex:comparison.earlier}}/><i style={{flex:comparison.equal}}/><i style={{flex:comparison.later}}/>
      </div>
      <div className="fd-legend"><span>{comparison.earlier}건 빨라짐</span>
        <span>{comparison.equal}건 동일</span><span>{comparison.later}건 늦어짐</span></div>
    </div>
    {changed.length > 0 && <details key={condition}>
      <summary>결과가 달라진 {changed.length}건의 수신 선행시간</summary>
      <table aria-label="사건별 수신 선행시간">
        <Headers label="합성 기록"/>
        <tbody>{changed.map(record => <Row key={record.deviceId} label={record.deviceId}
          left={`${record.withoutML[1]}초`} right={`${record.withML[1]}초`}/>)}</tbody>
      </table>
    </details>}
    <p>선행시간은 제때 감지한 사건에서만 계산합니다. 지연이 늘면 비교 대상이 달라지므로 사전 감지 건수와 함께 보세요.</p>
  </section>;
}

export default function FlowDetection() {
  const [condition, setCondition] = useState<Condition>('original');
  return <section className="fd-study" aria-label="학습 모델의 추가 효과">
    <div className="dl-controls">
      <label>수집 조건<select aria-label="감지 비교 수집 조건" value={condition} onChange={event => setCondition(event.currentTarget.value as Condition)}>
        {Object.entries(conditions).map(([key,label]) => <option key={key} value={key}>{label}</option>)}
      </select></label>
      <p>{descriptions[condition]}</p>
      <span>합성 · 1 Hz</span>
    </div>
    <div className="fd-policy">
      <strong>SHADOW 유지</strong>
      <p>지속 초과 또는 연속 두 번의 추세 경보에 ML 예측을 더한 효과를 비교합니다.
        {report.holdReasons.includes('NO_INCREMENTAL_GAIN') && ' 네 조건 모두 사전 감지 건수와 공통 사건의 선행시간 중앙값이 개선되지 않았습니다.'}</p>
    </div>
    <div className="fd-grid"><DetectionResults condition={condition}/><NormalControls/></div>
  </section>;
}
