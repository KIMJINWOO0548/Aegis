import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it} from 'vitest';
import DiagnosisLab, {RunEvidence, StressComparison} from './DiagnosisLab';
import report from '../../docs/evidence/equipment-ai-v4-residuals.json';

describe('offline equipment diagnosis', () => {
  it('opens with a labeled synthetic composite event and separate onset times', () => {
    const html = renderToStaticMarkup(<DiagnosisLab/>);
    expect(html).toContain('장비 진단 실험실</h2>');
    expect(html).toContain('유량·압력 합성 시험');
    expect(html).toContain('읽기 전용 재생');
    expect(html).toContain('SHADOW');
    expect(html).toContain('시험 시나리오');
    expect(html).toContain('83 ms');
    expect(html).toContain('167 ms');
    expect(html).toContain('밸브 추종');
    expect(html).toContain('하류 부하');
    expect(html).toContain('계측 시점 선택');
    expect(html).toContain('기준계');
    expect(html).toContain('10 Hz');
    expect(html).not.toContain('NaN');
  });

  it('keeps missing and unexcited runs distinct from normal', () => {
    function render(name: string) {
      const run = report.runs.find(row => row.case === name);
      if (!run) throw Error(`Missing simulation ${name}`);
      return renderToStaticMarkup(<RunEvidence run={run}/>);
    }
    expect(render('sensor-missing')).toContain('계측 누락');
    expect(render('valve-lag-unexcited')).toContain('명령 변화 부족');
    expect(render('normal-steady')).toContain('지속 이탈 없음');
    expect(render('sensor-missing')).not.toContain('지속 이탈 없음');
  });

  it('publishes failed counterexamples with denominator and abstention cost', () => {
    const html = renderToStaticMarkup(<StressComparison/>);
    for (const text of ['기준계 단독', '판단 보류', '반대 방향', '승격 차단', '기준계 편향 + 부하 변화']) {
      expect(html).toContain(text);
    }
  });
});
