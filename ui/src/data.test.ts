import {describe,it,expect} from 'vitest';
import {advanceForecastSources,appendHistory,collectionEvidence,currentEquipmentDiagnosis,emptyForecastSources,formatValue,interruptHistory,isCurrent,observationCurrent,parseSnapshot,selectDevice,tagState,type FlowForecast,type Snapshot,type Device} from './data';
const stamp='2026-10-22T00:00:00Z';
const device:Device={deviceId:'d1',equipmentId:'eq',moduleId:'m1',connection:{state:'CONNECTED'},ingestion:null,observations:[{observationId:'o1',signalKey:'actualFlowLpm',value:10,unit:'L/min',quality:'GOOD',observedAtUtc:stamp}],diagnostics:null,warnings:[],review:null,engineState:'ARCHIVE_NOT_CONFIGURED',nativeSequence:null};
const snapshot:Snapshot={schemaVersion:'dashboard-1',generatedAtUtc:stamp,upstreamState:'CONNECTED',sourceMode:'EMULATORS',message:null,devices:[device],inference:{state:'NOT_REGISTERED',message:'No model'}};
describe('honest bounded UI data',()=>{
 describe('SHADOW equipment diagnostics',()=>{
  const runId='b8e088cc-712a-4b43-ae5a-9fc49b98ab6b';
  const frameRef={deviceId:'d1',runId,sequence:'12',deviceStateVersion:1,modeId:'PRODUCTION',observedAtUtc:stamp};
  const validUntilUtc='2026-10-22T00:00:03Z';
  const diagnosis={schemaVersion:'equipment-diagnosis-1',diagnosisId:'d-12',modelVersion:'equipment-rca-rules-v1',
   featureSchemaVersion:'equipment-rca-features-1',frameRef,state:'READY',faultClass:'SENSOR_FAULT',faultConfidence:null,
   evidence:[{featureId:'badMeasurementCount',value:1,unit:'count'}],reason:null,validUntilUtc};
  const advisory={schemaVersion:'control-advisory-1',mode:'SHADOW',policyVersion:'equipment-guardrails-v1',proposalId:'a-12',
   diagnosisRef:'d-12',frameRef,state:'EVALUATION_ONLY',action:{kind:'VERIFY_SENSOR',procedureId:'verify-instrument-reading'},
   expectedEffect:null,evidence:[],reason:'REVIEW_ONLY',validUntilUtc};
  const observations=[{...device.observations[0],observationId:`${runId}:12:actualFlowLpm`,deviceId:'d1',
   modeId:'PRODUCTION',deviceStateVersion:1,receivedAtUtc:stamp,value:null,quality:'MISSING'}];
  const earlyWarning={modelVersion:'flow-trend-v1',state:'WARMING',observedAtUtc:null,sampleCount:0,
   score:null,warning:false,reason:'WARMUP',evidence:null};
  const flowForecast={schemaVersion:'flow-forecast-1',modelVersion:'flow-risk-logistic-v1',mode:'SHADOW',state:'READY',
   observedAtUtc:stamp,riskScore:0.72,threshold:0.65,reason:null,
   evidence:[{featureId:'pressureDeltaKpa',value:-5,unit:'kPa',contribution:0.25}]};
  const base={enabled:false,evaluation:'UNAVAILABLE',issues:[],earlyWarning,flowForecast};
  function parsed(equipmentDiagnosis:unknown,controlAdvisory:unknown){
   return parseSnapshot({...snapshot,devices:[{...device,observations,connection:{state:'CONNECTED',lastReceivedAtUtc:stamp,lastSequence:12},
    diagnostics:{...base,equipmentDiagnosis,controlAdvisory}}]});
  }
  const project=(equipmentDiagnosis:unknown,controlAdvisory:unknown)=>parsed(equipmentDiagnosis,controlAdvisory).devices[0].diagnostics;
  const noAction={...advisory,state:'NO_ACTION',reason:'NORMAL_OPERATION',proposalId:null,action:null};
  const blocked={...noAction,state:'BLOCKED',reason:'INSUFFICIENT_EVIDENCE'};
  const inspections=[
   ['VALVE_TRACKING_FAULT','INSPECT_VALVE','review-valve-travel'],
   ['SUPPLY_PRESSURE_FAULT','INSPECT_SUPPLY','review-supply-pressure'],
   ['SENSOR_FAULT','VERIFY_SENSOR','verify-instrument-reading'],
   ['DOWNSTREAM_LOAD_CHANGE','CHECK_LOAD','review-downstream-load'],
  ] as const;
  const outcomes=[
   ...inspections.map(([faultClass,kind,procedureId])=>({faultClass,expected:{...advisory,action:{kind,procedureId}}})),
   {faultClass:'NORMAL_STEADY',expected:noAction},
   {faultClass:'NORMAL_SETPOINT_TRANSIENT',expected:noAction},
   {faultClass:'UNRESOLVED',expected:blocked},
  ];
  it.each(outcomes)('preserves the diagnosis and forecasts but accepts only the matching advisory for $faultClass',({faultClass,expected})=>{
   const equipmentDiagnosis={...diagnosis,faultClass};
   const preserved={...base,equipmentDiagnosis};
   expect(project(equipmentDiagnosis,expected)).toEqual({...preserved,controlAdvisory:expected});
   const swappedReason=expected.reason==='NORMAL_OPERATION'?'INSUFFICIENT_EVIDENCE':'NORMAL_OPERATION';
   expect(project(equipmentDiagnosis,{...expected,reason:swappedReason})).toEqual(preserved);
   expect(project(equipmentDiagnosis,{...expected,proposalId:expected.proposalId?null:'a-12'})).toEqual(preserved);
   for(const {expected:other} of outcomes){
    if(other!==expected)expect(project(equipmentDiagnosis,other)).toEqual(preserved);
   }
   for(const [,kind,procedureId] of inspections){
    if(!expected.action||kind===expected.action.kind)continue;
    expect(project(equipmentDiagnosis,{...expected,action:{...expected.action,procedureId}})).toEqual(preserved);
    expect(project(equipmentDiagnosis,{...expected,action:{...expected.action,kind}})).toEqual(preserved);
   }
  });
  it('independently rejects an unsafe advisory or mismatched diagnosis',()=>{
   expect(project(diagnosis,{...advisory,action:{...advisory.action,delta:1}})).toEqual({...base,equipmentDiagnosis:diagnosis});
   expect(project(diagnosis,{...advisory,diagnosisRef:'d-11'})).toEqual({...base,equipmentDiagnosis:diagnosis});
   expect(project({...diagnosis,frameRef:{...frameRef,sequence:'11'}},advisory)).toEqual(base);
   expect(project({...diagnosis,validUntilUtc:stamp},advisory)).toEqual(base);
   const warming={...diagnosis,state:'WARMING',validUntilUtc:null,faultClass:null,evidence:[],reason:'WARMUP'};
   expect(project(warming,advisory)).toEqual({...base,equipmentDiagnosis:warming});
   const live=parsed(diagnosis,advisory);
   const [selected]=live.devices;
   expect(currentEquipmentDiagnosis(live,selected,Date.parse(stamp),true,false)).toEqual(diagnosis);
   expect(currentEquipmentDiagnosis(live,selected,Date.parse(stamp),false,false)).toBeUndefined();
   expect(currentEquipmentDiagnosis(live,selected,Date.parse(stamp),true,true)).toBeUndefined();
   expect(currentEquipmentDiagnosis(live,selected,Date.parse(validUntilUtc),true,false)).toBeUndefined();
  });
 });
 it('distinguishes an actual zero, missing or absent tags, stale data and restored receipts',()=>{
  const now = Date.parse(stamp);
  const zero = {...device.observations[0], value:0};
  expect(formatValue(zero.value)).toBe('0');
  expect(tagState(snapshot,device,zero,now,true)).toBe('CURRENT');
  expect(tagState(snapshot,device,zero,now+3000,true)).toBe('HISTORY');
  expect(tagState(snapshot,device,undefined,now,true)).toBe('ABSENT');
  expect(tagState(snapshot,device,{...zero,value:null,quality:'MISSING'},now,true)).toBe('MISSING');
  expect(tagState(snapshot,device,{...zero,quality:'BAD'},now,true)).toBe('BAD');
  expect(tagState({...snapshot,sourceMode:'FIXTURES'},device,zero,now,true)).toBe('FIXTURE');
  const restored:Device = {...device,connection:{state:'DISCONNECTED'},ingestion:{archiveEnabled:true,
   lastCommittedSequence:0,lastObservedAtUtc:stamp,pendingBatches:null,observedLagMs:0,
   collectionStatus:{collectorMode:'ISOLATED',declaredOrigin:'SYNTHETIC',receiptProvenance:'RESTORED',
    lastReceivedAtUtc:stamp,receivedAgeMs:null,freshness:'RESTORED',validUntilUtc:null,lastCommittedAtUtc:stamp,
    pendingBatches:null,workerStatus:'RUNNING',workerReason:null}}};
  expect(tagState(snapshot,restored,{...zero,quality:'STALE'},now,true)).toBe('RESTORED');
 });
 it('expires collection evidence and retains historical timestamps',()=>{
  const row:Device={...device,ingestion:{archiveEnabled:true,lastCommittedSequence:0,lastObservedAtUtc:stamp,observedLagMs:0,pendingBatches:0,
   collectionStatus:{collectorMode:'ISOLATED',declaredOrigin:'SYNTHETIC',receiptProvenance:'ACCEPTED',
    lastReceivedAtUtc:stamp,receivedAgeMs:0,freshness:'CURRENT',validUntilUtc:'2026-10-22T00:00:01Z',
    lastCommittedAtUtc:stamp,pendingBatches:0,workerStatus:'RUNNING',workerReason:null}}};
  expect(collectionEvidence(snapshot,row,Date.parse(stamp),true)?.pendingBatches).toBe(0);
  expect(collectionEvidence(snapshot,row,Date.parse(stamp)+1000,true)).toMatchObject({freshness:'STALE',pendingBatches:null,lastReceivedAtUtc:stamp});
  expect(collectionEvidence(snapshot,row,Date.parse(stamp),false)).toMatchObject({freshness:'UNAVAILABLE',pendingBatches:null,lastCommittedAtUtc:stamp});
  expect(collectionEvidence(snapshot,device,Date.parse(stamp),true)).toBeNull();
  expect(collectionEvidence({...snapshot,sourceMode:'FIXTURES'},row,Date.parse(stamp),true)?.freshness).toBe('UNAVAILABLE');
  expect(()=>parseSnapshot({...snapshot,devices:[{...row,ingestion:{...row.ingestion,
    collectionStatus:{...row.ingestion?.collectionStatus,pendingBatches:false}}}]})).toThrow('수집 근거');
 });
 it('expires at three seconds and never treats GOOD alone as current',()=>{const now=Date.parse(stamp);expect(isCurrent(snapshot,device,now+1000)).toBe(true);expect(isCurrent(snapshot,device,now+3000)).toBe(false);expect(isCurrent(snapshot,device,now,false)).toBe(false);expect(observationCurrent(snapshot,device,device.observations[0],now,false)).toBe(false);expect(observationCurrent({...snapshot,upstreamState:'UNAVAILABLE'},device,device.observations[0],now)).toBe(false);expect(observationCurrent(snapshot,device,{...device.observations[0],quality:'STALE'},now)).toBe(false);});
 it('deduplicates observations, bounds 120 points and preserves invalid gaps',()=>{let h={};for(let i=0;i<140;i++){const at=new Date(Date.parse(stamp)+i*1000).toISOString();h=appendHistory(h,{...snapshot,generatedAtUtc:at,devices:[{...device,observations:[{...device.observations[0],observationId:`o${i}`,observedAtUtc:at,quality:i===139?'BAD':'GOOD'}]}]});}const next=appendHistory(h,{...snapshot,devices:[{...device,observations:[{...device.observations[0],observationId:'o139',observedAtUtc:new Date(Date.parse(stamp)+139000).toISOString()}]}]});expect(next.d1.actualFlowLpm).toHaveLength(120);expect(next.d1.actualFlowLpm.at(-1)?.v).toBeNull();expect(next.d1.actualFlowLpm.at(-2)?.v).toBe(10);});
 it('inserts nulls for stale values, gaps and a short transport interruption',()=>{const h=appendHistory({},snapshot);expect(h.d1.actualFlowLpm[0].v).toBe(10);const stopped=interruptHistory(h,Date.parse(stamp)+500);expect(stopped.d1.actualFlowLpm.at(-1)?.v).toBeNull();const at=new Date(Date.parse(stamp)+4000).toISOString();const resumed=appendHistory(h,{...snapshot,generatedAtUtc:at,devices:[{...device,observations:[{...device.observations[0],observationId:'o2',observedAtUtc:at}]}]});expect(resumed.d1.actualFlowLpm.map(p=>p.v)).toEqual([10,null,10]);expect(appendHistory({}, {...snapshot,generatedAtUtc:at}).d1.actualFlowLpm[0].v).toBeNull();expect(appendHistory(h,{...snapshot,devices:[{...device,deviceId:'d2'}]}).d1).toBeUndefined();});
 it('keeps selection inside filters and source results',()=>{const other={...device,deviceId:'d2',moduleId:'m2'};expect(selectDevice([device,other],'d1','all','m2')?.deviceId).toBe('d2');expect(selectDevice([],'d1','all','')).toBeUndefined();});
 it('bounds native flow evidence and removes source run identity while preserving zero values',()=>{
  const flow={state:'READY',observedAtUtc:stamp,sampleCount:32,meanAbsoluteDeviationLpm:0,reason:null,sourceRunId:'run-private-1'};
  const parsed=parseSnapshot({...snapshot,devices:[{...device,nativeSequence:0,nativeFlow:flow}]});
  expect(parsed.devices[0].nativeSequence).toBe(0);
  expect(parsed.devices[0].nativeFlow).toEqual({state:'READY',observedAtUtc:stamp,sampleCount:32,meanAbsoluteDeviationLpm:0,reason:null});
  for(const invalid of [
   {...flow,state:'STARTING'}, {...flow,sampleCount:33}, {...flow,meanAbsoluteDeviationLpm:Infinity},
   {...flow,reason:'C:/private/archive'}, {...flow,observedAtUtc:'yesterday'}, {...flow,sourceRunId:'x'.repeat(129)},
  ])expect(()=>parseSnapshot({...snapshot,devices:[{...device,nativeFlow:invalid}]})).toThrow();
 });
 it('preserves valid local flow evidence and rejects unusable scores or unbounded fields',()=>{
  const evidence={currentErrorLpm:0,projectedErrorLpm:0,slopeLpmPerSecond:0,limitLpm:5,horizonSeconds:10};
  const ready={modelVersion:'flow-trend-v1',state:'READY',observedAtUtc:stamp,sampleCount:8,score:0,warning:false,reason:null,evidence};
  const warming={...ready,state:'WARMING',observedAtUtc:null,sampleCount:0,score:null,reason:'WARMUP',evidence:null};
  const parseWarning=(earlyWarning:unknown)=>parseSnapshot({...snapshot,devices:[{...device,
   diagnostics:{evaluation:'NORMAL',enabled:true,issues:[],earlyWarning}}]}).devices[0].diagnostics?.earlyWarning;
  expect(parseWarning(ready)).toEqual(ready);
  expect(parseWarning(warming)).toEqual(warming);
  for(const invalid of [
   {...ready,observedAtUtc:null},{...ready,evidence:null},{...ready,score:NaN},{...ready,score:1.01},
   {...ready,score:-0.01},{...ready,sampleCount:65},{...ready,evidence:{...evidence,limitLpm:0}},
   {...ready,evidence:{...evidence,horizonSeconds:Infinity}},{...ready,extra:true},
   {...warming,score:0},{...warming,warning:true},{...warming,reason:'UNKNOWN_CAUSE'},
  ])expect(()=>parseWarning(invalid)).toThrow('유량 조기 경보 형식 오류');
 });
 it('validates and bounds SHADOW forecasts without discarding legacy device data',()=>{
  const ready={schemaVersion:'flow-forecast-1',modelVersion:'flow-risk-logistic-v1',mode:'SHADOW',state:'READY',
   observedAtUtc:stamp,riskScore:0,threshold:0.65,reason:null,evidence:[
    {featureId:'pressureDeltaKpa',value:-5,unit:'kPa',contribution:0.25},
    {featureId:'currentErrorLpm',value:0,unit:'L/min',contribution:-0.5},
   ]};
  const warming={...ready,state:'WARMING',observedAtUtc:null,riskScore:null,threshold:0.65,evidence:[],reason:'WARMUP'};
  const earlyWarning={modelVersion:'flow-trend-v1',state:'WARMING',observedAtUtc:null,sampleCount:0,
   score:null,warning:false,reason:'WARMUP',evidence:null};
  const diagnostics={evaluation:'NORMAL',enabled:true,issues:[],earlyWarning};
  function parseForecast(flowForecast: unknown){
   return parseSnapshot({...snapshot,devices:[{...device,diagnostics:{...diagnostics,flowForecast}}]}).devices[0];
  }
  expect(parseForecast(ready).diagnostics).toEqual({...diagnostics,flowForecast:ready});
  expect(parseForecast(warming).diagnostics).toEqual({...diagnostics,flowForecast:warming});
  for(const invalid of [null,{...ready,modelVersion:'unknown'},{...ready,mode:'ACTIVE'},
   {...ready,observedAtUtc:null},{...ready,riskScore:NaN},{...ready,threshold:1.01},
   {...ready,evidence:[]},{...ready,evidence:[ready.evidence[0],ready.evidence[0]]},
   {...ready,evidence:[{...ready.evidence[0],unit:'bar'}]},
   {...ready,evidence:[{...ready.evidence[0],contribution:Infinity}]},
   {...warming,evidence:ready.evidence},{...warming,riskScore:0},{...warming,reason:null},
  ]){
   const parsed=parseForecast(invalid);
   expect(parsed.diagnostics).toEqual(diagnostics);
   expect(parsed.observations).toEqual(device.observations);
  }
 });
 it('revokes only the captured SHADOW source that stopped before another ready snapshot',()=>{
  const ready:FlowForecast={schemaVersion:'flow-forecast-1',modelVersion:'flow-risk-logistic-v1',mode:'SHADOW',
   state:'READY',observedAtUtc:stamp,riskScore:0.34,threshold:0.6,reason:null,
   evidence:[{featureId:'currentErrorLpm',value:0.1,unit:'L/min',contribution:0.3}]};
  const source=(deviceId:string,run:number):Device=>({...device,deviceId,
   observations:[{...device.observations[0],observationId:`00000000-0000-0000-0000-00000000000${run}:1:actualFlowLpm`}],
   diagnostics:{evaluation:'NORMAL',enabled:true,issues:[],flowForecast:ready}});
  const first=source('d1',1),other=source('d2',2),replacement=source('d1',3);
  const connected={...snapshot,devices:[first,other]};
  const now=Date.parse(stamp);
  const captured=advanceForecastSources(emptyForecastSources,connected,now);
  expect(captured.get('d1')).toBeDefined();
  expect(advanceForecastSources(captured,connected,now).get('d1')).toBe(captured.get('d1'));

  const sourceOffline={...connected,devices:[{...first,connection:{state:'DISCONNECTED'}},other]};
  const interrupted=advanceForecastSources(captured,sourceOffline,now);
  const recovered=advanceForecastSources(interrupted,connected,now);
  expect(interrupted.has('d1')).toBe(false);
  expect(recovered.get('d1')).toBeDefined();
  expect(recovered.get('d1')).not.toBe(captured.get('d1'));
  expect(recovered.get('d2')).toBe(captured.get('d2'));
  expect(advanceForecastSources(captured,{...connected,devices:[replacement,other]},now).get('d1'))
   .not.toBe(captured.get('d1'));

  const invalid:FlowForecast={...ready,state:'UNAVAILABLE',riskScore:null,reason:'INVALID_INPUT',evidence:[]};
  const withoutScore={...first,diagnostics:{evaluation:'NORMAL',enabled:true,issues:[],flowForecast:invalid}};
  const blocked=advanceForecastSources(captured,{...connected,devices:[withoutScore,other]},now);
  expect(advanceForecastSources(blocked,connected,now).get('d1')).not.toBe(captured.get('d1'));
  expect(blocked.get('d2')).toBe(captured.get('d2'));
 });
 it('keeps device histories isolated even when observation IDs match',()=>{const other={...device,deviceId:'d2',observations:[{...device.observations[0],value:99}]};const h=appendHistory({}, {...snapshot,devices:[device,other]});expect(h.d1.actualFlowLpm[0].v).toBe(10);expect(h.d2.actualFlowLpm[0].v).toBe(99);expect(parseSnapshot({...snapshot,devices:[{...device,diagnostics:{enabled:true,evaluation:'INSUFFICIENT_DATA',issues:[{signalKey:'actualFlowLpm',reasonCode:'GAP',message:'수신 간격'}]}}]}).devices[0].diagnostics?.evaluation).toBe('INSUFFICIENT_DATA');});
 it('rejects unsupported schemas and unbounded or nonnumeric data',()=>{expect(parseSnapshot(snapshot)).toEqual(snapshot);expect(()=>parseSnapshot({...snapshot,schemaVersion:'bad'})).toThrow();expect(()=>parseSnapshot({...snapshot,devices:Array(65).fill(device)})).toThrow();expect(()=>parseSnapshot({...snapshot,devices:[{...device,observations:[{...device.observations[0],value:Infinity}]}]})).toThrow();});
 it('rejects event dispositions that imply resolved causes',()=>{expect(()=>parseSnapshot({...snapshot,devices:[{...device,review:{events:[{disposition:'NORMAL'}]}}]})).toThrow();});
 it('rejects missing nested fields, duplicate signals, incorrect units and contract bounds',()=>{for(const change of [{connection:{}},{ingestion:{}},{diagnostics:{}},{observations:[device.observations[0],device.observations[0]]},{observations:[{...device.observations[0],unit:'kg'}]},{observations:[{...device.observations[0],value:null}]},{observations:[{...device.observations[0],observedAtUtc:'October 22, 2026'}]}])expect(()=>parseSnapshot({...snapshot,devices:[{...device,...change}]})).toThrow();expect(()=>parseSnapshot({...snapshot,devices:Array.from({length:33},(_,i)=>({...device,deviceId:`d${i}`}))})).toThrow();});
});
