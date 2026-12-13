import {lazy, memo, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent} from 'react';
import {
  Activity, Archive, ArrowRight, AudioLines, BrainCircuit, ChevronRight, CircleHelp, Command,
  Cpu, Download, Gauge, Hash, ListTree, LockKeyhole, Menu, Pause, Play, Radio, RefreshCw,
  FlaskConical, Search, Server, Settings2, ShieldCheck, TriangleAlert,
} from 'lucide-react';
import {Button} from '@/components/ui/button';
import {Card} from '@/components/ui/card';
import {Input} from '@/components/ui/input';
import {useDashboard} from './use-dashboard';
import {currentEquipmentDiagnosis, formatValue, fresh, isCurrent, signalLabels, tagState, type Device, type Observation, type Point, type Snapshot} from './data';
import LiveSignalChart from './LiveSignalChart';
import WorkbenchInspector from './WorkbenchInspector';
import StoredHistory from './StoredHistory';
import Incidents, {type IncidentArchiveTarget} from './Incidents';
import AnalysisProfile from './AnalysisProfile';
import LocalDiagnostics from './LocalDiagnostics';
import {exportPacket, extendPacketWindow, matchesPacket, PACKET_CAPACITY, packetBytes, packetDigest, type PacketRow} from './workbench-data';
import './instrument-shell.css';
import './workbench.css';

const SignalChart = lazy(() => import('./SignalChart'));
const DiagnosisLab = lazy(() => import('./DiagnosisLab'));
const views = {
  signals: {label: 'Live Signals', icon: AudioLines},
  archive: {label: 'Archive', icon: Archive},
  incidents: {label: 'Incidents', icon: TriangleAlert},
  investigate: {label: 'Signal Review', icon: ListTree},
  lab: {label: 'Diagnosis Lab', icon: FlaskConical},
  analysis: {label: 'Analysis Settings', icon: Settings2},
  diagnostics: {label: 'Local Diagnostics', icon: CircleHelp},
};
type View = keyof typeof views;
const emptyPackets: readonly PacketRow[] = [];
const emptyPoints: Point[] = [];
const packetRowHeight = 36;
const packetOverscan = 4;
const formatRatio = (value?: number) => value === undefined ? '—' : `${(100 * value).toFixed(1)}%`;
const utcClock = (stamp: string) => stamp.slice(11, 23);

function Unlock({unlock,recheckSession,sessionUnavailable,error,checking}:{
  unlock:(token:string)=>Promise<void>;recheckSession:()=>Promise<void>;sessionUnavailable:boolean;error:string|null;checking:boolean;
}) {
  const [token,setToken] = useState('');
  const [failure,setFailure] = useState<string|null>(null);
  const [pending,setPending] = useState(false);
  async function submit(e:FormEvent) {
    e.preventDefault();setPending(true);setFailure(null);
    try { await unlock(token); }
    catch { setFailure('접속하지 못했습니다. 게이트웨이와 로컬 토큰을 확인하세요.'); }
    finally { setToken('');setPending(false); }
  }
  function retry() { setFailure(null);void recheckSession(); }
  return <main className="unlock"><Card className="unlock-card"><div className="brand"><ShieldCheck size={31}/>AEGIS</div>
    <div><h1 className="text-xl font-semibold">로컬 대시보드 접속</h1><p className="mt-3">설비 원본을 읽기 전용으로 확인합니다. 게이트웨이의 로컬 접속 토큰을 입력하세요.</p></div>
    <form onSubmit={submit} aria-busy={checking||pending}>
      <label htmlFor="local-token">로컬 접속 토큰</label><Input id="local-token" type="password" autoComplete="off" value={token} onChange={e=>setToken(e.target.value)} required disabled={checking||pending} aria-describedby="unlock-error"/>
      <Button type="submit" disabled={checking||pending||!token}>{checking?'게이트웨이 확인 중…':pending?'접속 확인 중…':'대시보드 열기'}<ArrowRight data-icon="inline-end"/></Button>
      <p id="unlock-error" role="status" className="error-text">{checking?'로컬 게이트웨이를 확인하고 있습니다.':failure??error}</p>
      {sessionUnavailable&&<Button type="button" variant="outline" onClick={retry} disabled={checking||pending}>{checking?'다시 확인 중…':'게이트웨이 다시 확인'}<RefreshCw data-icon="inline-end"/></Button>}
    </form>
    <p><LockKeyhole size={12} className="inline mr-1"/>토큰은 URL 또는 브라우저 저장소에 보관하지 않습니다.</p>
  </Card></main>;
}

