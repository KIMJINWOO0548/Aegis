import {useCallback,useEffect,useRef,useState} from 'react';
import {HubConnectionBuilder,LogLevel} from '@microsoft/signalr';
import {advanceForecastSources,appendHistory,emptyForecastSources,interruptHistory,parseSnapshot,type ForecastSources,type Snapshot,type History} from './data';
import {readSession} from './session';
import {appendPackets,type PacketBuffers} from './workbench-data';

const RATE_SAMPLE_MS=1000;
const PING_SAMPLE_MS=5000;
const PUBLISH_INTERVAL_MS=125;

type DashboardView={snapshot:Snapshot|null;history:History;packets:PacketBuffers;forecastSources:ForecastSources};

export function useDashboard(){
 const [auth,setAuth]=useState<'checking'|'locked'|'ready'>('checking');const [error,setError]=useState<string|null>(null);const [transport,setTransport]=useState('연결 대기');const [connected,setConnected]=useState(false);const [now,setNow]=useState(Date.now());const [revision,setRevision]=useState(0);
 const [view,setView]=useState<DashboardView>({snapshot:null,history:{},packets:{},forecastSources:emptyForecastSources});
 const liveView=useRef(view);
 const liveHistoryListeners=useRef(new Set<() => void>());
 const publishedAt=useRef(-Infinity);
 const publicationTimer=useRef<number|null>(null);
 const [signalRLatencyMs,setSignalRLatencyMs]=useState<number|null>(null);
 const [messagesPerSecond,setMessagesPerSecond]=useState(0);
 const [gatewayConnected,setGatewayConnected]=useState(false);
 const [streamEpoch,setStreamEpoch]=useState(0);
 const latest=useRef(-Infinity);
 const clock=useRef({utc:Date.now(),tick:performance.now()});
 const readNow=useCallback(()=>{
  const tick=performance.now();
  const utc=Math.max(Date.now(),clock.current.utc+tick-clock.current.tick);
  clock.current={utc,tick};
  return utc;
 },[]);
 const [sessionUnavailable,setSessionUnavailable]=useState(false);
 const sessionRequest=useRef<AbortController|null>(null);
 const refresh=useCallback(()=>setRevision(v=>v+1),[]);
 const getLiveHistory=useCallback(()=>liveView.current.history,[]);
 const subscribeLiveHistory=useCallback((listener:()=>void)=>{
  const listeners=liveHistoryListeners.current;
  listeners.add(listener);
  return ()=>{listeners.delete(listener);};
 },[]);
 const notifyLiveHistory=useCallback(()=>{
  for(const listener of liveHistoryListeners.current)listener();
 },[]);
 const clearPublication=useCallback(()=>{
  if(publicationTimer.current!==null){
   window.clearTimeout(publicationTimer.current);
   publicationTimer.current=null;
  }
 },[]);
 const publish=useCallback(()=>{
  clearPublication();
  publishedAt.current=performance.now();
  setNow(readNow());
  setView(liveView.current);
 },[clearPublication,readNow]);
 const interruptLiveHistory=useCallback(()=>{
  const current=liveView.current;
  liveView.current={...current,history:interruptHistory(current.history),forecastSources:emptyForecastSources};
  notifyLiveHistory();
  publish();
  publishedAt.current=-Infinity;
 },[notifyLiveHistory,publish]);
 const receive=useCallback((raw:unknown,floor:number)=>{
  let snapshot:Snapshot;
  try{snapshot=parseSnapshot(raw);}catch{
   liveView.current={...liveView.current,forecastSources:emptyForecastSources};
   setError('데이터 형식을 확인할 수 없습니다. 마지막 수신 이력을 표시합니다.');
   setTransport('데이터 오류');
   return false;
  }
  const stamp=Date.parse(snapshot.generatedAtUtc);
  if(stamp<latest.current||stamp<=floor)return false;
  const current=liveView.current;
  latest.current=stamp;
  liveView.current={snapshot,history:appendHistory(current.history,snapshot),packets:appendPackets(current.packets,snapshot),
   forecastSources:advanceForecastSources(current.forecastSources,snapshot,stamp)};
  notifyLiveHistory();
  const delay=PUBLISH_INTERVAL_MS-(performance.now()-publishedAt.current);
  if(delay<=0)publish();
  else if(publicationTimer.current===null)publicationTimer.current=window.setTimeout(publish,delay);
  setError(null);
  return true;
 },[notifyLiveHistory,publish]);
 const recheckSession=useCallback(async()=>{
  if(sessionRequest.current&&!sessionRequest.current.signal.aborted)return;
  const controller=new AbortController();sessionRequest.current=controller;
  setAuth('checking');setError(null);
  try{
   const status=await readSession(controller.signal);
   if(controller.signal.aborted)return;
   setSessionUnavailable(false);setAuth(status);
   setError(status==='locked'?'로컬 접속 토큰을 입력하세요.':null);
  }catch{
   if(!controller.signal.aborted){setAuth('locked');setSessionUnavailable(true);setError('로컬 게이트웨이에 연결할 수 없습니다.');}
  }finally{if(sessionRequest.current===controller)sessionRequest.current=null;}
 },[]);
 useEffect(()=>{
  void recheckSession();
  return()=>{const pending=sessionRequest.current;sessionRequest.current=null;pending?.abort();};
 },[recheckSession]);
 useEffect(()=>{const interval=setInterval(()=>setNow(readNow()),250);return()=>clearInterval(interval);},[readNow]);
 useEffect(()=>{
  if(auth!=='ready')return;
  let active=true;
  setConnected(false);
  setStreamEpoch(value=>value+1);
  setGatewayConnected(false);
  setSignalRLatencyMs(null);
  setMessagesPerSecond(0);
  interruptLiveHistory();
  const controller=new AbortController();const connection=new HubConnectionBuilder().withUrl('/hubs/dashboard',{withCredentials:true}).withAutomaticReconnect([0,2000,5000,10000]).configureLogging(LogLevel.None).build();
  let generation=0;let streaming=false;let floor=latest.current;
  let receivedMessages=0;
  let rateWindowStart=performance.now();
  let pendingPing:number|null=null;
  const ping=async()=>{
   if(!streaming||pendingPing===generation)return;
   const pingGeneration=generation;
   const started=performance.now();
   pendingPing=pingGeneration;
   try {
    await connection.invoke<void>('Ping');
    if(active&&pingGeneration===generation)setSignalRLatencyMs(Math.round(performance.now()-started));
   }catch{
    if(active&&pingGeneration===generation)setSignalRLatencyMs(null);
   }finally{
    if(pendingPing===pingGeneration)pendingPing=null;
   }
  };
  const rateTimer=setInterval(()=>{
   if(!streaming)return;
   const sampledAt=performance.now();
   const elapsed=sampledAt-rateWindowStart;
   if(elapsed<RATE_SAMPLE_MS)return;
   setMessagesPerSecond(Math.round(receivedMessages*10000/elapsed)/10);
   rateWindowStart=sampledAt;
   receivedMessages=0;
  },RATE_SAMPLE_MS);
  const pingTimer=setInterval(()=>void ping(),PING_SAMPLE_MS);
  const apply=(raw:unknown)=>{if(receive(raw,floor)&&streaming){setConnected(true);setTransport('실시간 연결');}};
  const load=async(probeOnly=false)=>{
   const requestGeneration=generation;const before=latest.current;
   const current=()=>active&&generation===requestGeneration;
   try {
    const response=await fetch('/api/dashboard',{credentials:'same-origin',cache:'no-store',signal:controller.signal});
    if(!current())return;
    if(response.status===401){setAuth('locked');throw Error('세션이 만료되었습니다.');}
    if(!response.ok||!response.headers.get('content-type')?.includes('application/json'))throw Error('데이터를 불러올 수 없습니다.');
    setGatewayConnected(true);
    if(probeOnly)return;
    const data:unknown=await response.json();
    if(current())apply(data);
   }catch(e){if(!probeOnly&&current()&&latest.current===before&&e instanceof Error&&e.name!=='AbortError')setError(e.message);}
  };
  const interrupt=(label:string)=>{
   generation++;streaming=false;floor=latest.current;
   setConnected(false);
   setStreamEpoch(value=>value+1);
   setGatewayConnected(false);
   setSignalRLatencyMs(null);
   setMessagesPerSecond(0);
   interruptLiveHistory();
   setTransport(label);
   void load(true);
  };
  const resume=()=>{
   if(!active)return;
   generation++;streaming=true;
   receivedMessages=0;
   rateWindowStart=performance.now();
   setGatewayConnected(true);
   void ping();
   void load();
  };
  connection.on('snapshot',(raw:unknown)=>{if(active&&streaming){receivedMessages++;apply(raw);}});
  connection.onreconnecting(()=>{if(active)interrupt('재연결 중 · 이력');});
  connection.onreconnected(resume);
  connection.onclose(()=>{if(active)interrupt('연결 종료 · 이력');});
  void connection.start().then(resume).catch(()=>{if(active){interrupt('실시간 연결 불가 · 재시도 필요');setError('실시간 연결을 시작하지 못했습니다. 새로고침으로 다시 연결하세요.');}});void load();
  return()=>{
   active=false;
   clearPublication();
   clearInterval(rateTimer);
   clearInterval(pingTimer);
   controller.abort();
   void connection.stop();
  };
 },[auth,revision,receive,interruptLiveHistory,clearPublication]);
 const unlock=async(token:string)=>{
  if(sessionRequest.current&&!sessionRequest.current.signal.aborted)throw Error('접속 확인이 진행 중입니다.');
  const controller=new AbortController();sessionRequest.current=controller;
  try{
   const r=await fetch('/api/session',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify({token}),signal:controller.signal});
   controller.signal.throwIfAborted();
   if(!r.ok)throw Error(r.status===401?'로컬 접속 토큰을 확인하세요.':'게이트웨이 접속을 확인하세요.');
   setSessionUnavailable(false);setError(null);setAuth('ready');
  }finally{if(sessionRequest.current===controller)sessionRequest.current=null;}
 };
 return {auth,...view,getLiveHistory,subscribeLiveHistory,error,transport,connected,streamEpoch,now,refresh,unlock,recheckSession,sessionUnavailable,
  signalRLatencyMs:auth==='ready'?signalRLatencyMs:null,
  messagesPerSecond:auth==='ready'?messagesPerSecond:0,
  gatewayConnected:auth==='ready'&&gatewayConnected};
}
