import {useEffect, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {Activity, ArrowRight, Boxes, Check, ChevronRight, Fingerprint, ListTree, LockKeyhole, Pause, Radio, RotateCcw, ScanLine, ShieldCheck} from 'lucide-react';
import LiveSignalChart from '../src/LiveSignalChart';
import type {Act} from './stageshow/act';
import {Stage} from './stageshow/stage';
import replay from './replay.json';
import './demo.css';

const beats = ['live','alert','packet','review','hex','chain'] as const;
type Beat = typeof beats[number];
type Scene = {beat: Beat};
const opening: Scene = {beat:'live'};
const result: Scene = {beat:'chain'};
const compact = {below:760,width:358,height:628};
const cursor = {at:{wide:{x:110,y:92},compact:{x:76,y:78}},style:'arrow',ripple:true} as const;
const steps: Record<Beat, [string, string]> = {
  live:['모듈 비교','두 모듈의 유량을 비교합니다. 같은 단위로 측정한 합성 신호입니다.'],
  alert:['이상 감지','MOD-02의 유량이 급감했습니다. 두 신호에서 지속 이탈이 감지됐습니다.'],
  packet:['패킷 선택','T599를 고정했습니다. 두 근거가 남아 있어 세부 판단을 보류합니다.'],
  review:['진단 근거','유량계 편차와 공급압 저하가 함께 나타납니다. 물리적 원인은 추가 확인이 필요합니다.'],
  hex:['원본 대조','선택한 HEX 바이트 39는 유량값의 첫 숫자인 ASCII 9와 일치합니다.'],
  chain:['해시 확인','T599가 참조한 해시와 직전 T598의 SHA-256이 일치합니다.'],
};

async function walkthrough(a: Act<Scene>) {
  a.mark('live');
  for (const [beat, target, delay] of [
    ['alert','module',1900], ['packet','packet',2400], ['review','review',2400],
    ['hex','byte',3900], ['chain','chain',2300],
  ] as const) {
    await a.wait(delay);
    await a.click({at:a.layout === 'compact' && target === 'byte' ? 'open-source' : target});
    await a.set({beat});
    a.mark(beat);
  }
}

const {series, records, checks, hz, onset, start, step} = replay;
const current = records[records.length-1];
const previous = records[records.length-2];
const valid = current.previousHash === previous.hash && current.tick === previous.tick + 1;
const bytes = Array.from(current.payload, (byte, address) => ({byte, address}));
const indexOfDigit = current.payload.indexOf('=') + 1;
const toMs = (tick:number) => tick * 1000 / hz;
const observed = series[1].values.map((v,i) => ({id:String(i), t:toMs(start+i*step), v}));
const full = [...observed, {id:'last', t:toMs(current.tick), v:current.value}];
const before = observed.filter(point => point.t < toMs(onset));
const incident = [{startAtUtc:new Date(toMs(onset)).toISOString(), lastAtUtc:new Date(toMs(current.tick)).toISOString()}];
const scoreText = (score:number) => score < 0.001 ? '<0.001' : score.toFixed(3);
const tickLabel = (tick:number) => 'T'+tick;

function Modules({active}: {active:boolean}) {
  return <aside className="modules" aria-label="모듈별 유량">
    <h3><Boxes size={16}/>장비 모듈</h3>
    {series.map(({id,values}, i) => {
      const selected = i === 1;
      const value = active ? selected ? current.value : values[values.length-1] : values[before.length-1];
      return <div key={id} data-module={id} data-selected={selected} data-target={selected ? 'module' : undefined} data-cursor="pointer">
        <div><i data-tone={selected && active ? 'red' : 'green'}/><code>{id}</code></div>
        <div className="module-value"><code>{value.toFixed(3)}</code> L/min</div>
        <span>{selected && active ? '이탈 감지' : '정상 구간'}</span>
      </div>;
    })}
    <div className="module-info">
      <h3>재생 조건</h3>
      <dl>
        <div><dt>프로필</dt><dd>유량·압력</dd></div>
        <div><dt>입력</dt><dd><code>{hz} Hz</code></dd></div>
        <div><dt>시드</dt><dd><code>{replay.seed}</code></dd></div>
      </dl>
    </div>
  </aside>;
}

function Monitor({active, selected}: {active:boolean; selected:boolean}) {
  const rows = active ? records.slice(-5) : records.slice(0,5);
  const latest = rows[rows.length - 1];
  return <div className="signal">
    <section className="trend">
      <header><h3><Activity size={17}/>실측 유량 <code>MOD-02</code></h3>
        <div><strong>{latest.value.toFixed(3)}</strong> L/min</div>
      </header>
      <div className="plot">
        <LiveSignalChart points={active ? full : before} incidents={active ? incident : undefined}
          thresholds={[7.8,10.2]} label="실측 유량" unit="L/min"/>
      </div>
      <div className="axis"><time>00:02.000</time>
        {active && <span>이탈 시작 · {tickLabel(onset)}</span>}<time>{latest.time.slice(3)}</time></div>
    </section>
    <section className="packets">
      <header><h3><ListTree size={16}/>관측 패킷</h3>
        <span>{selected ? '선택 고정' : '발췌'} · <code>{tickLabel(latest.tick)}</code></span></header>
      <table>
        <thead><tr><th>시간 UTC</th><th>틱</th><th>유량 L/min</th><th>위험 점수</th><th>SHA-256</th></tr></thead>
        <tbody>{rows.map(row => <tr key={row.tick} data-picked={row === current && selected}
          data-target={row === current ? 'packet' : undefined} data-cursor="pointer">
          <td>{row.time}</td><td>{tickLabel(row.tick)}</td><td>{row.value.toFixed(3)}</td>
          <td>{scoreText(row.score)}</td><td>{row.hash.slice(0,12)}</td>
        </tr>)}</tbody>
      </table>
    </section>
  </div>;
}

function Diagnosis({beat}:Scene) {
  const selected = beats.indexOf(beat) >= 2;
  const reviewed = beats.indexOf(beat) >= 3;
  const active = beat !== 'live';
  const last = active ? current : records[4];
  return <section className="diagnosis" data-audit={reviewed ? 'MATCH' : 'PENDING'}>
    <header><h3><ScanLine size={17}/>장비 이상 진단</h3><b className="shadow">{replay.mode}</b></header>
    <div className="score-line"><span>5초 뒤 유량 위험 점수</span><code>{scoreText(last.score)}</code></div>
    {selected ? <>
      <div className="decision" data-done={reviewed}>
        <strong>{reviewed ? '유량계 편차 · 공급압 저하' : '판단 보류'}</strong>
        <code>{reviewed ? 4 : 2}/4</code>
      </div>
      <ul>{checks.map((item,i) => <li key={item.id} data-tone={item.present ? 'red' : 'muted'}>
        <span>{item.label}</span>
        {i<2 ? <code>{item.peak.toFixed(3)} {item.unit}</code> : reviewed ? <span><Check size={13}/>지속 이탈 없음</span> : <span>미확인</span>}
      </li>)}</ul>
      {reviewed ? <p className="diagnosis-note"><span data-target="open-source" data-cursor="pointer" className="compact-next">원본 대조 <ArrowRight size={12}/></span>두 잔차 모두 <code>{(checks[0].ticks / hz).toFixed(1)}초</code> 연속 음의 방향으로 이탈</p>
        : <div className="next-read" data-target="review" data-cursor="pointer">나머지 근거 대조 <ArrowRight size={14}/></div>}
    </> : <div className="watch" data-alert={active}>
      <Radio size={26}/><strong>{active ? '지속 이탈 감지' : '모듈 신호 관찰 중'}</strong>
      <p>{active ? 'MOD-02의 유량계와 공급압 기록을 대조하세요.' : '설정값과 유량계 신호를 함께 확인합니다.'}</p>
      <code>{active ? 'T'+replay.detected+' · '+Math.round((replay.detected-onset)*1000/hz)+' ms' : replay.model}</code>
    </div>}
  </section>;
}

function Evidence({beat}:Scene) {
  const chain = beat === 'chain';
  const hex = beat === 'hex';
  const selected = beats.indexOf(beat) >= 2;
  return <section className="evidence">
    <header><h3><Fingerprint size={16}/>원본 증거</h3>
      <div className="evidence-tabs"><span data-on={!chain}>HEX</span><span data-on={chain} data-target="chain" data-cursor="pointer">HASH CHAIN</span></div>
    </header>
    {!selected ? <div className="empty-evidence"><ListTree size={24}/>패킷을 선택하면 원본을 표시합니다.</div> :
      chain ? <div className="chain" data-integrity={valid ? 'VALID' : 'INVALID'}>
        <div className="verified"><ShieldCheck size={16}/>{valid ? 'VALID' : 'INVALID'} <span>직전 패킷 해시 대조</span></div>
        <dl>{[['T599 · 현재',current.hash],['T599 · 이전 참조',current.previousHash],['T598 · 실제', previous.hash]].map(([label,hash]) =>
          <div key={label}><dt>{label}</dt><dd><code title={hash}>{hash.slice(0,16)}…</code></dd></div>)}</dl>
      </div> : <div className="dump">
        <div className="dump-heading"><code>MOD-02 / T599</code><code>{bytes.length} B</code></div>
        {[0,8].map(offset => <div key={offset} className="byte-row">
          <code>{offset.toString().padStart(2,'0')}</code>
          {['hex','ascii'].map(mode => <div key={mode} className={mode}>
            {bytes.slice(offset,offset+8).map(({byte,address}) => {
              const chosen = address === indexOfDigit;
              return <code key={address} data-highlight={hex && chosen} data-target={mode === 'hex' && chosen ? 'byte' : undefined}
                data-cursor="pointer">{mode === 'hex' ? byte.charCodeAt(0).toString(16).toUpperCase() : byte}</code>;
            })}
          </div>)}
        </div>)}
        <p>{hex ? 'HEX 39 ↔ ASCII 9' : '합성 패킷 · 유량 L/min'}</p>
      </div>}
  </section>;
}

function WorkbenchScene({beat, onChange}:Scene & {onChange:(beat:Beat)=>void}) {
  useEffect(() => onChange(beat), [beat,onChange]);
  const index = beats.indexOf(beat);
  return <section className="demo-scene" data-beat={beat} aria-label="합성 장비 신호 재생">
    <header className="topbar">
      <strong><ShieldCheck size={22}/>Aegis Insight</strong>
      <span className="crumb">장비 모니터링 <ChevronRight size={13}/> <code>RIG-01</code></span>
      <span className="read-only"><LockKeyhole size={13}/>읽기 전용</span>
      <span className="replay-status">{index >= 2 ? <Pause size={12}/> : <Radio size={14}/>} 합성 재생</span>
    </header>
    <div className="board">
      <Modules active={index > 0}/>
      <Monitor active={index > 0} selected={index >= 2}/>
      <aside className="inspector"><Diagnosis beat={beat}/><Evidence beat={beat}/></aside>
    </div>
    <footer className="caption" aria-live="polite">
      <code>0{index+1} / 06</code><strong>{steps[beat][0]}</strong><span>{steps[beat][1]}</span>
    </footer>
  </section>;
}

function Demo() {
  const [take,setTake] = useState<{id:number; at?:Beat}>({id:0});
  const [active,setActive] = useState<Beat>('live');
  function jump(at?:Beat) {
    setTake(last => ({id:last.id+1,at}));
  }
  return <main className="demo-page">
    <header className="demo-heading">
      <div><h1>장비 이상 신호 조사</h1><p>합성 유량·압력 기록에서 로컬 AI의 예측과 관측 근거를 대조합니다.</p></div>
      <div className="demo-controls">
        <button type="button" onClick={() => jump()}><RotateCcw size={15}/>다시 재생</button>
        <button type="button" onClick={() => jump('chain')}><ShieldCheck size={16}/>결과 보기</button>
      </div>
    </header>
    <nav className="timeline" aria-label="원하는 단계에서 멈춰 보기">
      {beats.map((beat,i) => <button type="button" key={beat} data-step={beat}
        aria-current={active===beat ? 'step' : undefined} onClick={() => jump(beat)}>
        <code>0{i+1}</code>{steps[beat][0]}
      </button>)}
    </nav>
    <Stage<Scene> key={take.id} className="aegis-stage" width={1120} height={588} compact={compact}
      theme="dark" accent="#38BDF8" initial={opening} poster={take.at ? {beat:take.at} : result}
      script={take.at ? undefined : walkthrough} play="once" cursor={take.at ? undefined : cursor}>
      {state => <WorkbenchScene {...state} onChange={setActive}/>}
    </Stage>
    <footer className="demo-note"><p>단계를 선택하면 해당 장면에 멈춥니다. 점수는 재생 전에 계산한 값이며 실제 장비에 연결하지 않습니다.</p>
      <code>{replay.model}</code></footer>
  </main>;
}

createRoot(document.getElementById('root')!).render(<Demo/>);
