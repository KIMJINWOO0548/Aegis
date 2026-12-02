import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {Activity, AudioLines, Fingerprint, ListTree, Pause, Play, Radio, RotateCcw, ShieldCheck} from 'lucide-react';
import LiveSignalChart from '../src/LiveSignalChart';
import type {Point} from '../src/data';
import type {Act} from './stageshow/act';
import {Stage} from './stageshow/stage';
import './demo.css';

const beats = ['live','alert','paused','packet','hex','chain'] as const;
type Beat = typeof beats[number];
type Scene = {beat: Beat};
const opening: Scene = {beat:'live'};
const result: Scene = {beat:'chain'};
const compact = {below:720,width:358,height:624};
const cursor = {at:{wide:{x:970,y:60},compact:{x:335,y:52}},style:'arrow',ripple:true} as const;
const captions: Record<Beat,string> = {
  live:'공급 압력의 실시간 추세를 확인합니다.',
  alert:'압력이 임계치를 넘으면서 이상 패킷이 들어옵니다.',
  paused:'스트림을 일시정지해 조사할 화면을 고정합니다.',
  packet:'이상 패킷을 선택해 우측에서 원본 증거를 엽니다.',
  hex:'HEX 바이트를 선택하면 해당 ASCII 문자가 함께 강조됩니다.',
  chain:'이전 해시와 선행 패킷 해시가 일치하면 VALID로 표시합니다.',
};

async function walkthrough(a: Act<Scene>) {
  a.mark('live');
  await a.wait(1900);
  await a.set({beat:'alert'});
  a.mark('alert');
  await a.wait(1050);
  await a.click({at:'pause'});
  await a.set({beat:'paused'});
  a.mark('pause');
  await a.wait(850);
  await a.click({at:'packet', x:.53, y:.5});
  await a.set({beat:'packet'});
  a.mark('packet');
  await a.wait(1100);
  await a.click({at:'byte'});
  await a.set({beat:'hex'});
  a.mark('hex');
  await a.wait(1500);
  await a.click({at:'chain'});
  await a.set({beat:'chain'});
  a.mark('chain');
  await a.wait(2800);
}

const origin = Date.UTC(2026,11,2,9,27);
const pressure = [118.2,118.5,118.9,119.4,119.6,119.2,118.5,117.8,117.3,117.6,118.1,118.8,119.1,118.8,118.5,118.4];
const series = [...pressure,121.1,132.7,138.4,132.1,125.3,122.5].map<Point>((v,i) => ({
  id:String(i),t:origin+i*1000,v,
}));
const activePoints = series.slice(0,pressure.length);
const incident = [{startAtUtc:new Date(series[17].t).toISOString(),lastAtUtc:new Date(series[20].t).toISOString()}];
const thresholds = [110,125] as const;
const records = [
  {time:'09:27:11',id:'04215',risk:'0.14',hash:'4f30e17395b4'},
  {time:'09:27:13',id:'04216',risk:'0.12',hash:'910e86b6bd20'},
  {time:'09:27:15',id:'04217',risk:'0.16',hash:'119759e9da31'},
  {time:'09:27:18',id:'04218',risk:'0.86',hash:'e479bf5cbc73'},
] as const;
// SHA-256 of the scripted packet and of the preceding fixture record.
const payload = 'AEGIS|KPA=138.4';
const currentHash = 'e479bf5cbc7383dbe8f4ea0a97a6f77fa319a97bf1855344e99b0960b65aa1fe';
const previousHash = '119759e9da3177ac3dddc90f98b79e25a69ea5675e6965a2b433455f2f7b5d5c';
const hexByte = (byte:string) => byte.charCodeAt(0).toString(16).toUpperCase().padStart(2,'0');

