export interface PacketMetadata {
  sequenceId?:number;
  riskScore?:number;
  bytesBase64?:string;
  sha256?:string;
  previousHash?:string;
  precedingHash?:string;
}
export interface Observation { observationId:string; signalKey:string; value:number|null; unit:string; observedAtUtc:string; receivedAtUtc?:string; quality:string; packet?:PacketMetadata; thresholds?:readonly [number,number] }
export interface ReviewEvent {eventId:number; disposition:'UNRESOLVED'; startAtUtc:string; lastAtUtc:string; peakDeviationLpm:number; sampleCount:number; endReason:string|null; relatedSignalKeys:string[]}
export interface Review {algorithmVersion:string; state:string; observedAtUtc:string|null; rawErrorLpm:number|null; trendErrorLpm:number|null; contextReason:string|null; eventCount:number; omittedEventCount:number; events:ReviewEvent[]}
export interface CollectionStatus {
  collectorMode:'SHARED'|'ISOLATED'|'FIXTURE';
  declaredOrigin:'SYNTHETIC';
  receiptProvenance:'ACCEPTED'|'RESTORED'|'NONE';
  lastReceivedAtUtc:string|null;
  receivedAgeMs:number|null;
  freshness:'CURRENT'|'STALE'|'RESTORED'|'NO_RECEIPT'|'UNAVAILABLE';
  validUntilUtc:string|null;
  lastCommittedAtUtc:string|null;
  pendingBatches:number|null;
  workerStatus:'RUNNING'|'RESTARTING'|'FAILED'|'UNAVAILABLE'|'NOT_APPLICABLE';
  workerReason:'ARCHIVE_IDENTITY_MISMATCH'|'WORKER_UNAVAILABLE'|null;
}
export interface NativeFlowEvidence {state:'READY'|'WARMING'|'RECOVERING'|'UNAVAILABLE';observedAtUtc:string|null;sampleCount:number;meanAbsoluteDeviationLpm:number|null;reason:'ARCHIVE_UNAVAILABLE'|'NATIVE_HOST_UNAVAILABLE'|'REPLAY_WINDOW_INCOMPLETE'|'SOURCE_RUN_CHANGED'|'SOURCE_STALE'|'UPSTREAM_UNAVAILABLE'|null}
export type FlowEarlyWarningReason = 'WARMUP'|'INVALID_INPUT'|'DISCONTINUITY'|'INACTIVE';
type FlowEarlyWarningEvidence = {
  currentErrorLpm:number;
  projectedErrorLpm:number;
  slopeLpmPerSecond:number;
  limitLpm:number;
  horizonSeconds:number;
};
export type FlowEarlyWarning = {modelVersion:'flow-trend-v1';sampleCount:number} & (
  | {state:'READY';observedAtUtc:string;score:number;warning:boolean;reason:null;evidence:FlowEarlyWarningEvidence}
  | {state:'WARMING'|'UNAVAILABLE';observedAtUtc:string|null;score:null;warning:false;reason:FlowEarlyWarningReason|null;evidence:null}
);
export const flowForecastFeatures = {
  currentErrorLpm:{unit:'L/min',label:'현재 유량 편차'},
  errorSlopeLpmPerSecond:{unit:'L/min/s',label:'편차 변화율'},
  meanAbsoluteErrorLpm:{unit:'L/min',label:'평균 절대 편차'},
  pressureDeltaKpa:{unit:'kPa',label:'공급 압력 변화'},
  valveTrackingErrorPct:{unit:'%',label:'밸브 추종 편차'},
} as const;
const flowForecastReasons = ['WARMUP','INVALID_INPUT','INACTIVE','CONFIGURATION_INVALID',
  'MODEL_UNAVAILABLE','MODEL_HASH_MISMATCH','MODEL_INVALID','SCORING_FAILED'] as const;
export type FlowForecastReason = typeof flowForecastReasons[number];
type FlowForecastEvidence = {featureId:keyof typeof flowForecastFeatures;value:number;unit:string;contribution:number};
export type FlowForecast = {schemaVersion:'flow-forecast-1';modelVersion:'flow-risk-logistic-v1';mode:'SHADOW'} & (
  | {state:'READY';observedAtUtc:string;riskScore:number;threshold:number;reason:null;evidence:FlowForecastEvidence[]}
  | {state:'WARMING'|'UNAVAILABLE';observedAtUtc:string|null;riskScore:null;threshold?:number|null;reason:FlowForecastReason;evidence:[]}
);
export const equipmentFaults = ['VALVE_TRACKING_FAULT','SUPPLY_PRESSURE_FAULT','SENSOR_FAULT',
  'DOWNSTREAM_LOAD_CHANGE','NORMAL_SETPOINT_TRANSIENT','NORMAL_STEADY','UNRESOLVED'] as const;
