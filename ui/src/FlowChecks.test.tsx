import {renderToStaticMarkup} from 'react-dom/server';
import {describe, expect, it} from 'vitest';
import report from '../../docs/evidence/equipment-ai-v4-flow-checks.json';
import profiles from '../../docs/evidence/equipment-ai-v4-flow-profiles.json';
import FlowChecks, {History, replayChecks, reviewProfiles} from './FlowChecks';

function sample(name = 'valve-lag') {
  const run = report.runs.find(row => row.case === name && row.seed === 1701);
  if (!run) throw Error(`Missing check replay ${name}`);
  return run;
}

describe('incident review handoff', () => {
  it('keeps all observed deviations in the same run and withholds normal and undecided records', () => {
    let drafts = 0, compound = 0;
    for (const record of profiles.runs) {
      const run = report.runs.find(r => r.case === record.case && r.seed === record.seed)!;
      const {rows, auditState} = replayChecks(run, [{kind:'review'}]);
      const html = renderToStaticMarkup(<History rows={rows} scenario={run.case} seed={run.seed} auditState={auditState}/>);
      if (!record.match || record.match === 'NONE') {
        expect(html).not.toContain('class="fck-review"');
        continue;
      }
      const ids = rows.filter(row => row.finding?.outcome === 'PRESENT').map(row => row.id);
      expect(html).toContain('class="fck-review"');
      expect(html).toContain('회복 미확인');
      expect([...html.matchAll(/data-review="(\w+)"/g)].map(match => match[1])).toEqual(ids);
      expect(html.match(/<select /g)).toHaveLength(ids.length);
      drafts++;
      if (ids.length > 1) compound++;
    }
    expect([profiles.runs.length, drafts, compound]).toEqual([51, 32, 9]);
  });

  it('blocks partial, conflicting, skipped, duplicate and cross-run evidence', () => {
    const run = sample('pressure-and-sensor');
    const {rows} = replayChecks(run, [{kind:'review'}]);
    function view(items = rows, audit = 'CONSISTENT', seed = run.seed) {
      return renderToStaticMarkup(<History rows={items} scenario={run.case} seed={seed} auditState={audit}/>);
    }
    expect(view()).toContain('class="fck-review"');
    expect(view(rows.slice(0, 2))).not.toContain('class="fck-review"');
    expect(view(rows, 'CONFLICT')).not.toContain('class="fck-review"');
    expect(view(rows, 'INCOMPLETE')).not.toContain('class="fck-review"');
    expect(view([...rows.slice(0, 3), rows[2]])).not.toContain('class="fck-review"');
    expect(view([{...rows[0], finding:undefined}, ...rows.slice(1)])).not.toContain('class="fck-review"');
    expect(view(rows, 'CONSISTENT', 2897)).not.toContain('class="fck-review"');
  });
});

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
    expect(html).not.toContain('data-signature=');
    expect(html).not.toContain('class="fck-profiles"');
    expect(html).toContain('세부 현상 일치');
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

describe('temporal evidence in manually opened records', () => {
  const run = sample('pressure-and-sensor');
  const steps = [{kind:'read', id:'meter'}, {kind:'read', id:'supply'}] as const;

  it('does not disclose automatic checks or treat a binary match as a final hypothesis', () => {
    const {rows, auditState} = replayChecks(run, [...steps]);
    expect(auditState).toBe('CONSISTENT');
    const html = renderToStaticMarkup(<History rows={rows} scenario={run.case} seed={run.seed} auditState={auditState}/>);
    expect(html).toContain('data-status="PENDING"');
    expect(html.match(/data-signature=/g)).toHaveLength(2);
    expect(html).not.toContain('data-check="load"');
    expect(html).not.toContain('data-check="valve"');
    expect(html).toContain('양/음 최장 연속 초과');
    expect(html).toContain('끝−처음');
  });

  it('does not access skipped, hidden or unavailable readings', () => {
    const {rows} = replayChecks(run, [{kind:'skip', id:'meter'}]);
    const findings = {get meter(): never { throw Error('unopened result'); }};
    expect(reviewProfiles(rows, findings, 'PENDING').known).toBe(0);
    const html = renderToStaticMarkup(<History rows={rows} scenario={run.case} seed={run.seed} auditState="PENDING"/>);
    expect(html).not.toContain('data-signature=');
    expect(html).not.toContain('class="fck-profiles"');
  });

  it('uses each matching case and seed and never substitutes a different run', () => {
    for (const record of profiles.runs) {
      const binary = report.runs.find(r => r.case === record.case && r.seed === record.seed)!;
      const {rows, auditState} = replayChecks(binary, [{kind:'review'}]);
      const review = reviewProfiles(rows, record.findings, auditState);
      expect(review.status === 'MATCH' ? review.profiles[0].id : null).toBe(record.match);
      const html = renderToStaticMarkup(<History rows={rows} scenario={record.case} seed={record.seed} auditState={auditState}/>);
      for (const {id} of rows) {
        const reading = record.findings[id as keyof typeof record.findings];
        expect(html).toContain(`data-signature="${reading.signature}"`);
        if (reading.signature !== 'UNKNOWN') {
          expect(html).toContain((reading.positiveTicks / profiles.hz).toFixed(2));
          expect(html).toContain((reading.negativeTicks / profiles.hz).toFixed(2));
        }
      }
      expect(html).not.toMatch(/NaN|Infinity|undefined/);
    }
    const {rows, auditState} = replayChecks(run, [...steps]);
    const html = renderToStaticMarkup(<History rows={rows} scenario={run.case} seed={-1} auditState={auditState}/>);
    expect(html).toContain('시계열 기록 없음');
    expect(html).not.toContain('data-status="MATCH"');
  });

  it('includes negative checks and withholds a verdict if a signature is unknown or conflicts', () => {
    const {rows} = replayChecks(run, [{kind:'review'}]);
    const record = profiles.runs.find(r => r.case === run.case && r.seed === run.seed)!;
    const full = reviewProfiles(rows, record.findings, 'CONSISTENT');
    expect(full.known).toBe(4);
    expect(full.status).toBe('MATCH');
    const uncertain = {...record.findings, load:{...record.findings.load, signature:'UNKNOWN'}};
    const partial = reviewProfiles(rows, uncertain, 'CONSISTENT');
    expect(partial.known).toBe(3);
    expect(partial.status).toBe('PENDING');
    expect(partial.profiles).toEqual(expect.arrayContaining(full.profiles));
    expect(reviewProfiles(rows, record.findings, 'CONFLICT').status).toBe('CONFLICT');
    const inconsistent = {...record.findings, meter:{...record.findings.meter, signature:'ABSENT'}};
    expect(reviewProfiles(rows, inconsistent, 'CONSISTENT').status).toBe('CONFLICT');
  });
});
