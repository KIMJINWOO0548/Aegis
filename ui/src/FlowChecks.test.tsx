import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it} from 'vitest';
import report from '../../docs/evidence/equipment-ai-v4-flow-checks.json';
import FlowChecks, {replayChecks} from './FlowChecks';

function sample(name = 'valve-lag') {
  const run = report.runs.find(row => row.case === name && row.seed === 1701);
  if (!run) throw Error(`Missing check replay ${name}`);
  return run;
}

describe('read-only check sequence', () => {
  it('reproduces every Python recommendation, stop and audit on the recorded runs', () => {
    for (const run of report.runs) {
      const steps: {kind: 'read'; id: string}[] = [];
      for (const id of run.adaptive.opened) {
        expect(replayChecks(run, steps).node.choices[0]?.id).toBe(id);
        steps.push({kind: 'read', id});
      }
      const result = replayChecks(run, steps);
      expect(result.node.choices).toHaveLength(0);
      expect(result.key).toBe(run.adaptive.key);
      expect(result.auditedKey).toBe(run.adaptive.audited);
      expect(result.auditState === 'CONSISTENT').toBe(run.adaptive.verdict !== 'UNRESOLVED');
    }
  });

  it('shows the proposed split and alternatives without disclosing the replay result', () => {
    const html = renderToStaticMarkup(<FlowChecks scenario="valve-lag" seed={1701}/>);
    expect(html).toContain('data-key="----"');
    expect(html).toContain('기록 확인');
    expect(html).toContain('응답 없음');
    expect(html).toContain('공통 기준계');
    expect(html).not.toContain('data-result=');
    const choices = replayChecks(sample(), []).node.choices;
    expect(choices.length).toBeGreaterThan(1);
    for (const choice of choices) expect(html).toContain(`data-check="${choice.id}"`);
  });

  it('never offers initially unobservable checks or fabricated zeroes', () => {
    const html = renderToStaticMarkup(<FlowChecks scenario="sensor-missing" seed={1701}/>);
    expect(html).toContain('data-key="????"');
    expect(html).toContain('판단 보류');
    expect(html).not.toContain('기록 확인');
    expect(html).not.toContain('나머지 근거 대조');
    expect(html).not.toContain('data-check=');
    expect(replayChecks(sample('sensor-missing'), [{kind:'review'}]).rows).toHaveLength(0);
  });

  it('retains every possible pattern on no response and does not reveal skipped evidence', () => {
    const run = sample();
    const {node} = replayChecks(run, []);
    const id = node.choices[0].id;
    const skipped = replayChecks(run, [{kind:'skip', id}]);
    expect(skipped.key[report.order.indexOf(id)]).toBe('?');
    expect(skipped.node.candidates).toEqual(node.candidates);
    expect(skipped.rows[0].finding).toBeUndefined();
    expect(skipped.node.choices.some(item => item.id === id)).toBe(false);
    expect(replayChecks(run, []).key).toBe(run.initialKey);
  });

  it('uses the selected alternative and its recorded split, then verifies only unopened evidence', () => {
    const run = sample();
    const {node} = replayChecks(run, []);
    const option = node.choices[1];
    const after = replayChecks(run, [{kind:'read', id: option.id}]);
    const result = after.rows[0].finding!;
    expect(after.node.candidates).toHaveLength(result.outcome === 'PRESENT' ? option.present : option.absent);
    expect(after.rows[0].id).toBe(option.id);
    expect(result.tick).not.toBeNull();
    const skipped = node.choices[0].id;
    const reviewed = replayChecks(run, [{kind:'skip', id: skipped}, {kind:'review'}]);
    expect(reviewed.key).not.toContain('-');
    expect(reviewed.rows).toHaveLength(report.order.length);
    expect(reviewed.key[report.order.indexOf(skipped)]).toBe('?');
    expect(reviewed.rows.filter(row => row.id === skipped)).toHaveLength(1);
  });

  it('checks every unopened result on a provisional match and vetoes novel combinations', () => {
    const run = sample();
    const steps = [{kind:'read',id:'valve'},{kind:'read',id:'load'}] as const;
    const path = replayChecks(run, [...steps]);
    expect(path.key).toBe('--11');
    expect(path.auditedKey).toBe('0011');
    expect(path.rows).toHaveLength(2);
    const conflict = {...run, findings:{...run.findings,meter:{...run.findings.meter, outcome:'PRESENT'}}};
    expect(replayChecks(conflict, [...steps]).auditState).toBe('CONFLICT');
    const skipped = replayChecks(conflict, [{kind:'skip',id:'meter'},...steps]);
    expect(skipped.auditedKey).toBe('?011');
    expect(skipped.auditState).toBe('INCOMPLETE');
    expect(replayChecks(run, []).auditState).toBe('PENDING');
  });

  it('distinguishes closed pattern sets from contradictory observations', () => {
    const readout = replayChecks(sample(), [{kind:'review'}]);
    expect(readout.node.state).toBe('MATCH');
    expect(readout.node.candidates).toHaveLength(1);
    expect(readout.rows.map(row => row.id)).toEqual(report.order);
    const run = sample();
    const present = {...run.findings.meter, outcome:'PRESENT'};
    const conflict = {...run, findings:Object.fromEntries(report.order.map(id => [id, present]))};
    expect(replayChecks(conflict, [{kind:'review'}]).node.state).toBe('CONFLICT');
    const partial = replayChecks(conflict, [{kind:'read',id:'meter'},{kind:'skip',id:'supply'}]);
    expect(partial.key).toBe('1?--');
    expect(partial.auditState).toBe('CONFLICT');
  });

  it('avoids substituting evidence from another run', () => {
    const html = renderToStaticMarkup(<FlowChecks scenario="unknown" seed={-1}/>);
    expect(html).toContain('점검 기록이 없습니다');
    expect(html).not.toContain('data-result=');
  });
});