export const equipmentFeatures = {
  flowErrorLpm:{label:'유량 편차',unit:'L/min'},flowDeltaLpm:{label:'유량 변화',unit:'L/min'},
  pressureDeltaKpa:{label:'공급 압력 변화',unit:'kPa'},valveCommandDeltaPct:{label:'밸브 명령 변화',unit:'%'},
  valveTrackingErrorPct:{label:'밸브 추종 편차',unit:'%'},setpointDeltaLpm:{label:'설정 유량 변화',unit:'L/min'},
  badMeasurementCount:{label:'품질 이상 신호 수',unit:'count'},
} as const;
const shadowInspections = {
  VALVE_TRACKING_FAULT:{kind:'INSPECT_VALVE',procedureId:'review-valve-travel'},
  SUPPLY_PRESSURE_FAULT:{kind:'INSPECT_SUPPLY',procedureId:'review-supply-pressure'},
  SENSOR_FAULT:{kind:'VERIFY_SENSOR',procedureId:'verify-instrument-reading'},
  DOWNSTREAM_LOAD_CHANGE:{kind:'CHECK_LOAD',procedureId:'review-downstream-load'},
} as const;
type ShadowInspection = typeof shadowInspections[keyof typeof shadowInspections];
export const shadowInspectionKinds = Object.values(shadowInspections).map(({kind})=>kind);
const equipmentReasons = ['WARMUP','DISCONTINUITY','INACTIVE','INVALID_FRAME','MISSING_INPUT','SIGNAL_QUALITY',
  'UNAPPROVED_SETPOINT','INSUFFICIENT_EXCITATION','AMBIGUOUS'] as const;
type EquipmentFrameRef = {deviceId:string;runId:string;sequence:string;deviceStateVersion:number;modeId:string;observedAtUtc:string};
type EquipmentEvidence = {featureId:keyof typeof equipmentFeatures;value:number;unit:string};
export type EquipmentDiagnosis = {schemaVersion:'equipment-diagnosis-1';diagnosisId:string;modelVersion:'equipment-rca-rules-v1';
  featureSchemaVersion:'equipment-rca-features-1';frameRef:EquipmentFrameRef;faultConfidence:null} & (
  | {state:'READY';faultClass:typeof equipmentFaults[number];evidence:EquipmentEvidence[];reason:string|null;validUntilUtc:string}
  | {state:'WARMING'|'UNAVAILABLE';faultClass:null;evidence:[];reason:string;validUntilUtc:null}
);
export type ControlAdvisory = {schemaVersion:'control-advisory-1';mode:'SHADOW';policyVersion:'equipment-guardrails-v1';
  diagnosisRef:string;frameRef:EquipmentFrameRef;expectedEffect:null;evidence:[];validUntilUtc:string} & (
  | {state:'EVALUATION_ONLY';proposalId:string;action:ShadowInspection;reason:'REVIEW_ONLY'}
  | {state:'NO_ACTION';proposalId:null;action:null;reason:'NORMAL_OPERATION'}
  | {state:'BLOCKED';proposalId:null;action:null;reason:'INSUFFICIENT_EVIDENCE'}
);
export interface Device {deviceId:string;equipmentId:string|null;moduleId:string|null;connection:{state:string;lastReceivedAtUtc?:string;acceptedBatches?:number;rejectedBatches?:number;droppedBatches?:number;droppedPackets?:number;reasonCode?:string;pollLatencyMs?:number}|null;ingestion:{archiveEnabled:boolean;lastCommittedSequence:number|null;lastObservedAtUtc:string|null;pendingBatches:number|null;observedLagMs:number|null;acceptedSignalValues?:number;collectionStatus?:CollectionStatus}|null;observations:Observation[];diagnostics:{evaluation:string;enabled:boolean;issues:{signalKey:string;reasonCode:string;message:string}[];earlyWarning?:FlowEarlyWarning;flowForecast?:FlowForecast;equipmentDiagnosis?:EquipmentDiagnosis;controlAdvisory?:ControlAdvisory}|null;warnings:{id:string;state:string;createdAtUtc:string}[];review:Review|null;engineState:string;nativeSequence:number|null;nativeFlow?:NativeFlowEvidence|null}
export interface InferenceStatus {
  state:'NOT_REGISTERED'|'ACTIVE';
  message:string;
  latencyMs?:number;
  confidence?:number;
  anomalyScore?:number;
  diagnosis?:{summary:string;tags:string[];attribution:{feature:string;importance:number}[]};
}
export interface Snapshot {schemaVersion:'dashboard-1';generatedAtUtc:string;upstreamState:'CONNECTED'|'UNAVAILABLE'|'CONFIGURATION_REQUIRED';sourceMode:'EMULATORS'|'FIXTURES'|'UNKNOWN';message:string|null;devices:Device[];inference:InferenceStatus}
const record=(v:unknown):v is Record<string,unknown>=>typeof v==='object'&&v!==null&&!Array.isArray(v);
const text=(v:unknown):v is string=>typeof v==='string'&&v.length<=512;
const identity=(v:unknown)=>typeof v==='string'&&/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(v);
const timestamp=(v:unknown):v is string=>typeof v==='string'&&/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(v)&&Number.isFinite(Date.parse(v));
const nullable=(v:unknown,test:(v:unknown)=>boolean)=>v===null||test(v);
const number=(v:unknown):v is number=>typeof v==='number'&&Number.isFinite(v);
const count=(v:unknown)=>number(v)&&Number.isSafeInteger(v)&&Number(v)>=0;
const ratio=(v:unknown)=>number(v)&&v>=0&&v<=1;
const hash=(v:unknown)=>typeof v==='string'&&/^[a-f0-9]{64}$/i.test(v);

