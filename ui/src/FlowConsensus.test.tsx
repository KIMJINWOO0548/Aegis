import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it} from 'vitest';
import {ConsensusDetail, ConsensusScores} from './FlowConsensus';
import report from '../../docs/evidence/equipment-ai-v4-flow-consensus.json';

describe('metrology assumptions in Diagnosis Lab', () => {
  it('changes decisions with the channel and fault budget while keeping truth separate', () => {
    const sample = report.snapshots['latent-reference-bias+load'];
    const render = (arm: 'interval2'|'interval3'|'interval3Max2') =>
      renderToStaticMarkup(<ConsensusDetail sample={sample} arm={arm} reveal={false}/>);
    expect(render('interval2')).toContain('판단 보류');
    expect(render('interval3')).toContain('하방 이탈');
    expect(render('interval3Max2')).toContain('판단 보류');
    expect(render('interval3')).not.toContain('채점 참값');
  });

  it('shows both possible worlds rather than substituting a single reference answer', () => {
    const sample = report.snapshots['beyond-model-pair'];
    const html = renderToStaticMarkup(<ConsensusDetail sample={sample} arm="interval3" reveal/>);
    expect(html).toContain('채점 참값');
    expect(html).toContain(sample.actualLpm.toFixed(3));
    expect(html).toContain(sample.alternativeActualLpm.toFixed(3));
    expect(html).toContain('반대 방향');
  });

  it('marks disqualified readings without fabricated bounds', () => {
    const sample = report.snapshots['stale-witness'];
    const html = renderToStaticMarkup(<ConsensusDetail sample={sample} arm="interval3" reveal/>);
    expect(html).toContain('판단 보류');
    expect(html).toContain('시각');
    expect(html).not.toContain('NaN');
    expect(html).not.toContain('0.000 ~ 0.000');
  });

  it('reports all errors and abstentions against the chosen denominator', () => {
    for (const totals of [report.originalTotals, report.totals, ...Object.values(report.cases)]) {
      const html = renderToStaticMarkup(<ConsensusScores scores={totals}/>);
      expect(html).toContain('세 계기 중앙값');
      expect(html).toContain('오판');
      for (const result of Object.values(totals)) {
        const wrong = result.opposite + result.falseInBand + result.falseDeviation;
        expect(result.correct + wrong + result.unknown).toBe(result.total);
        expect(html).toContain(`>${wrong}<`);
      }
    }
  });
});
