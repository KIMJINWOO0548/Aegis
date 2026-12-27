import {lazy, memo, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent} from 'react';
import {
  Activity, Archive, ArrowRight, AudioLines, BrainCircuit, ChevronRight, CircleHelp, Command,
  Cpu, Download, Gauge, Hash, ListTree, LockKeyhole, Menu, Pause, Play, Radio, RefreshCw,
  CircleCheck, FlaskConical, OctagonAlert, Search, Server, Settings2, ShieldCheck, TriangleAlert,
} from 'lucide-react';
import {Button} from '@/components/ui/button';
import {Card} from '@/components/ui/card';
import {Input} from '@/components/ui/input';
import {useDashboard} from './use-dashboard';
import {currentEquipmentDiagnosis, formatValue, fresh, isCurrent, signalLabels, tagState, type Device, type Observation, type Point, type Snapshot} from './data';
import LiveSignalChart, {incidentMarks, type IncidentMark} from './LiveSignalChart';
import SignalOriginDialog, {fromMark, signalRange, type SignalOrigin} from './SignalOrigin';
import ModuleList, {ModuleLevelBadge} from './ModuleList';
import {rankedModules} from './module-status';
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
const packetOverscan = 4;
const riskSegments = [1,2,3,4,5,6,7,8];
const utcClock = (stamp: string) => stamp.slice(11, 23);
const qualityLabels = {
  CURRENT:'수신', HISTORY:'이력', RESTORED:'복원', FIXTURE:'예제', ABSENT:'대기', BAD:'불량', MISSING:'결측',
};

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
      {riskSegments.map(segment => <i key={segment} data-filled={score !== undefined && segment <= Math.ceil(score*riskSegments.length)}
        data-level={score === undefined ? undefined : score < .4 ? 'low' : score < .75 ? 'mid' : 'high'}/>)}
    </span>
    <span className="wb-mono">{score === undefined ? '—' : score.toFixed(2)}</span>
  </span>;
}

const PacketRecord = memo(function PacketRecord({row, rowIndex, active, digest, onSelect, onOrigin}: {
  row:PacketRow;rowIndex:number;active:boolean;digest:string|null|undefined;onSelect:(row:PacketRow)=>void;
  onOrigin:(row:PacketRow)=>void;
}) {
  const Icon = row.anomalous || row.status === 'BAD' ? OctagonAlert : row.status === 'GOOD' ? CircleCheck : TriangleAlert;
  return <tr aria-rowindex={rowIndex} data-anomalous={row.anomalous} data-selected={active} onClick={() => onSelect(row)}>
    <td><button type="button" className="wb-row-button wb-mono" aria-pressed={active} aria-controls="wb-packet-inspector"
      aria-haspopup={row.anomalous ? 'dialog' : undefined}
      aria-label={row.anomalous ? `${row.channel} 이상 시점 ${utcClock(row.atUtc)} UTC 원본 신호 열기` : `Inspect ${row.channel} packet at ${utcClock(row.atUtc)} UTC`}
      onClick={event => { event.stopPropagation();if (row.anomalous) onOrigin(row); else onSelect(row); }}>
      <time dateTime={row.observation.observedAtUtc} title={row.observation.observedAtUtc}>{utcClock(row.atUtc)}</time></button></td>
    <td title={row.observation.signalKey}>{row.channel}</td>
    <td className="wb-mono" title={row.observation.observationId}>{row.sequence ?? '—'}</td>
    <td><RiskGauge score={row.risk}/></td>
    <td><span className="wb-packet-state" data-status={row.status}><Icon size={14} aria-hidden="true"/>{row.status}</span></td>
    <td className="wb-mono wb-hash" title={digest ?? undefined}>{digest?.slice(0,12) ?? '—'}</td>
  </tr>;
});