const equipmentStamp=(v:unknown):v is string=>timestamp(v)&&v.length<=64&&/(?:Z|[+-]00:00)$/.test(v);
const equipmentSequence=(v:unknown)=>typeof v==='string'&&/^(?:0|[1-9][0-9]{0,18})$/.test(v)
  &&(v.length<19||v<='9223372036854775807');
const sameStamp=(a:unknown,b:string)=>timestamp(a)&&Date.parse(a)===Date.parse(b);

function equipmentFrame(value:unknown):value is EquipmentFrameRef {
  return record(value)&&Object.keys(value).length===6&&identity(value.deviceId)&&typeof value.runId==='string'
    &&/^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$/.test(value.runId)&&equipmentSequence(value.sequence)
    &&count(value.deviceStateVersion)&&Number(value.deviceStateVersion)<=2147483647&&equipmentStamp(value.observedAtUtc)
    &&(value.modeId==='PRODUCTION'||value.modeId==='SETUP'||value.modeId==='MAINTENANCE');
}

function coherentEquipmentFrame(frame:EquipmentFrameRef,device:Record<string,unknown>):boolean {
  const {connection,ingestion,observations}=device;
  if(frame.deviceId!==device.deviceId||!record(connection)||connection.state!=='CONNECTED'||!timestamp(connection.lastReceivedAtUtc)
    ||!Array.isArray(observations)||!observations.length)return false;
  const receipt=connection.lastReceivedAtUtc;
  if(Date.parse(receipt)<Date.parse(frame.observedAtUtc)
    ||Number.isSafeInteger(connection.lastSequence)&&String(connection.lastSequence)!==frame.sequence)return false;
  if(record(ingestion)&&(ingestion.lastObservedAtUtc!==null&&!sameStamp(ingestion.lastObservedAtUtc,frame.observedAtUtc)
    ||ingestion.lastCommittedRunId!=null&&(ingestion.lastCommittedRunId!==frame.runId
      ||String(ingestion.lastCommittedSequence)!==frame.sequence)))return false;
  return observations.every(row=>record(row)&&row.deviceId===frame.deviceId
    &&row.observationId===`${frame.runId}:${frame.sequence}:${row.signalKey}`&&row.modeId===frame.modeId
    &&row.deviceStateVersion===frame.deviceStateVersion&&sameStamp(row.observedAtUtc,frame.observedAtUtc)
    &&sameStamp(row.receivedAtUtc,receipt));
}

function validEquipmentDiagnosis(value:unknown,device:Record<string,unknown>,generatedAtUtc:string):value is EquipmentDiagnosis {
  if(!record(value)||Object.keys(value).length!==11||value.schemaVersion!=='equipment-diagnosis-1'||!identity(value.diagnosisId)
    ||value.modelVersion!=='equipment-rca-rules-v1'||value.featureSchemaVersion!=='equipment-rca-features-1'
    ||!equipmentFrame(value.frameRef)||!coherentEquipmentFrame(value.frameRef,device)||value.faultConfidence!==null
    ||!nullable(value.reason,reason=>equipmentReasons.includes(reason as typeof equipmentReasons[number]))
    ||!Array.isArray(value.evidence)||value.evidence.length>4)return false;
  if(value.state==='WARMING'||value.state==='UNAVAILABLE')return value.faultClass===null&&value.evidence.length===0
    &&value.reason!==null&&value.validUntilUtc===null;
  if(value.state!=='READY'||!equipmentFaults.includes(value.faultClass as typeof equipmentFaults[number])
    ||!equipmentStamp(value.validUntilUtc)||!value.evidence.length||value.frameRef.modeId!=='PRODUCTION')return false;
  const evidenceAge=Date.parse(value.validUntilUtc)-Date.parse(value.frameRef.observedAtUtc);
  if(evidenceAge<=0||evidenceAge>3000||Date.parse(value.validUntilUtc)<=Date.parse(generatedAtUtc))return false;
  const seen=new Set<string>();
  return value.evidence.every(item=>{
    if(!record(item)||Object.keys(item).length!==3||typeof item.featureId!=='string'||!Object.hasOwn(equipmentFeatures,item.featureId)
      ||seen.has(item.featureId)||!number(item.value)||item.unit!==equipmentFeatures[item.featureId as keyof typeof equipmentFeatures].unit)return false;
    seen.add(item.featureId);
    return true;
  });
}