function usePacketHashes(rows: readonly PacketRow[], selected: PacketRow | undefined) {
  const [digests, setDigests] = useState<ReadonlyMap<PacketRow, string|null>>(() => new Map());
  useEffect(() => {
    let current = true;
    const candidates = rows.filter(row => row !== selected && !row.observation.packet?.sha256);
    if (selected) candidates.push(selected);
    if (candidates.length) {
      void Promise.all(candidates.map(async row => [row, await packetDigest(row)] as const))
        .then(entries => { if (current) setDigests(new Map(entries)); });
    }
    return () => { current = false; };
  }, [rows, selected]);
  return digests;
}

function RiskGauge({score}: {score?:number}) {
  return <span className="wb-risk" data-unavailable={score === undefined}>
    <span className="wb-risk-track" aria-hidden="true">
      {Array.from({length:8},(_,index) => <i key={index} data-filled={score !== undefined && index < Math.ceil(score*8)}
        data-level={score === undefined ? undefined : score < .4 ? 'low' : score < .75 ? 'mid' : 'high'}/>)}
    </span>
    <span className="wb-mono">{score === undefined ? '—' : score.toFixed(2)}</span>
  </span>;
}

const PacketRecord = memo(function PacketRecord({row, rowIndex, active, digest, onSelect}: {
  row:PacketRow;rowIndex:number;active:boolean;digest:string|null|undefined;onSelect:(row:PacketRow)=>void;
}) {
  return <tr aria-rowindex={rowIndex} data-anomalous={row.anomalous} data-selected={active} onClick={() => onSelect(row)}>
    <td><button type="button" className="wb-row-button wb-mono" aria-pressed={active} aria-controls="wb-packet-inspector"
      aria-label={`Inspect ${row.channel} packet at ${utcClock(row.atUtc)} UTC`}
      onClick={event => { event.stopPropagation();onSelect(row); }}>
      <time dateTime={row.atUtc} title={row.atUtc}>{utcClock(row.atUtc)}</time></button></td>
    <td title={row.observation.signalKey}>{row.channel}</td>
    <td className="wb-mono" title={row.observation.observationId}>{row.sequence ?? '—'}</td>
    <td><RiskGauge score={row.risk}/></td>
    <td><span className="wb-packet-state" data-status={row.status}><i aria-hidden="true"/>{row.status}</span></td>
    <td className="wb-mono wb-hash" title={digest ?? undefined}>{digest?.slice(0,12) ?? '—'}</td>
  </tr>;
});