const PacketTable = memo(function PacketTable({rows, selected, digests, onSelect, onOrigin, filtered, hasPackets, pending, onShowLatest}: {
  rows:readonly PacketRow[];selected:PacketRow|undefined;digests:ReadonlyMap<PacketRow,string|null>;
  onOrigin:(row:PacketRow)=>void;
  onSelect:(row:PacketRow)=>void;filtered:boolean;hasPackets:boolean;pending:number;onShowLatest:()=>void;
}) {
  const scroll = useRef<HTMLElement>(null);
  const jumpAfterUpdate = useRef<readonly PacketRow[] | null>(null);
  const [scrollTop,setScrollTop] = useState(0);
  const [height,setHeight] = useState(350);
  const [packetRowHeight,setPacketRowHeight] = useState(36);
  useEffect(() => {
    const container = scroll.current;
    if (!container) return;
    const observer = new ResizeObserver(([entry]) => {
      setHeight(entry.contentRect.height);
      setPacketRowHeight(Number(getComputedStyle(container).getPropertyValue('--row-height')));
    });
    observer.observe(container);
    return () => observer.disconnect();
  },[]);
  const scrollToLatest = useCallback(() => {
    const container = scroll.current;
    if (!container) return;
    container.scrollTop = container.scrollHeight;
    setScrollTop(container.scrollTop);
  },[]);
  useLayoutEffect(() => {
    if (!jumpAfterUpdate.current || jumpAfterUpdate.current === rows) return;
    jumpAfterUpdate.current = null;
    scrollToLatest();
  },[rows,scrollToLatest]);
  function showLatest() {
    if (pending) {
      jumpAfterUpdate.current = rows;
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
    {/* biome-ignore lint/a11y/noNoninteractiveTabindex: keyboard users can scroll both axes without entering every virtual row. */}
    <section className="wb-table-scroll" ref={scroll} aria-label="Raw packets" tabIndex={0}
      onScroll={event => setScrollTop(event.currentTarget.scrollTop)}>
      <table className="wb-table" aria-rowcount={rows.length+1}>
        <thead><tr><th scope="col">Time <small>UTC</small></th><th scope="col">Channel</th><th scope="col">Sequence ID</th>
          <th scope="col">AI Risk Score</th><th scope="col">Status</th><th scope="col">SHA-256</th></tr></thead>
        <tbody>
          {start > 0&&<tr className="wb-virtual-space" inert><td colSpan={6} style={{height:start * packetRowHeight}}/></tr>}
          {rows.slice(start,end).map((row,index) => <PacketRecord key={row.key} row={row} rowIndex={start + index + 2} active={selected?.key === row.key}
            digest={row.observation.packet?.sha256 ?? digests.get(row)} onSelect={onSelect} onOrigin={onOrigin}/>)}
          {end < rows.length&&<tr className="wb-virtual-space" inert><td colSpan={6} style={{height:(rows.length - end) * packetRowHeight}}/></tr>}
        </tbody>
      </table>
      {!rows.length&&<div className="wb-empty"><Radio size={19} aria-hidden="true"/><p>{filtered ? '일치하는 패킷이 없습니다. 검색어를 지워 전체 목록을 확인하세요.' : '수신된 관측 레코드가 없습니다.'}</p></div>}
    </section>
  </section>;
});

function Metrics({inference, selected, digest}: {inference:Snapshot['inference']|undefined;selected:PacketRow|undefined;digest:string|null|undefined}) {
  const model = inference?.state === 'ACTIVE' ? inference : undefined;
  const advertised = selected?.observation.packet?.bytesBase64 ? selected.observation.packet.sha256 : undefined;
  const integrity = !digest ? '—' : advertised ? (digest === advertised.toLowerCase() ? 'VALID' : 'MISMATCH') : 'Computed';
  const indicators = [
    {label:'Inference Latency', icon:Gauge, value:model?.latencyMs?.toFixed(1) ?? '—', unit:'ms', note:'상한 기준 미설정'},
    {label:'Model Confidence', icon:BrainCircuit, value:model?.confidence === undefined ? '—' : (100*model.confidence).toFixed(1), unit:'%', note:'척도 0 – 100 %'},
    {label:'Anomaly Score', icon:Activity, value:(model?.anomalyScore ?? selected?.risk)?.toFixed(2) ?? '—', unit:'점', note:'척도 0 – 1 점'},
    {label:'Hash Integrity', icon:ShieldCheck, value:integrity, note:advertised ? '원본 SHA-256 대조' : 'SHA-256 · 대조 불가'},
  ];
  return <section className="wb-kpis" aria-label="Key indicators">
    {indicators.map(({label,icon:Icon,value,unit,note}) => <div className="wb-kpi" key={label}>
      <span className="wb-kpi-label"><Icon size={13} aria-hidden="true"/>{label}</span>
      <div><strong className={unit ? 'wb-mono wb-kpi-number' : 'wb-mono'} data-value={value}>{value}</strong>{unit&&<span className="wb-mono wb-kpi-unit">{unit}</span>}</div>
      <span className="wb-kpi-note wb-mono">{note}</span>
    </div>)}
  </section>;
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
  const [origin,setOrigin] = useState<SignalOrigin>();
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
  const modules = useMemo(() => rankedModules(snapshot,now,available,!!frozen),[snapshot,now,available,frozen]);
  const activeModule = modules.find(item => item.device.deviceId === deviceId);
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
  const marks = useMemo(() => incidentMarks(points,incidents),[points,incidents]);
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
  const inspectOrigin = useCallback((row:PacketRow) => {
    if (!deviceId) return;
    const channel = row.observation.signalKey;
    const series = (frozen?.history ?? getLiveHistory())[deviceId]?.[channel] ?? emptyPoints;
    setSelection({deviceId,row});
    setOrigin({deviceId,signal:channel,points:series,observation:row.observation});
  },[deviceId,frozen,getLiveHistory]);
  const inspectMark = useCallback((mark:IncidentMark, series:readonly Point[]) => {
    if (deviceId) setOrigin(fromMark(deviceId,signal,mark,series));
  },[deviceId,signal]);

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
      <ModuleList modules={modules} selectedId={deviceId} onSelect={id => {
        if (id !== deviceId) {setSelectedDevice(id);setSelection(undefined);}
        show(view === 'archive' ? 'signals' : view);
      }}/>
      <section className="wb-channels" aria-labelledby="channel-list-title">
        <header><h2 id="channel-list-title">Sensor channels</h2><span className="wb-mono">{device?.observations.length ?? 0}</span></header>
        <ul>{Object.entries(signalLabels).map(([key,label]) => {
          const reading = device?.observations.find(item => item.signalKey === key);
          const state = tagState(snapshot,device,reading,now,available);
          const QualityIcon = state === 'CURRENT' ? CircleCheck : state === 'BAD' ? OctagonAlert :
            state === 'ABSENT' || state === 'FIXTURE' ? CircleHelp : TriangleAlert;
          return <li key={key}><button type="button" className="wb-channel" aria-pressed={signal === key} data-state={state}
            title={key} onClick={() => {setSignal(key);setSelection(undefined);show(view === 'investigate' ? view : 'signals');}}>
            <span>{label}</span><span className="wb-mono">{formatValue(reading?.value)}</span>
            <span className="wb-quality"><QualityIcon size={13} aria-hidden="true"/>{frozen && state === 'CURRENT' ? '정지' : qualityLabels[state]}</span>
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
              <div className="wb-signal-info">
                <div className="wb-heading-label"><Activity size={16} aria-hidden="true"/>
                  <h2 id="signal-chart-title" tabIndex={-1}>{signalLabels[signal] ?? signal}</h2><code>{signal}</code></div>
                <div className="wb-signal-context">
                  <code title={deviceId}>{device?.moduleId ?? deviceId ?? '모듈 수신 대기'}</code>
                  {activeModule && <><ModuleLevelBadge level={activeModule.level}/>
                    {activeModule.level !== 'normal' && <span>{activeModule.reason}</span>}</>}
                </div>
              </div>
              <div className="wb-signal-reading">
                <div className="wb-signal-value" data-state={state}><strong className="wb-mono">{formatValue(observation?.value)}</strong>
                  <span>{observation?.unit ?? ''}</span></div>
                <span className="wb-signal-range wb-mono">{signalRange(observation)}</span>
              </div>
            </header>
            {notice&&<p className="wb-notice" role="status">{notice}</p>}
            <div className="wb-chart">
              {points.length > 0 && <LiveSignalChart key={JSON.stringify([deviceId,signal])} points={points} liveSource={liveSource} label={signalLabels[signal] ?? signal}
                unit={observation?.unit ?? ''} thresholds={observation?.thresholds} incidents={incidents} onInspect={inspectMark}/>}
              {!samples&&<div className="wb-chart-empty wb-empty"><Activity size={20} aria-hidden="true"/><p>표시할 채널 관측값을 기다리는 중입니다.</p></div>}
            </div>
            <div className="wb-chart-scale wb-mono">
              {samples&&(['start','end'] as const).map(edge => {
                const point = edge === 'start' ? points[0] : points[points.length-1];
                const stamp = new Date(point.t).toISOString();
                return <time key={edge} dateTime={stamp}>{stamp.slice(11,19)}{edge === 'end' ? ' UTC' : ''}</time>;
              })}
            </div>
            <footer className="wb-chart-foot">
              <span><i className="wb-legend-signal" aria-hidden="true"/>Signal</span>
              <span><i className="wb-legend-limit" aria-hidden="true"/>{observation?.thresholds ? 'Thresholds' : 'Display guides'}</span>
              {marks.length ? <div className="wb-anomalies">
                {marks.map(mark => {
                  const stamp = mark.point?.observedAtUtc ?? mark.incident.startAtUtc;
                  return <button className="wb-anomaly-link" type="button"
                    key={`${mark.incident.startAtUtc}-${mark.incident.eventId}`} aria-haspopup="dialog" onClick={() => inspectMark(mark,points)}>
                    <OctagonAlert size={15} aria-hidden="true"/>{stamp === mark.incident.startAtUtc ? '이상' : '구간 내 관측'}
                    <time dateTime={stamp} title={stamp}>{utcClock(new Date(stamp).toISOString())}</time>
                    <span className="sr-only">UTC 원본 신호 열기</span><ChevronRight size={15} aria-hidden="true"/>
                  </button>;
                })}
              </div> : <span><i className="wb-legend-anomaly" aria-hidden="true"/>Anomaly</span>}
              <span className="wb-chart-source">{frozen ? 'Paused' : source}{!frozen && state !== 'CURRENT' && state !== 'FIXTURE' && ` · ${state.toLowerCase()}`} · <span className="wb-mono">{points.length}</span> samples</span>
            </footer>
          </section>
          <PacketTable key={deviceId} rows={filteredRows} selected={selected} digests={digests} filtered={!!query.trim()}
            onSelect={inspectPacket} onOrigin={inspectOrigin} hasPackets={!!rows.length} pending={pending} onShowLatest={showLatest}/>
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

    {origin && <SignalOriginDialog origin={origin} onClose={() => setOrigin(undefined)}/>}
    <footer className="wb-status">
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