function validControlAdvisory(value:unknown,diagnosis:EquipmentDiagnosis|undefined):value is ControlAdvisory {
  if(diagnosis?.state!=='READY'||!record(value)||Object.keys(value).length!==12||value.schemaVersion!=='control-advisory-1'
    ||value.mode!=='SHADOW'||value.policyVersion!=='equipment-guardrails-v1'||value.diagnosisRef!==diagnosis.diagnosisId
    ||!equipmentFrame(value.frameRef)||value.validUntilUtc!==diagnosis.validUntilUtc||value.expectedEffect!==null
    ||!Array.isArray(value.evidence)||value.evidence.length!==0)return false;
  const frame=value.frameRef;
  if(frame.deviceId!==diagnosis.frameRef.deviceId||frame.runId!==diagnosis.frameRef.runId||frame.sequence!==diagnosis.frameRef.sequence
    ||frame.deviceStateVersion!==diagnosis.frameRef.deviceStateVersion||frame.modeId!==diagnosis.frameRef.modeId
    ||frame.observedAtUtc!==diagnosis.frameRef.observedAtUtc)return false;
  const fault=diagnosis.faultClass;
  if(fault==='NORMAL_STEADY'||fault==='NORMAL_SETPOINT_TRANSIENT')return value.state==='NO_ACTION'
    &&value.reason==='NORMAL_OPERATION'&&value.proposalId===null&&value.action===null;
  if(fault==='UNRESOLVED')return value.state==='BLOCKED'
    &&value.reason==='INSUFFICIENT_EVIDENCE'&&value.proposalId===null&&value.action===null;
  const expected=shadowInspections[fault];
  return value.state==='EVALUATION_ONLY'&&frame.modeId==='PRODUCTION'&&value.reason==='REVIEW_ONLY'&&identity(value.proposalId)
    &&record(value.action)&&Object.keys(value.action).length===2
    &&value.action.kind===expected.kind&&value.action.procedureId===expected.procedureId;
}

function validFlowEarlyWarning(value:unknown):value is FlowEarlyWarning {
  if(!record(value)||Object.keys(value).length!==8||value.modelVersion!=='flow-trend-v1'||
    !count(value.sampleCount)||Number(value.sampleCount)>64||!nullable(value.observedAtUtc,timestamp))return false;
  if(value.state==='READY'){
    const evidence=value.evidence;
    return timestamp(value.observedAtUtc)&&ratio(value.score)&&typeof value.warning==='boolean'&&value.reason===null&&
      record(evidence)&&Object.keys(evidence).length===5&&
      number(evidence.currentErrorLpm)&&number(evidence.projectedErrorLpm)&&number(evidence.slopeLpmPerSecond)&&
      number(evidence.limitLpm)&&evidence.limitLpm>0&&number(evidence.horizonSeconds)&&evidence.horizonSeconds>0;
  }
  return (value.state==='WARMING'||value.state==='UNAVAILABLE')&&value.score===null&&value.evidence===null&&value.warning===false&&
    nullable(value.reason,reason=>reason==='WARMUP'||reason==='INVALID_INPUT'||reason==='DISCONTINUITY'||reason==='INACTIVE');
}

function validFlowForecast(value:unknown):value is FlowForecast {
  if(!record(value)||value.schemaVersion!=='flow-forecast-1'||value.modelVersion!=='flow-risk-logistic-v1'||value.mode!=='SHADOW'||
    !Array.isArray(value.evidence)||!nullable(value.observedAtUtc,timestamp)||
    Object.keys(value).some(key=>!['schemaVersion','modelVersion','mode','state','observedAtUtc','riskScore','threshold','reason','evidence'].includes(key)))return false;
  if(value.state!=='READY'){
    return (value.state==='WARMING'||value.state==='UNAVAILABLE')&&value.riskScore===null&&value.evidence.length===0&&
      (value.threshold===undefined||nullable(value.threshold,ratio))&&flowForecastReasons.includes(value.reason as FlowForecastReason);
  }
  if(!timestamp(value.observedAtUtc)||!ratio(value.riskScore)||!ratio(value.threshold)||value.reason!==null||
    value.evidence.length<1||value.evidence.length>3)return false;
  const seen = new Set<string>();
  return value.evidence.every(item=>{
    if(!record(item)||Object.keys(item).length!==4||typeof item.featureId!=='string'||
      !Object.hasOwn(flowForecastFeatures,item.featureId)||seen.has(item.featureId)||
      item.unit!==flowForecastFeatures[item.featureId as keyof typeof flowForecastFeatures].unit||
      !number(item.value)||!number(item.contribution))return false;
    seen.add(item.featureId);
    return true;
  });
}

function validInference(value:unknown):value is InferenceStatus {
  if(!record(value)||!text(value.message))return false;
  if(value.state==='NOT_REGISTERED')return true;
  if(value.state!=='ACTIVE'||('latencyMs' in value&&(!number(value.latencyMs)||value.latencyMs<0))||
    ('confidence' in value&&!ratio(value.confidence))||('anomalyScore' in value&&!ratio(value.anomalyScore)))return false;
  if(!('diagnosis' in value))return true;
  const diagnosis=value.diagnosis;
  return record(diagnosis)&&text(diagnosis.summary)&&Array.isArray(diagnosis.tags)&&diagnosis.tags.length<=8&&diagnosis.tags.every(text)&&
    Array.isArray(diagnosis.attribution)&&diagnosis.attribution.length<=32&&
    diagnosis.attribution.every(item=>record(item)&&text(item.feature)&&ratio(item.importance));
}

