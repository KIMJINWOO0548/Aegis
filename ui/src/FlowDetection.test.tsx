import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it} from 'vitest';
import report from '../../docs/evidence/equipment-ai-flow-ablation.json';
import FlowDetection, {DetectionResults} from './FlowDetection';

describe('synthetic same-input model comparison', () => {
  it('separates the model contribution from confirmed trend and labels the independent controls', () => {
    const html = renderToStaticMarkup(<FlowDetection/>);
    expect(html).toContain('지속 초과');
    expect(html).toContain('SHADOW 유지');
    expect(html).toContain('정상 대조군');
    expect(html).toContain('2,700');
    expect(html).toContain('13.33');
    expect(html).not.toContain('LAB-PAIR-');
    expect(html).not.toContain('NaN');
  });

  it.each(['original','missing','delayed','expired'] as const)('shows paired evidence for %s', condition => {
    const html = renderToStaticMarkup(<DetectionResults condition={condition}/>);
    const run = report.conditions[condition];
    expect(html).toContain(`data-condition="${condition}"`);
    expect(html).toContain(`${run.metrics.withML.timelyEvents}/72`);
    expect(html).toContain(`${(run.metrics.withoutML.readiness * 100).toFixed(2)}%`);
    expect(html).toContain(`${run.comparison.earlier}건 빨라짐`);
    expect(html).toContain('추가 감지 0건');
    expect(html).not.toContain('NaN');
    if (condition === 'expired') {
      expect(html).toContain('LAB-PAIR-4249');
      expect(html).toContain('4.943');
      expect(html).toContain('3.936');
    } else {
      expect(html).not.toContain('LAB-PAIR-');
    }
  });
});