const PacketTable = memo(function PacketTable({rows, selected, digests, onSelect, filtered, hasPackets, pending, onShowLatest}: {
  rows:readonly PacketRow[];selected:PacketRow|undefined;digests:ReadonlyMap<PacketRow,string|null>;
  onSelect:(row:PacketRow)=>void;filtered:boolean;hasPackets:boolean;pending:number;onShowLatest:()=>void;
}) {
  const scroll = useRef<HTMLDivElement>(null);
  const jumpAfterUpdate = useRef(false);
  const [scrollTop,setScrollTop] = useState(0);
  const [height,setHeight] = useState(350);
  useEffect(() => {
    const container = scroll.current;
    if (!container) return;
    const observer = new ResizeObserver(([entry]) => setHeight(entry.contentRect.height));
    observer.observe(container);
    return () => observer.disconnect();
  },[]);
  function scrollToLatest() {
    const container = scroll.current;
    if (!container) return;
    container.scrollTop = container.scrollHeight;
    setScrollTop(container.scrollTop);
  }
  useLayoutEffect(() => {
    if (!jumpAfterUpdate.current) return;
    jumpAfterUpdate.current = false;
    scrollToLatest();
  },[rows]);
  function showLatest() {
    if (pending) {
      jumpAfterUpdate.current = true;
      onShowLatest();
    } else {
      scrollToLatest();
    }
  }
  const visible = Math.ceil(height / packetRowHeight);
  const offset = Math.min(Math.floor(scrollTop / packetRowHeight),Math.max(0,rows.length - visible));
  const start = Math.max(0,offset - packetOverscan);
  const end = Math.min(rows.length,offset + visible + packetOverscan);
  return <section className="wb-packets" aria-labelledby="packet-title">
    <header className="wb-panel-heading">
      <div className="wb-heading-label"><ListTree size={15} aria-hidden="true"/><h2 id="packet-title">RAW PACKETS</h2></div>
      <div className="wb-packet-actions">
        <span className="wb-mono wb-count">{rows.length} {filtered ? 'matches' : 'records'}</span>
        <button className="wb-control wb-latest" type="button" disabled={!hasPackets}
          aria-label="Show latest packets" aria-describedby={pending ? 'wb-pending-packets' : undefined} onClick={showLatest}>
          Show latest <span className="wb-mono wb-latest-count" data-pending={!!pending} aria-hidden="true">+{pending}</span>
        </button>
        <span id="wb-pending-packets" className="sr-only">{pending} new packets in the buffer</span>
      </div>
    </header>
    <div className="wb-table-scroll" ref={scroll} role="region" aria-label="Raw packets" tabIndex={0}
      onScroll={event => setScrollTop(event.currentTarget.scrollTop)}>
      <table className="wb-table" aria-rowcount={rows.length+1}>
        <thead><tr><th scope="col">Time <small>UTC</small></th><th scope="col">Channel</th><th scope="col">Sequence ID</th>
          <th scope="col">AI Risk Score</th><th scope="col">Status</th><th scope="col">SHA-256</th></tr></thead>
        <tbody>
          {start > 0&&<tr className="wb-virtual-space" aria-hidden="true"><td colSpan={6} style={{height:start * packetRowHeight}}/></tr>}
          {rows.slice(start,end).map((row,index) => <PacketRecord key={row.key} row={row} rowIndex={start + index + 2} active={selected?.key === row.key}
            digest={row.observation.packet?.sha256 ?? digests.get(row)} onSelect={onSelect}/>)}
          {end < rows.length&&<tr className="wb-virtual-space" aria-hidden="true"><td colSpan={6} style={{height:(rows.length - end) * packetRowHeight}}/></tr>}
        </tbody>
      </table>
      {!rows.length&&<div className="wb-empty"><Radio size={19} aria-hidden="true"/><p>{filtered ? '필터와 일치하는 패킷이 없습니다.' : '수신된 관측 레코드가 없습니다.'}</p></div>}
    </div>
  </section>;
});

