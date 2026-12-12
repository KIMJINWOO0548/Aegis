import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it} from 'vitest';
import report from '../../docs/evidence/equipment-ai-v4-flow-recovery.json';
import FlowRecovery, {RecoveryEvidence} from './FlowRecovery';

function render(name: string) {
  const run = report.runs.find(row => row.case === name);
  if (!run) throw Error(`Missing recovery case ${name}`);
  return renderToStaticMarkup(<RecoveryEvidence run={run}/>);
}

describe('synthetic recovery evidence', () => {
  it('shows independent recurrence in an extra cycle despite three selected cycles', () => {
    const html = renderToStaticMarkup(<FlowRecovery/>);
    expect(html).toContain('aria-label="회복 검증 사례"');
    expect(html).toContain('data-state="RECURRENT"');
    expect(html).toContain('재발 확인');
    expect(html).toContain('조치 후 21분');
    expect(html).toContain('관찰 30분 / 30분');
    expect(html).toContain('data-role="EXTRA"');
    expect(html.match(/data-role="SELECTED"/g)).toHaveLength(3);
    expect(html).toContain('잘못된 종결');
  });

  it('keeps a poor first cycle selected instead of substituting a healthy fourth', () => {
    const html = render('poor-first');
    expect(html).toContain('판단 보류');
    expect(html).toContain('품질 미달');
    expect(html).toContain('data-role="EXTRA"');
    expect(html).toContain('대체하지 않습니다');
  });

  it('separates missing context, incomplete verification and confirmed recurrence', () => {
    expect(render('no-load')).toContain('data-role="EXCLUDED"');
    expect(render('neighbor-impact')).toContain('이웃 모듈');
    expect(render('gap')).toContain('신호 단절');
    expect(render('recurring-partial')).toContain('재발 확인');
    expect(render('verified')).toContain('회복 확인');
  });

  it('renders every reported window and surfaces unmapped reasons', () => {
    for (const run of report.runs) {
      const html = renderToStaticMarkup(<RecoveryEvidence run={run}/>);
      expect(html.match(/data-role="/g) ?? []).toHaveLength(run.windows.length);
      expect(html).not.toMatch(/NaN|Infinity|undefined/);
      expect(html).not.toContain('알 수 없는 사유');
    }
  });
});
