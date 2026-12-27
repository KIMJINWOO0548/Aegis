import {useState} from 'react';
import {Download} from 'lucide-react';
import report from '../../docs/evidence/equipment-ai-v4-flow-checks.json';
import temporal from '../../docs/evidence/equipment-ai-v4-flow-profiles.json';

type ProfileRun = typeof temporal.runs[number];
type CheckId = keyof ProfileRun['findings'];

const guide: Record<CheckId, {next: string; counter: string; followUp: string}> = {
  meter: {
    next: '두 계기의 시각과 단위를 맞춘 뒤 제3의 계측 기록과 대조합니다.',
    counter: '독립 계측이 주계와 일치하면 기준계 편차를 먼저 검토합니다.',
    followUp: '같은 유량대에서 독립 계측과의 차이가 허용 범위에 머무는지 봅니다.',
  },
  supply: {
    next: '같은 시각의 상류 압력 기록과 기준 유량을 대조합니다.',
    counter: '상류 압력이 안정적이면 압력계 편차와 기준 유량의 오류를 검토합니다.',
    followUp: '같은 부하에서 압력 이탈이 사라지고 유량도 안정적인지 봅니다.',
  },
  load: {
    next: '하류 압력 변화 시각을 부하 이력 및 설정값 변경 시각과 대조합니다.',
    counter: '계획된 운전 전환과 일치하면 정상 과도 응답인지 검토합니다.',
    followUp: '같은 운전 단계에서 하류 압력과 유량이 함께 안정적인지 봅니다.',
  },
  valve: {
    next: '기록에 남은 자연 명령 변화와 독립 위치 기록의 시각을 맞춥니다.',
    counter: '독립 위치가 명령을 따라가면 피드백 지연이나 기록 시차를 검토합니다.',
    followUp: '다음 자연 명령 변화에서도 추종 편차가 반복되지 않는지 봅니다.',
  },
};

const choices = {PENDING:'검토 전', SUPPORTED:'근거 지지', CONTRADICTED:'반증 있음', INSUFFICIENT:'자료 부족'};
type Review = keyof typeof choices;

export default function FlowActionReview({record}: {record: ProfileRun}) {
  const [reviews, setReviews] = useState<Partial<Record<CheckId, Review>>>({});
  const run = report.runs.find(r => r.case === record.case && r.seed === record.seed);
  if (!run) return null;
  const items = report.checks.flatMap(check => {
    const id = check.id as CheckId;
    const reading = run.findings[id];
    if (reading.outcome !== 'PRESENT') return [];
    const signal = record.findings[id];
    return [{id, revision:check.revision, label:check.label, unit:check.unit, reading, signal,
      observation:temporal.labels[signal.signature as keyof typeof temporal.labels],
      ...guide[id], review:reviews[id] ?? 'PENDING'}];
  });
  if (!items.length) return null;

  function download() {
    const draft = {
      schema:'aegis-flow-review-1', mode:'SHADOW', source:'SYNTHETIC',
      case:record.case, seed:record.seed, windowSha256:record.windowSha256,
      startTick:temporal.startTick, endTickExclusive:temporal.endTickExclusive, hz:temporal.hz,
      profile:record.match, items, intervention:'UNVERIFIED', recovery:'UNVERIFIED',
    };
    const link = document.createElement('a');
    const blob = new Blob([JSON.stringify(draft, null, 2)], {type:'application/json'});
    link.href = URL.createObjectURL(blob);
    link.download = `aegis-review-${record.case}-${record.seed}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }

  return <details className="fck-review">
    <summary>조치 검토 초안 <b>{items.filter(item => item.review !== 'PENDING').length}/{items.length}</b>
      <span>작업·회복 미확인</span>
    </summary>
    {items.map(item => <section key={item.id} data-review={item.id}>
      <div>
        <h4>{item.observation}</h4>
        <p>잔차 <b>{item.reading.peakValue?.toFixed(3)} {item.unit}</b> · 허용 <b>±{item.reading.bound?.toFixed(3)}</b></p>
      </div>
      <dl>
        <dt>다음 점검</dt><dd>{item.next}</dd>
        <dt>반증 조건</dt><dd>{item.counter}</dd>
        <dt>회복 확인</dt><dd>{item.followUp}</dd>
      </dl>
      <select aria-label={`${item.label} 검토 의견`} value={item.review}
        onChange={e => setReviews({...reviews, [item.id]:e.currentTarget.value as Review})}>
        {Object.entries(choices).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
    </section>)}
    <div className="fck-handoff">
      <p>합성 기록에 대한 의견입니다. 되돌리거나 기록을 바꾸면 의견이 지워집니다.</p>
      <button type="button" onClick={download}><Download size={15} aria-hidden="true"/>초안 저장 · JSON</button>
    </div>
  </details>;
}