function Metrics({inference, selected, digest}: {inference:Snapshot['inference']|undefined;selected:PacketRow|undefined;digest:string|null|undefined}) {
  const model = inference?.state === 'ACTIVE' ? inference : undefined;
  const advertised = selected?.observation.packet?.bytesBase64 ? selected.observation.packet.sha256 : undefined;
  const integrity = !digest ? '—' : advertised ? (digest === advertised.toLowerCase() ? 'VALID' : 'MISMATCH') : 'Computed';
  const indicators = [
    {label:'Inference Latency', icon:Gauge, value:model?.latencyMs === undefined ? '—' : model.latencyMs.toFixed(1), unit:model?.latencyMs === undefined ? '' : 'ms', note:model ? 'Model runtime' : 'Model unavailable'},
    {label:'Model Confidence', icon:BrainCircuit, value:formatRatio(model?.confidence), note:model ? 'Inference result' : 'Awaiting model'},
    {label:'Anomaly Score', icon:Activity, value:(model?.anomalyScore ?? selected?.risk)?.toFixed(2) ?? '—', note:'Normalized risk'},
    {label:'Hash Integrity', icon:ShieldCheck, value:integrity, note:advertised ? 'Source SHA-256' : 'Record SHA-256'},
  ];
  return <div className="wb-kpis" aria-label="Key indicators">
    {indicators.map(({label,icon:Icon,value,unit,note}) => <div className="wb-kpi" key={label}>
      <span className="wb-kpi-label"><Icon size={13} aria-hidden="true"/>{label}</span>
      <div><strong className="wb-mono" data-value={value}>{value}</strong>{unit&&<span className="wb-mono wb-kpi-unit">{unit}</span>}</div>
      <span className="wb-kpi-note">{note}</span>
    </div>)}
  </div>;
}

type Dashboard = ReturnType<typeof useDashboard>;

function usePacketWindow(deviceId: string | undefined, received: readonly PacketRow[]) {
  const [window,setWindow] = useState<{deviceId?:string;rows:readonly PacketRow[]}>({rows:emptyPackets});
  const shown = window.deviceId === deviceId ? window.rows : emptyPackets;
  const {rows,pending} = useMemo(() => extendPacketWindow(shown,received),[shown,received]);
  if (rows !== shown || window.deviceId !== deviceId) {
    setWindow({deviceId,rows});
  }
  const showLatest = useCallback(() => {
    setWindow({deviceId,rows:extendPacketWindow(emptyPackets,received).rows});
  },[deviceId,received]);
  return {rows,pending,showLatest};
}