function validPacket(value:unknown):value is PacketMetadata {
  return record(value)&&(!('sequenceId' in value)||count(value.sequenceId))&&(!('riskScore' in value)||ratio(value.riskScore))&&
    (!('bytesBase64' in value)||(typeof value.bytesBase64==='string'&&value.bytesBase64.length>0&&
      value.bytesBase64.length<=5464&&value.bytesBase64.length%4===0&&/^[A-Za-z0-9+/]+={0,2}$/.test(value.bytesBase64)))&&
    ['sha256','previousHash','precedingHash'].every(key=>!(key in value)||hash(value[key]));
}
function validCollection(v:unknown):v is CollectionStatus {
  const oneOf=(value:unknown, choices:string[])=>typeof value==='string'&&choices.includes(value);
  return record(v)&&Object.keys(v).length===11&&
    oneOf(v.collectorMode,['SHARED','ISOLATED','FIXTURE'])&&v.declaredOrigin==='SYNTHETIC'&&
    oneOf(v.receiptProvenance,['ACCEPTED','RESTORED','NONE'])&&
    nullable(v.lastReceivedAtUtc,timestamp)&&nullable(v.lastCommittedAtUtc,timestamp)&&
    nullable(v.receivedAgeMs,count)&&nullable(v.pendingBatches,n=>count(n)&&Number(n)<=4095)&&
    oneOf(v.workerStatus,['RUNNING','RESTARTING','FAILED','UNAVAILABLE','NOT_APPLICABLE'])&&
    nullable(v.workerReason,reason=>oneOf(reason,['ARCHIVE_IDENTITY_MISMATCH','WORKER_UNAVAILABLE']))&&
    (v.freshness==='CURRENT'
      ? v.receiptProvenance==='ACCEPTED'&&count(v.receivedAgeMs)&&timestamp(v.validUntilUtc)&&timestamp(v.lastReceivedAtUtc)&&Date.parse(v.validUntilUtc)>Date.parse(v.lastReceivedAtUtc)
      : oneOf(v.freshness,['STALE','RESTORED','NO_RECEIPT','UNAVAILABLE'])&&v.validUntilUtc===null&&v.pendingBatches===null);
}
const quality=(v:unknown)=>['GOOD','BAD','MISSING','STALE'].includes(String(v));
const units:Record<string,string>={setpointFlowLpm:'L/min',actualFlowLpm:'L/min',supplyPressureKpa:'kPa',valveCommandPct:'%',valveFeedbackPct:'%',motorCurrentAmp:'A',temperatureC:'degC',cycleCount:'count'};
const nativeFlowStates=['READY','WARMING','RECOVERING','UNAVAILABLE'] as const;
const nativeFlowReasons=['ARCHIVE_UNAVAILABLE','NATIVE_HOST_UNAVAILABLE','REPLAY_WINDOW_INCOMPLETE','SOURCE_RUN_CHANGED','SOURCE_STALE','UPSTREAM_UNAVAILABLE'] as const;
function parseNativeFlow(value:unknown):NativeFlowEvidence|null {
  if(value===null)return null;
  if(!record(value)||Object.keys(value).some(key=>!['state','observedAtUtc','sampleCount','meanAbsoluteDeviationLpm','reason','sourceRunId'].includes(key))||
    !nativeFlowStates.includes(value.state as typeof nativeFlowStates[number])||!nullable(value.observedAtUtc,timestamp)||!count(value.sampleCount)||Number(value.sampleCount)>32||
    !nullable(value.meanAbsoluteDeviationLpm,v=>number(v)&&Number(v)>=0&&Number(v)<=100)||
    !nullable(value.reason,reason=>typeof reason==='string'&&nativeFlowReasons.includes(reason as typeof nativeFlowReasons[number]))||
    !nullable(value.sourceRunId,v=>typeof v==='string'&&v.length<=128))throw Error('네이티브 처리 상태 형식 오류');
  // Source run IDs are implementation evidence. Keep the dashboard contract
  // limited to values needed by the selected-module status surface.
  return {state:value.state as NativeFlowEvidence['state'],observedAtUtc:value.observedAtUtc as string|null,
    sampleCount:value.sampleCount as number,meanAbsoluteDeviationLpm:value.meanAbsoluteDeviationLpm as number|null,
    reason:value.reason as NativeFlowEvidence['reason']};
}
export function parseSnapshot(value:unknown):Snapshot {
  if(!record(value)||value.schemaVersion!=='dashboard-1'||!timestamp(value.generatedAtUtc)||!nullable(value.message,text)||!['CONNECTED','UNAVAILABLE','CONFIGURATION_REQUIRED'].includes(String(value.upstreamState))||!['EMULATORS','FIXTURES','UNKNOWN'].includes(String(value.sourceMode))||!Array.isArray(value.devices)||value.devices.length>32||!validInference(value.inference)) throw Error('지원하지 않는 대시보드 응답입니다.');
  const ids=new Set<string>();
  for(const d of value.devices){
    if(!record(d)||typeof d.deviceId!=='string'||!identity(d.deviceId)||ids.has(d.deviceId)||!nullable(d.equipmentId,identity)||!nullable(d.moduleId,identity)||!['RUNNING','UNAVAILABLE','ARCHIVE_NOT_CONFIGURED'].includes(String(d.engineState))||!nullable(d.nativeSequence,count)||!Array.isArray(d.observations)||d.observations.length>8||!Array.isArray(d.warnings)||d.warnings.length>32) throw Error('장비 데이터 형식을 확인할 수 없습니다.');
    ids.add(d.deviceId);
    if('nativeFlow' in d)parseNativeFlow(d.nativeFlow);
    const signals=new Set<string>();
    for(const o of d.observations) {
      if(!record(o)||!text(o.observationId)||!o.observationId||typeof o.signalKey!=='string'||!Object.hasOwn(units,o.signalKey)||signals.has(o.signalKey)||
        o.unit!==units[o.signalKey]||!quality(o.quality)||!timestamp(o.observedAtUtc)||('receivedAtUtc' in o&&!timestamp(o.receivedAtUtc))||
        !nullable(o.value,number)||(o.quality==='GOOD'&&o.value===null)||('packet' in o&&!validPacket(o.packet))||
        ('thresholds' in o&&(!Array.isArray(o.thresholds)||o.thresholds.length!==2||
          !number(o.thresholds[0])||!number(o.thresholds[1])||o.thresholds[0]>=o.thresholds[1])))throw Error('신호 데이터 형식을 확인할 수 없습니다.');
      signals.add(o.signalKey);
    }
    if(d.connection!==null&&(!record(d.connection)||!['CONNECTING','CONNECTED','DISCONNECTED','REJECTED','STALE'].includes(String(d.connection.state))||('lastReceivedAtUtc' in d.connection&&!nullable(d.connection.lastReceivedAtUtc,timestamp))||('droppedPackets' in d.connection&&!count(d.connection.droppedPackets))))throw Error('연결 상태 형식 오류');
    if(d.ingestion!==null&&(!record(d.ingestion)||typeof d.ingestion.archiveEnabled!=='boolean'||!nullable(d.ingestion.lastCommittedSequence,count)||!nullable(d.ingestion.lastObservedAtUtc,timestamp)||!nullable(d.ingestion.pendingBatches,count)||!nullable(d.ingestion.observedLagMs,v=>number(v)&&Number(v)>=0)))throw Error('보관 상태 형식 오류');
    if(record(d.ingestion)&&'collectionStatus' in d.ingestion&&!validCollection(d.ingestion.collectionStatus))throw Error('수집 근거 형식 오류');
    if(d.diagnostics!==null&&(!record(d.diagnostics)||typeof d.diagnostics.enabled!=='boolean'||!['INSUFFICIENT_DATA','NORMAL','ANOMALOUS','UNAVAILABLE'].includes(String(d.diagnostics.evaluation))||!Array.isArray(d.diagnostics.issues)||d.diagnostics.issues.length>8||d.diagnostics.issues.some(i=>!record(i)||!text(i.signalKey)||!Object.hasOwn(units,i.signalKey)||!text(i.reasonCode)||!text(i.message))))throw Error('진단 상태 형식 오류');
    if(record(d.diagnostics)&&'earlyWarning' in d.diagnostics&&!validFlowEarlyWarning(d.diagnostics.earlyWarning))throw Error('유량 조기 경보 형식 오류');
    if(d.warnings.some(w=>!record(w)||!text(w.id)||!text(w.state)||!timestamp(w.createdAtUtc)))throw Error('경고 형식 오류');
    if(d.review!==null&&(!record(d.review)||d.review.algorithmVersion!=='flow-review-dotnet-dev-1'||!text(d.review.state)||!nullable(d.review.observedAtUtc,timestamp)||!nullable(d.review.rawErrorLpm,number)||!nullable(d.review.trendErrorLpm,number)||!nullable(d.review.contextReason,text)||!count(d.review.eventCount)||!count(d.review.omittedEventCount)||!Array.isArray(d.review.events)||d.review.events.length>32||d.review.events.some(e=>!record(e)||e.disposition!=='UNRESOLVED'||!count(e.eventId)||!timestamp(e.startAtUtc)||!timestamp(e.lastAtUtc)||!number(e.peakDeviationLpm)||!count(e.sampleCount)||!nullable(e.endReason,text)||!Array.isArray(e.relatedSignalKeys)||e.relatedSignalKeys.length>8||e.relatedSignalKeys.some(k=>typeof k!=='string'||!Object.hasOwn(units,k))))) throw Error('검토 근거 형식을 확인할 수 없습니다.');
  }
  const {generatedAtUtc,sourceMode,upstreamState} = value;
  const devices = value.devices.map((device:Record<string,unknown>)=>{
    const projected = 'nativeFlow' in device ? {...device,nativeFlow:parseNativeFlow(device.nativeFlow)} : device;
    const diagnostics = device.diagnostics;
    if(!record(diagnostics))return projected;
    const invalidForecast='flowForecast' in diagnostics&&!validFlowForecast(diagnostics.flowForecast);
    const hasEquipment='equipmentDiagnosis' in diagnostics||'controlAdvisory' in diagnostics;
    if(!invalidForecast&&!hasEquipment)return projected;
    const {equipmentDiagnosis,controlAdvisory,...existing}=diagnostics;
    if(invalidForecast)delete existing.flowForecast;
    if(hasEquipment&&sourceMode==='EMULATORS'&&upstreamState==='CONNECTED'
      &&validEquipmentDiagnosis(equipmentDiagnosis,device,generatedAtUtc)){
      existing.equipmentDiagnosis=equipmentDiagnosis;
      if(validControlAdvisory(controlAdvisory,equipmentDiagnosis))existing.controlAdvisory=controlAdvisory;
    }
    return {...projected,diagnostics:existing};
  });
  return {...value,devices} as unknown as Snapshot;
}
export const signalLabels:Record<string,string>={setpointFlowLpm:'설정 유량',actualFlowLpm:'실측 유량',supplyPressureKpa:'공급 압력',valveCommandPct:'밸브 명령',valveFeedbackPct:'밸브 피드백',motorCurrentAmp:'모터 전류',temperatureC:'온도',cycleCount:'사이클 수'};
export const fresh=(stamp:string,now:number)=>now-Date.parse(stamp)<3000&&now-Date.parse(stamp)>=-1000;
// Compare wire timestamps beyond Date.parse's millisecond precision on interval edges.
export function compareObservationTime(ms:number, stamp:string|undefined, boundary:string, edge=Date.parse(boundary)) {
  if (ms !== edge || !stamp || stamp === boundary) return ms - edge;
  const tail = (value:string) => (/\.(\d+)/.exec(value)?.[1] ?? '').slice(3).replace(/0+$/, '');
  const a = tail(stamp), b = tail(boundary);
  return a === b ? 0 : a < b ? -1 : 1;
}
export function currentEquipmentDiagnosis(snapshot:Snapshot|null,device:Device|undefined,now:number,transport:boolean,paused:boolean) {
  const diagnosis=device?.diagnostics?.equipmentDiagnosis;
  return diagnosis&&!paused&&isCurrent(snapshot,device,now,transport)&&fresh(diagnosis.frameRef.observedAtUtc,now)
    &&(diagnosis.state!=='READY'||now<Date.parse(diagnosis.validUntilUtc)) ? diagnosis : undefined;
}
function connectedSnapshot(snapshot:Snapshot|null,now:number,transport:boolean):boolean {
  return transport&&!!snapshot&&snapshot.upstreamState==='CONNECTED'&&snapshot.sourceMode!=='FIXTURES'&&fresh(snapshot.generatedAtUtc,now);
}
export function collectionEvidence(snapshot:Snapshot|null,device:Device|undefined,now:number,transport:boolean):CollectionStatus|null {
  const status=device?.ingestion?.collectionStatus;
  if(!status)return null;
  if(!connectedSnapshot(snapshot,now,transport))return {...status,freshness:'UNAVAILABLE',receivedAgeMs:null,validUntilUtc:null,pendingBatches:null};
  if(status.freshness!=='CURRENT')return status;
  const receipt=Date.parse(status.lastReceivedAtUtc!);
  if(device?.connection?.state!=='CONNECTED'||status.collectorMode==='FIXTURE'||now<receipt||now>=Date.parse(status.validUntilUtc!))
    return {...status,freshness:'STALE',validUntilUtc:null,pendingBatches:null};
  return {...status,receivedAgeMs:Math.max(status.receivedAgeMs!,now-receipt)};
}
export function isCurrent(snapshot:Snapshot|null,device:Device|undefined,now=Date.now(),transport=true):boolean {
  return connectedSnapshot(snapshot,now,transport)&&device?.connection?.state==='CONNECTED'&&
    (!device.ingestion?.collectionStatus||collectionEvidence(snapshot,device,now,transport)?.freshness==='CURRENT');
}
type ForecastSource = {runId:string|undefined};
export type ForecastSources = ReadonlyMap<string,ForecastSource>;
export const emptyForecastSources:ForecastSources = new Map();
const forecastSourceId = /^([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}):\d+:actualFlowLpm$/i;