function PacketList({alert, selected}: {alert:boolean;selected:boolean}) {
  return <section className="scene-packets" aria-label="Raw packets">
    <div className="scene-section-title"><ListTree size={15}/>RAW PACKETS <span className="scene-mono">{alert ? 4 : 3} records</span></div>
    <div className="scene-table" role="table" aria-label="패킷 목록">
      <div className="scene-row scene-row-heading" role="row">
        <span role="columnheader">Time · UTC</span><span role="columnheader">Sequence</span>
        <span role="columnheader">Risk</span><span role="columnheader">Status</span><span role="columnheader">SHA-256</span>
      </div>
      {records.map((record,i) => {
        const anomaly = i === records.length-1;
        return <div key={record.id} className="scene-row scene-packet" role="row"
          data-target={anomaly ? 'packet' : undefined} data-cursor={anomaly ? 'pointer' : undefined}
          data-visible={!anomaly || alert} aria-hidden={anomaly && !alert} data-selected={anomaly && selected} data-anomaly={anomaly}>
          <time className="scene-mono" role="cell">{record.time}</time><code role="cell">{record.id}</code>
          <span className="scene-risk" role="cell"><i/><code>{record.risk}</code></span>
          <span role="cell"><span className="scene-badge" data-tone={anomaly ? 'danger' : 'good'}>{anomaly ? 'ANOMALY' : 'GOOD'}</span></span>
          <code role="cell">{record.hash}</code>
        </div>;
      })}
    </div>
  </section>;
}

function Evidence({selected, hex, chain}: {selected:boolean;hex:boolean;chain:boolean}) {
  return <aside className="scene-inspector" aria-label="Raw evidence and integrity">
    <div className="scene-section-title"><Fingerprint size={15}/>Raw Evidence &amp; Integrity</div>
    <div className="scene-evidence-tabs">
      <span data-active={!chain}>HEX DUMP</span><span data-target="chain" data-cursor="pointer" data-active={chain}>HASH CHAIN</span>
    </div>
    <div className="scene-evidence-content">
      <div className="scene-evidence-layer scene-evidence-empty" data-on={!selected}>
        <ListTree size={26}/><p>이상 패킷을 선택해 원본을 확인하세요.</p>
      </div>
      <div className="scene-evidence-layer" data-on={selected && !chain} aria-hidden={!selected || chain}>
        <div className="scene-evidence-meta"><span>Source packet</span><code>{payload.length} B</code></div>
        <div className="scene-dump scene-mono">
          <div className="scene-byte-row scene-byte-label"><span>OFFSET</span><span>HEX</span><span>ASCII</span></div>
          {[0,8].map(offset => <div className="scene-byte-row" key={offset}>
            <code>{offset.toString().padStart(4,'0')}</code>
            <div className="scene-bytes">{Array.from(payload.slice(offset,offset+8),(byte,i) =>
              <span key={i} data-target={offset+i === 10 ? 'byte' : undefined}
                data-cursor={offset+i === 10 ? 'pointer' : undefined}
                data-highlight={hex && offset+i === 10}>{hexByte(byte)}</span>)}</div>
            <div className="scene-ascii">{Array.from(payload.slice(offset,offset+8),(byte,i) =>
              <span key={i} data-highlight={hex && offset+i === 10}>{byte}</span>)}</div>
          </div>)}
        </div>
        <p className="scene-evidence-note">패킷 <code>04218</code> · 공급 압력</p>
      </div>
      <div className="scene-evidence-layer" data-on={chain} aria-hidden={!chain}>
        <div className="scene-evidence-meta"><span>절차 확인</span><span className="scene-badge" data-tone="good">VALID</span></div>
        <ol className="scene-chain">
          <li><span>Current Hash</span><code title={currentHash}>{currentHash.slice(0,20)}…</code></li>
          <li><span>Prev Hash</span><code title={previousHash}>{previousHash.slice(0,20)}…</code></li>
          <li><span>Preceding Packet Hash</span><code title={previousHash}>{previousHash.slice(0,20)}…</code></li>
        </ol>
      </div>
    </div>
    <div className="scene-diagnosis">
      <div className="scene-section-title"><Activity size={15}/>Signal Review</div>
      <p>공급 압력 상한 <code>125 kPa</code></p>
      <span className="scene-badge" data-tone={selected ? 'danger' : 'normal'}>{selected ? 'THRESHOLD EXCEEDED' : 'MONITORING'}</span>
    </div>
  </aside>;
}