function Workbench({dashboard}: {dashboard:Dashboard}) {
  const [view,setView] = useState<View>('signals');
  const [query,setQuery] = useState('');
  const [selectedDevice,setSelectedDevice] = useState('');
  const [signal,setSignal] = useState('actualFlowLpm');
  const [selection,setSelection] = useState<{deviceId:string;row:PacketRow}>();
  const [frozen,setFrozen] = useState<Pick<Dashboard,'snapshot'|'history'|'packets'|'now'|'streamEpoch'|'forecastSources'> & {available:boolean}>();
  const [archive,setArchive] = useState<{signal?:string;incident?:IncidentArchiveTarget;returnView:View}>();
  const [lastIncident,setLastIncident] = useState<string>();
  const [mobileNav,setMobileNav] = useState(false);
  const search = useRef<HTMLInputElement>(null);
  const {snapshot,history,packets,now} = frozen ?? dashboard;
  const devices = snapshot?.devices ?? [];
  const device:Device|undefined = devices.find(item => item.deviceId === selectedDevice) ?? devices[0];
  const deviceId = device?.deviceId;
  const available = dashboard.connected && !dashboard.error;
  const warningAt = device?.diagnostics?.earlyWarning?.observedAtUtc;
  const snapshotCurrent = isCurrent(snapshot,device,now,frozen?.available ?? available);
  const equipmentDiagnosis = currentEquipmentDiagnosis(snapshot,device,now,available,!!frozen);
  const flowAvailable = snapshotCurrent && (!warningAt || fresh(warningAt,now));
  const forecast = device?.diagnostics?.flowForecast;
  const liveDevice = frozen && forecast ? dashboard.snapshot?.devices.find(item=>item.deviceId===deviceId) : device;
  const liveForecast = liveDevice?.diagnostics?.flowForecast;
  const capturedSource = deviceId && frozen?.forecastSources.get(deviceId);
  const currentSource = deviceId && dashboard.forecastSources.get(deviceId);
  const forecastAvailable = !!forecast && available && snapshotCurrent
    && (forecast.state !== 'READY' || fresh(forecast.observedAtUtc,now))
    && (!frozen || (frozen.streamEpoch===dashboard.streamEpoch && dashboard.snapshot?.upstreamState==='CONNECTED'
      && liveDevice?.connection?.state==='CONNECTED' && liveForecast?.modelVersion===forecast.modelVersion
      && (forecast.state!=='READY' || (!!capturedSource && capturedSource===currentSource))));
  const received = deviceId ? packets[deviceId] ?? emptyPackets : emptyPackets;
  const {rows,pending,showLatest} = usePacketWindow(deviceId,received);
  const pinned = selection?.deviceId === device?.deviceId ? selection?.row : undefined;
  const latest = pinned ?? rows.reduce<PacketRow|undefined>(
    (last,row) => row.observation.signalKey === signal ? row : last, rows.at(-1));
  const digests = usePacketHashes(rows, latest);
  const filteredRows = useMemo(() => query.trim() ? rows.filter(row => matchesPacket(row,device,digests.get(row) ?? null,query)) : rows,[device,rows,digests,query]);
  const selected = pinned ?? (latest && filteredRows.includes(latest) ? latest : filteredRows.at(-1));
  const digest = selected ? digests.get(selected) : undefined;
  const observation:Observation|undefined = device?.observations.find(item => item.signalKey === signal);
  const points = device ? history[device.deviceId]?.[signal] ?? emptyPoints : emptyPoints;
  const samples = points.some(point => point.v !== null);
  const state = tagState(snapshot,device,observation,now,available);
  const events = device?.review?.events;
  const incidents = useMemo(() => events?.filter(event => event.relatedSignalKeys.includes(signal)),[events,signal]);
  const {getLiveHistory,subscribeLiveHistory} = dashboard;
  const liveSource = useMemo(() => !frozen && deviceId ? {
    getPoints: () => getLiveHistory()[deviceId]?.[signal] ?? emptyPoints,
    subscribe: subscribeLiveHistory,
  } : undefined,[frozen,deviceId,signal,getLiveHistory,subscribeLiveHistory]);
  const model = snapshot?.inference.state === 'ACTIVE';
  const droppedPackets = device?.connection?.droppedPackets;
  const dropped = droppedPackets ?? device?.connection?.droppedBatches;
  const source = snapshot?.sourceMode === 'EMULATORS' ? 'Emulator' : snapshot?.sourceMode === 'FIXTURES' ? 'Fixture' : 'Awaiting source';
  const notice = dashboard.error ?? (snapshot?.upstreamState !== 'CONNECTED' ? snapshot?.message : null);
  const inspected = useMemo(() => {
    if (!selected) return undefined;
    const packet = selected.observation.packet;
    const exported = packetBytes(selected);
    return {
      ...exported, currentHash: (packet?.bytesBase64 ? packet.sha256 : undefined) ?? digest ?? undefined,
      previousHash: packet?.previousHash, precedingHash: packet?.precedingHash,
    };
  }, [selected,digest]);
  const inspectPacket = useCallback((row:PacketRow) => {
    if (!deviceId) return;
    setSelection({deviceId,row});
    if (matchMedia('(max-width: 1040px)').matches) document.getElementById('wb-packet-inspector')?.scrollIntoView({block:'start'});
  },[deviceId]);

  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        search.current?.focus();
      }
    }
    window.addEventListener('keydown',shortcut);
    return () => window.removeEventListener('keydown',shortcut);
  }, []);
  useEffect(() => { document.title = `Aegis Insight · ${views[view].label}`; },[view]);

  function show(next:View) {
    setView(next);
    setMobileNav(false);
  }
  function openArchive(signalKey?:string, incident?:IncidentArchiveTarget) {
    setArchive({signal:signalKey,incident,returnView:incident ? 'incidents' : view === 'investigate' ? 'investigate' : 'signals'});
    if (incident) setLastIncident(incident.incidentId);
    show('archive');
  }
  function toggleLive() {
    setFrozen(frozen ? undefined : {snapshot,history:getLiveHistory(),packets,now,available,
      streamEpoch:dashboard.streamEpoch,forecastSources:dashboard.forecastSources});
  }

  return <div className="worksheet-shell workbench-shell">
    <header className="wb-topbar">
      <div className="wb-breadcrumb">
        <button type="button" className="wb-icon-button wb-mobile-nav" aria-label="Toggle workbench sidebar" aria-expanded={mobileNav} aria-controls="workbench-sidebar" onClick={() => setMobileNav(!mobileNav)}><Menu size={17}/></button>
        <span>Workspace</span><ChevronRight size={13} aria-hidden="true"/><h1>{views[view].label}</h1>
      </div>
      <div className="wb-search">
        <Search size={15} aria-hidden="true"/>
        <input ref={search} type="search" aria-label="Filter packets" value={query} placeholder="Filter packets by channel, ID, or status…"
          onChange={event => {setQuery(event.target.value);setView('signals');}}/>
        <kbd><Command size={11} aria-label="Command"/> K</kbd>
      </div>
      <div className="wb-top-actions">
        <button className="wb-stream-button" data-paused={!!frozen} type="button" onClick={toggleLive}
          aria-label={frozen ? 'Resume live stream' : 'Pause live stream'}>
          {frozen ? <Play size={13} aria-hidden="true"/> : <Pause size={13} aria-hidden="true"/>}{frozen ? 'Paused' : 'Live'}
        </button>
        <button className="wb-control wb-export" type="button" disabled={!selected} onClick={() => {if (selected) exportPacket(selected);}} title={inspected?.source}>
          <Download size={14} aria-hidden="true"/>Export .bin
        </button>
      </div>
    </header>

    <aside className="wb-sidebar" id="workbench-sidebar" data-open={mobileNav} aria-label="Workbench sidebar">
      <div className="wb-identity">
        <span className="wb-brand-icon"><ShieldCheck size={19} aria-hidden="true"/></span><strong>Aegis <span>Insight</span></strong>
      </div>
      <section className="wb-system" aria-label="System status">
        <div className="wb-system-row"><span><Radio size={14} aria-hidden="true"/>SignalR</span>
          <span className="wb-status-pill" data-ok={dashboard.connected}><i aria-hidden="true"/>{dashboard.connected ? 'Connected' : 'Offline'}</span>
        </div>
        <div className="wb-transport-values wb-mono"><span>{dashboard.signalRLatencyMs?.toFixed(0) ?? '—'} ms</span><span>{dashboard.messagesPerSecond.toFixed(1)} msg/s</span></div>
        <div className="wb-system-row"><span><Cpu size={14} aria-hidden="true"/>AI model</span>
          <span className="wb-status-pill" data-ok={model} title={snapshot?.inference.message}>{model ? 'Active' : 'Unregistered'}</span>
        </div>
      </section>
      <section className="wb-channels" aria-labelledby="channel-list-title">
        <header><h2 id="channel-list-title">Sensor channels</h2><span className="wb-mono">{device?.observations.length ?? 0}</span></header>
        <label className="sr-only" htmlFor="wb-module">Sensor module</label>
        <select id="wb-module" value={device?.deviceId ?? ''} disabled={!devices.length} onChange={event => {
          setSelectedDevice(event.target.value);setSelection(undefined);show(view === 'archive' ? 'signals' : view);
        }}>
          {!devices.length&&<option value="">모듈 수신 대기</option>}
          {devices.map(item => <option key={item.deviceId} value={item.deviceId}>{item.moduleId ?? item.deviceId}</option>)}
        </select>
        <ul>{Object.entries(signalLabels).map(([key,label]) => {
          const reading = device?.observations.find(item => item.signalKey === key);
          const state = tagState(snapshot,device,reading,now,available);
          return <li key={key}><button type="button" className="wb-channel" aria-pressed={signal === key} data-state={state}
            title={key} onClick={() => {setSignal(key);setSelection(undefined);show(view === 'investigate' ? view : 'signals');}}>
            <i aria-hidden="true"/><span>{label}</span><span className="wb-mono">{formatValue(reading?.value)}</span>
          </button></li>;
        })}</ul>
      </section>
      <nav className="wb-nav" aria-label="Workbench views">
        <h2>Views</h2>
        {(Object.entries(views) as [View, (typeof views)[View]][]).map(([key,{label,icon:Icon}]) =>
          <button key={key} type="button" aria-current={view === key ? 'page' : undefined}
            disabled={key === 'analysis' && !device} onClick={() => key === 'archive' ? openArchive(device ? signal : undefined) : show(key)}>
            <Icon size={15} aria-hidden="true"/>{label}
          </button>)}
        <button type="button" onClick={dashboard.refresh}><RefreshCw size={15} aria-hidden="true"/>Reconnect</button>
      </nav>
      <div className="wb-sidebar-foot"><LockKeyhole size={12} aria-hidden="true"/>Local · Read only<span>{source}</span></div>
    </aside>

    <div className="wb-body" data-view={view}>
      <main className="wb-main" id="workbench-main">
        {view === 'signals' ? <>
          <Metrics inference={snapshot?.inference} selected={selected} digest={digest}/>
          <section className="wb-signal" id="signal-chart-panel" aria-labelledby="signal-chart-title">
            <header className="wb-panel-heading wb-signal-heading">
              <div><div className="wb-heading-label"><Activity size={15} aria-hidden="true"/><h2 id="signal-chart-title">Signal Monitor</h2></div>
                <div className="wb-signal-context"><span>{signalLabels[signal]}</span><code>{signal}</code></div></div>
              <div className="wb-signal-value" data-state={state}><strong className="wb-mono">{formatValue(observation?.value)}</strong>
                <span>{observation?.unit ?? ''}</span></div>
            </header>
            {notice&&<p className="wb-notice" role="status">{notice}</p>}
            <div className="wb-chart">
              {points.length > 0 && <LiveSignalChart points={points} liveSource={liveSource} label={signalLabels[signal] ?? signal}
                unit={observation?.unit ?? ''} thresholds={observation?.thresholds} incidents={incidents}/>}
              {!samples&&<div className="wb-chart-empty wb-empty"><Activity size={20} aria-hidden="true"/><p>표시할 채널 관측값을 기다리는 중입니다.</p></div>}
            </div>
            <div className="wb-chart-scale wb-mono" aria-label={samples ? 'Time range UTC' : undefined}>
              {samples&&[points[0],points[points.length-1]].map((point,index) => {
                const stamp = new Date(point.t).toISOString();
                return <time key={index} dateTime={stamp}>{stamp.slice(11,19)}{index === 1 ? ' UTC' : ''}</time>;
              })}
            </div>
            <footer className="wb-chart-foot">
              <span><i className="wb-legend-signal" aria-hidden="true"/>Signal</span>
              <span><i className="wb-legend-limit" aria-hidden="true"/>{observation?.thresholds ? 'Thresholds' : 'Display guides'}</span>
              <span><i className="wb-legend-anomaly" aria-hidden="true"/>Anomaly</span>
              <span className="wb-chart-source">{frozen ? 'Paused' : source}{!frozen && state !== 'CURRENT' && state !== 'FIXTURE' && ` · ${state.toLowerCase()}`} · <span className="wb-mono">{points.length}</span> samples</span>
            </footer>
          </section>
          <PacketTable key={deviceId} rows={filteredRows} selected={selected} digests={digests} filtered={!!query.trim()}
            onSelect={inspectPacket} hasPackets={!!rows.length} pending={pending} onShowLatest={showLatest}/>
        </> : <div className="instrument-history wb-secondary-view">
          {view === 'lab' && <Suspense fallback={<p role="status">합성 시험 근거를 불러오는 중…</p>}>
            <DiagnosisLab/>
          </Suspense>}
          {view === 'archive' && <StoredHistory key={JSON.stringify([archive,device?.deviceId])}
            deviceId={archive?.incident?.deviceId ?? device?.deviceId} initialSignal={archive?.signal}
            initialSessionId={archive?.incident?.sessionId} fromIncident={!!archive?.incident}
            returnToSignal={() => show(archive?.returnView ?? 'signals')}/>}
          {view === 'incidents' && <Incidents deviceId={device?.deviceId} initialIncidentId={lastIncident}
            openArchive={target => openArchive(target.signalKey,target)} close={() => show('signals')}/>}
          {view === 'analysis' && device && <AnalysisProfile key={device.deviceId} deviceId={device.deviceId} close={() => show('signals')}/>}
          {view === 'diagnostics' && <LocalDiagnostics close={() => show('signals')} selectedModule={!!device}
            nativeFlow={device?.nativeFlow} nativeSequence={device?.nativeSequence ?? null} now={now}/>}
          {view === 'investigate' && <section className="wb-review">
            <header className="wb-panel-heading"><div className="wb-heading-label"><AudioLines size={15} aria-hidden="true"/><h2>{signalLabels[signal]} · Signal Review</h2></div>
              <button className="wb-control" type="button" disabled={!device} onClick={() => openArchive(signal)}><Archive size={14} aria-hidden="true"/>Archive</button></header>
            {points.length ? <Suspense fallback={<p role="status">차트 로딩 중</p>}>
              <SignalChart key={JSON.stringify([snapshot?.sourceMode,device?.deviceId,signal])}
                context={`${device?.deviceId ?? '장치 없음'} · ${snapshot?.sourceMode ?? 'UNKNOWN'}`}
                points={points} label={signalLabels[signal] ?? signal} unit={observation?.unit ?? ''}
                historical={tagState(snapshot,device,observation,now,available) !== 'CURRENT'}/>
            </Suspense> : <p className="wb-empty">선택한 채널의 관측이 없습니다.</p>}
          </section>}
        </div>}
      </main>
      {view === 'signals' && <WorkbenchInspector device={device} observation={selected?.observation}
        followCurrent={!pinned && !query.trim()}
        evidence={inspected} inference={snapshot?.inference} flowAvailable={flowAvailable}
        forecastAvailable={forecastAvailable} flowPaused={!!frozen} equipmentDiagnosis={equipmentDiagnosis}/>}
    </div>

    <footer className="wb-status" aria-label="Runtime status">
      <span><Server size={12} aria-hidden="true"/>ASP.NET Core <i data-ok={dashboard.gatewayConnected} aria-hidden="true"/>{dashboard.gatewayConnected ? 'Connected' : 'Offline'}</span>
      <span title="Selected module browser buffer"><ListTree size={12} aria-hidden="true"/>RingBuffer
        <progress max={PACKET_CAPACITY} value={received.length} aria-label="RingBuffer occupancy"/>
        <b className="wb-mono">{received.length}/{PACKET_CAPACITY}</b></span>
      <span><Hash size={12} aria-hidden="true"/>{droppedPackets === undefined && dropped !== undefined ? 'Dropped batches' : 'Dropped packets'}
        <b className="wb-mono">{typeof dropped === 'number' ? dropped : '—'}</b></span>
      <span className="wb-status-clock wb-mono">{snapshot ? <time dateTime={snapshot.generatedAtUtc}>
        {utcClock(new Date(snapshot.generatedAtUtc).toISOString())} UTC</time> : '— UTC'}</span>
    </footer>
  </div>;
}

export default function App() {
  const dashboard = useDashboard();
  if (dashboard.auth !== 'ready') return <Unlock unlock={dashboard.unlock} recheckSession={dashboard.recheckSession}
    sessionUnavailable={dashboard.sessionUnavailable} error={dashboard.error} checking={dashboard.auth === 'checking'}/>;
  return <Workbench dashboard={dashboard}/>;
}