export function advanceForecastSources(previous:ForecastSources,snapshot:Snapshot,stamp:number):ForecastSources {
  let sources:Map<string,ForecastSource>|undefined;
  for(const device of snapshot.devices){
    const forecast = device.diagnostics?.flowForecast;
    if(forecast?.state!=='READY'||!fresh(forecast.observedAtUtc,stamp)||!isCurrent(snapshot,device,stamp))continue;
    const observation = device.observations.find(item=>item.signalKey==='actualFlowLpm');
    const runId = observation && forecastSourceId.exec(observation.observationId)?.[1].toLowerCase();
    const source = previous.get(device.deviceId);
    sources ??= new Map();
    sources.set(device.deviceId,source&&source.runId===runId ? source : {runId});
  }
  return sources ?? emptyForecastSources;
}
export function observationCurrent(snapshot:Snapshot|null,device:Device|undefined,o:Observation,now=Date.now(),transport=true):boolean{return isCurrent(snapshot,device,now,transport)&&o.quality==='GOOD'&&o.value!==null&&fresh(o.observedAtUtc,now);}
export function tagState(snapshot:Snapshot|null,device:Device|undefined,observation:Observation|undefined,now:number,transport:boolean):
  'ABSENT'|'MISSING'|'BAD'|'CURRENT'|'RESTORED'|'FIXTURE'|'HISTORY' {
  if (!observation) return 'ABSENT';
  if (observation.quality==='MISSING'||observation.value===null) return 'MISSING';
  if (observation.quality==='BAD') return 'BAD';
  if (observationCurrent(snapshot,device,observation,now,transport)) return 'CURRENT';
  if (collectionEvidence(snapshot,device,now,transport)?.receiptProvenance==='RESTORED') return 'RESTORED';
  return snapshot?.sourceMode==='FIXTURES'?'FIXTURE':'HISTORY';
}
export interface Point {
  t:number;v:number|null;id:string;
  observedAtUtc?:string; thresholds?:Observation['thresholds']; unit?:string;
  quality?:Observation['quality']; receivedValue?:number|null; receivedAtUtc?:string;
  marker?:'gap'|'transport'; detectedAt?:number;
}
export type HistoryRange='all'|30|60;
export function historyWindow(points:readonly Point[],range:HistoryRange):readonly Point[]{
  if(range==='all'||!points.length)return points;
  const start=points[points.length-1].t-range*1000;
  return points.filter(point=>point.t>=start);
}
export type History=Record<string,Record<string,Point[]>>;
export function interruptHistory(history:History,now=Date.now()):History {
  return Object.fromEntries(Object.entries(history).map(([device,signals])=>[
    device,Object.fromEntries(Object.entries(signals).map(([signal,points])=>{
      const last=points.at(-1);
      if(!last||last.marker==='transport')return [signal,points];
      const marker:Point={t:Math.max(now,last.t+1),v:null,id:`transport:${now}`,marker:'transport',detectedAt:now};
      return [signal,[...points,marker].slice(-120)];
    })),
  ]));
}
export function appendHistory(history:History,snapshot:Snapshot):History {
  const next:History={};
  const at=Date.parse(snapshot.generatedAtUtc);
  for(const d of snapshot.devices){
    const series={...(history[d.deviceId]??{})};
    for(const o of d.observations){
      const points=series[o.signalKey]??[];
      const t=Date.parse(o.observedAtUtc);
      const previous=points.at(-1);
      const interruption=previous?.marker==='transport'?previous:undefined;
      const lastObservation=interruption?points.at(-2):previous;
      if(points.some(point=>!point.marker&&point.id===o.observationId)||(lastObservation&&t<=lastObservation.t))continue;
      const fixture=snapshot.upstreamState==='CONNECTED'&&snapshot.sourceMode==='FIXTURES'&&o.quality==='GOOD'&&fresh(o.observedAtUtc,at);
      const point:Point={t,v:fixture||observationCurrent(snapshot,d,o,at)?o.value:null,id:o.observationId,
        observedAtUtc:o.observedAtUtc,unit:o.unit,thresholds:o.thresholds,
        quality:o.quality,receivedValue:o.value,receivedAtUtc:o.receivedAtUtc};
      const gap:Point[]=[];
      let retained=points;
      if(interruption&&interruption.t>=t){
        // The browser's detection clock can lead the source clock. Preserve the
        // detection time, but put its line break before the resumed observation.
        retained=points.slice(0,-1);
        gap.push({...interruption,t:t-1});
      }else if(!interruption&&lastObservation&&t-lastObservation.t>2500){
        gap.push({t:t-1,v:null,id:`gap:${o.observationId}`,marker:'gap'});
      }
      series[o.signalKey]=[...retained,...gap,point].slice(-120);
    }
    next[d.deviceId]=series;
  }
  return snapshot.upstreamState==='UNAVAILABLE'?interruptHistory(next,at):next;
}
export function selectDevice(devices:Device[],id:string,filter:string,query:string):Device|undefined {const rows=filterDevices(devices,filter,query);return rows.find(d=>d.deviceId===id)??rows[0];}
export function filterDevices(devices:Device[],filter:string,query:string):Device[]{const q=query.toLocaleLowerCase();return devices.filter(d=>(filter==='all'||(filter==='archive'?d.ingestion?.archiveEnabled:d.connection?.state===filter))&&`${d.deviceId} ${d.equipmentId??''} ${d.moduleId??''} ${d.observations.map(o=>`${o.signalKey} ${signalLabels[o.signalKey]??''}`).join(' ')}`.toLocaleLowerCase().includes(q));}
export const formatValue=(value:number|null|undefined)=>value==null?'—':value.toLocaleString('ko-KR',{maximumFractionDigits:3});
export const time=(value:string|undefined|null)=>value&&Number.isFinite(Date.parse(value))?new Date(value).toLocaleTimeString('ko-KR',{hour12:false}):'수신 전';
