import {useLayoutEffect, useRef} from 'react';
import {Activity, TriangleAlert, X} from 'lucide-react';
import {signalLabels, type Observation, type Point} from './data';
import LiveSignalChart, {type IncidentMark} from './LiveSignalChart';

export function signalRange(reading?:Pick<Observation,'unit'|'thresholds'>) {
  return reading?.thresholds ? `기준 ${reading.thresholds.join(' – ')} ${reading.unit}` : '기준 미설정';
}

export type SignalOrigin = {
  deviceId:string;
  signal:string;
  points:readonly Point[];
  observation?:Observation;
  eventAt?:string;
};

export function fromMark(deviceId:string, signal:string, {point,incident}:IncidentMark, points:readonly Point[]):SignalOrigin {
  const observation = point?.observedAtUtc && point.unit && point.quality ? {
    observationId:point.id, observedAtUtc:point.observedAtUtc, receivedAtUtc:point.receivedAtUtc,
    signalKey:signal, unit:point.unit, thresholds:point.thresholds, quality:point.quality,
    value:point.receivedValue ?? point.v,
  } : undefined;
  return {deviceId,signal,points,observation,eventAt:incident.startAtUtc};
}

export function sourcePoint({signal,points,observation}:SignalOrigin) {
  if (!observation || observation.signalKey !== signal) return;
  return points.find(point => !point.marker && point.id === observation.observationId
    && point.observedAtUtc === observation.observedAtUtc);
}

export default function SignalOriginDialog({origin,onClose}:{origin:SignalOrigin;onClose:()=>void}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const el = dialog.current!;
    const trigger = document.activeElement;
    el.showModal();
    return () => {
      el.close();
      if (!trigger?.isConnected || document.activeElement === document.body) {
        document.getElementById('signal-chart-title')?.focus({preventScroll:true});
      }
    };
  },[]);
  const {signal,deviceId,observation,points,eventAt} = origin;
  const sample = sourcePoint(origin);
  const stamp = observation?.observedAtUtc;
  return <dialog ref={dialog} className="wb-origin" aria-labelledby="wb-origin-title"
    onCancel={event => {event.preventDefault();onClose();}} lang="ko">
    <header>
      <h2 id="wb-origin-title"><Activity size={18} aria-hidden="true"/>원본 신호 · {signalLabels[signal] ?? signal}</h2>
      <button className="wb-control" type="button" onClick={onClose}><X size={16} aria-hidden="true"/>닫기</button>
    </header>
    <p><code>{deviceId}</code> / <code>{signal}</code></p>
    {observation && stamp ? <>
      <div className="wb-origin-reading"><strong className="wb-mono">{observation.value ?? '—'} {observation.unit}</strong>
        <span className="wb-mono">{signalRange(observation)}</span></div>
      {sample?.v != null ? <>
        <div className="wb-origin-plot">
          <LiveSignalChart points={points} label={signalLabels[signal] ?? signal} unit={observation.unit}
            thresholds={observation.thresholds} incidents={[{startAtUtc:stamp,lastAtUtc:stamp}]}/>
        </div>
        <p className="wb-origin-legend"><i aria-hidden="true"/>{eventAt && eventAt !== stamp ? '이상 구간 내 관측 시점' : '선택한 관측 시점'}</p>
      </> : <p className="wb-origin-notice"><TriangleAlert aria-hidden="true" size={18}/>
        {sample ? '이 시점의 표본은 그래프에 표시할 수 없습니다. 수신 품질을 확인하세요.'
          : '그래프 보관 범위를 벗어난 표본입니다. 선택한 패킷의 원본 값만 표시합니다.'}</p>}
      <dl>
        {eventAt && eventAt !== stamp && <div><dt>이상 시작</dt><dd><time dateTime={eventAt}>{eventAt}</time></dd></div>}
        <div><dt>관측 시각</dt><dd><time dateTime={stamp}>{stamp}</time></dd></div>
        {observation.receivedAtUtc && <div><dt>수신 시각</dt><dd><time dateTime={observation.receivedAtUtc}>{observation.receivedAtUtc}</time></dd></div>}
        <div><dt>수신 품질</dt><dd><code>{observation.quality}</code></dd></div>
        <div><dt>관측 ID</dt><dd><code>{observation.observationId}</code></dd></div>
      </dl>
    </> : <p className="wb-origin-notice"><TriangleAlert aria-hidden="true" size={18}/>
      <span><time dateTime={eventAt}>{eventAt}</time>에 시작한 구간에 원본 관측이 없습니다. 보관 기록에서 해당 채널과 시각을 확인하세요.</span></p>}
  </dialog>;
}