function WorkbenchScene({beat}:Scene) {
  const index = beats.indexOf(beat);
  const alert = index >= 1;
  const paused = index >= 2;
  const selected = index >= 3;
  return <div className="demo-workbench" data-beat={beat}>
    <header className="scene-topbar">
      <div className="scene-brand"><ShieldCheck size={21}/>Aegis Insight</div>
      <span className="scene-breadcrumb">Workspace / Live Signals</span>
      <span className="scene-stream" data-target="pause" data-cursor="pointer" data-paused={paused}>
        {paused ? <Play size={13}/> : <Pause size={13}/>}<span>{paused ? 'Paused' : 'Live'}</span>
      </span>
    </header>
    <div className="scene-body">
      <aside className="scene-side" aria-label="센서 채널">
        <div className="scene-section-title"><Radio size={14}/>SignalR</div>
        <div className="scene-connection"><i/>Connected</div>
        <div className="scene-side-label">Sensor channels</div>
        <div className="scene-channel" data-current="true"><i/>공급 압력</div>
        <div className="scene-channel"><i/>실측 유량</div>
        <div className="scene-channel"><i/>모터 전류</div>
      </aside>
      <div className="scene-main">
        <section className="scene-trend" aria-label="Signal Monitor">
          <div className="scene-trend-heading">
            <div><div className="scene-section-title"><AudioLines size={16}/>Signal Monitor</div><span>공급 압력</span></div>
            <div className="scene-reading"><code>{alert ? '138.4' : '118.4'}</code> <span>kPa</span></div>
          </div>
          <div className="scene-chart">
            <LiveSignalChart points={alert ? series : activePoints} incidents={alert ? incident : undefined}
              thresholds={thresholds} label="공급 압력" unit="kPa"/>
          </div>
          <div className="scene-axis scene-mono"><time>09:27:00</time><time>09:27:{alert ? '21' : '15'} UTC</time></div>
        </section>
        <PacketList alert={alert} selected={selected}/>
      </div>
      <Evidence selected={selected} hex={beat === 'hex'} chain={beat === 'chain'}/>
    </div>
    <footer className="scene-footer"><i/><span>ASP.NET Core</span><span>RingBuffer <code>{alert ? '4' : '3'}/120</code></span></footer>
    <span className="demo-sr-only">{captions[beat]}</span>
  </div>;
}

function Demo() {
  const [take,setTake] = useState({id:0,result:false});
  return <main className="demo-page">
    <header className="demo-heading">
      <div><h1>Aegis Insight 데모</h1><p>합성 데이터로 공급 압력 이상을 조사하고 원본 패킷의 무결성을 확인합니다.</p></div>
      <div className="demo-controls" aria-label="데모 재생">
        <button type="button" onClick={() => setTake(t => ({id:t.id+1,result:false}))}><RotateCcw size={15}/>다시 재생</button>
        <button type="button" onClick={() => setTake(t => ({id:t.id+1,result:true}))}><Fingerprint size={15}/>결과 보기</button>
      </div>
    </header>
    <Stage<Scene> key={take.id} className="aegis-stage" width={1040} height={520} compact={compact}
      theme="dark" accent="#38BDF8" initial={opening} poster={result} script={take.result ? undefined : walkthrough}
      play="once" cursor={take.result ? undefined : cursor}>
      {state => <WorkbenchScene {...state}/>}
    </Stage>
  </main>;
}

createRoot(document.getElementById('root')!).render(<Demo/>);
