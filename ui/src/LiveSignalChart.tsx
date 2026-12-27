import {memo, useEffect, useRef} from 'react';
import {compareObservationTime, formatValue, type Point} from './data';

type IncidentWindow = {startAtUtc: string; lastAtUtc: string; eventId?: number};
type SignalLayer = {
  points: readonly Point[];
  incidents?: readonly IncidentWindow[];
  thresholds?: readonly [lower: number, upper: number];
};
export type LivePointSource = {
  getPoints: () => readonly Point[];
  subscribe: (listener: () => void) => () => void;
};
export type IncidentMark = {incident:IncidentWindow; point?:Point};
type DrawnMark = IncidentMark & {x:number; y:number};
type LiveSignalChartProps = SignalLayer & {
  label: string; unit: string; liveSource?: LivePointSource;
  onInspect?:(mark:IncidentMark, points:readonly Point[])=>void;
};

const maxPlotSamples = 1024;
const maxIncidentMarks = 32;
const inset = 9;
const emptyIncidentWindows: readonly IncidentWindow[] = [];

export function incidentMarks(points:readonly Point[], incidents:readonly IncidentWindow[] = emptyIncidentWindows) {
  const marks:IncidentMark[] = [];
  if (!points.length) return marks;
  const first = Math.max(0, points.length - maxPlotSamples);
  for (const incident of incidents.slice(-maxIncidentMarks)) {
    const from = Date.parse(incident.startAtUtc), to = Date.parse(incident.lastAtUtc);
    if (!Number.isFinite(from) || !Number.isFinite(to) || from > points[points.length-1].t || to < points[first].t || from > to) continue;
    let left = first, right = points.length;
    while (left < right) {
      const mid = (left + right) >>> 1;
      if (compareObservationTime(points[mid].t,points[mid].observedAtUtc,incident.startAtUtc,from) < 0) left = mid + 1;
      else right = mid;
    }
    while (points[left]?.marker) left++;
    const sample = points[left];
    const point = sample && compareObservationTime(sample.t,sample.observedAtUtc,incident.lastAtUtc,to) <= 0 ? sample : undefined;
    marks.push({incident,point});
  }
  return marks;
}

export function drawLiveSignal(
  context: CanvasRenderingContext2D,
  width: number,
  height: number,
  {points, incidents = emptyIncidentWindows, thresholds}: SignalLayer,
) {
  context.clearRect(0, 0, width, height);
  if (!points.length || width <= inset * 2 || height <= inset * 2) return;

  const first = Math.max(0, points.length - maxPlotSamples);
  let min = Infinity;
  let max = -Infinity;
  for (let i = first; i < points.length; i++) {
    const {v} = points[i];
    if (v === null) continue;
    min = Math.min(min, v);
    max = Math.max(max, v);
  }
  if (!Number.isFinite(min) || !Number.isFinite(max)) return;

  const span = max > min ? max - min : Math.max(Math.abs(min) * 0.12, 0.4);
  // With no source limits, the dashed lines are display guides outside the observed range.
  const [lower, upper] = thresholds ?? [min - span * 0.1, max + span * 0.1];
  const scaleMin = Math.min(min, lower) - span * 0.14;
  const scaleMax = Math.max(max, upper) + span * 0.14;
  const bottom = height - inset;
  const right = width - inset;
  const start = points[first].t;
  const end = points[points.length - 1].t;
  const xScale = (right - inset) / Math.max(end - start, 1);
  const yScale = (bottom - inset) / (scaleMax - scaleMin);
  const xFor = (time: number) => start === end ? right : inset + (time - start) * xScale;
  const yFor = (value: number) => bottom - (value - scaleMin) * yScale;

  context.beginPath();
  context.strokeStyle = 'rgba(255,255,255,0.2)';
  context.lineWidth = 1;
  context.setLineDash([4, 4]);
  const upperY = yFor(upper);
  const lowerY = yFor(lower);
  context.moveTo(inset, upperY);
  context.lineTo(right, upperY);
  context.moveTo(inset, lowerY);
  context.lineTo(right, lowerY);
  context.stroke();

  context.beginPath();
  context.strokeStyle = '#38BDF8';
  context.lineWidth = 1.5;
  context.setLineDash([]);
  let segmentSize = 0;
  let previousTime = -Infinity;
  let previousX = 0;
  let previousY = 0;
  for (let i = first; i < points.length; i++) {
    const {t, v} = points[i];
    if (v === null || t - previousTime > 2500) {
      if (segmentSize === 1) context.lineTo(previousX + 1, previousY);
      segmentSize = 0;
    }
    if (v === null) continue;
    previousTime = t;
    previousX = xFor(t);
    previousY = yFor(v);
    if (segmentSize === 0) context.moveTo(previousX, previousY);
    else context.lineTo(previousX, previousY);
    segmentSize++;
  }
  if (segmentSize === 1) context.lineTo(previousX + 1, previousY);
  context.stroke();

  if (!incidents.length) return;
  const anomalyMarks = incidentMarks(points,incidents).map(({incident,point}) => ({
    incident,point,x:xFor(point?.t ?? Math.max(start,Date.parse(incident.startAtUtc))),
    y:point?.v == null ? inset + 3 : yFor(point.v),
  }));
  if (!anomalyMarks.length) return;

  context.beginPath();
  context.strokeStyle = '#EF4444';
  context.lineWidth = 1;
  for (const {x} of anomalyMarks) {
    context.moveTo(x, inset);
    context.lineTo(x, bottom);
  }
  context.stroke();

  context.beginPath();
  context.fillStyle = '#EF4444';
  for (const {x,y} of anomalyMarks) {
    context.moveTo(x + 2, y);
    context.arc(x, y, 2, 0, Math.PI * 2);
  }
  context.fill();
  return anomalyMarks;
}

function LiveSignalChart({points, label, unit, incidents, thresholds, liveSource, onInspect}: LiveSignalChartProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const drawn = useRef<{points:readonly Point[]; marks:DrawnMark[]} | null>(null);
  const layer = useRef<SignalLayer>({points, incidents, thresholds});
  const invalidate = useRef<(() => void) | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    const context = canvas?.getContext('2d');
    if (!canvas || !context) return;

    let {width, height} = canvas.getBoundingClientRect();
    let frame: number | null = null;
    const schedule = () => {
      if (frame !== null) return;
      frame = requestAnimationFrame(() => {
        frame = null;
        if (!width || !height) return;
        const density = Math.min(window.devicePixelRatio || 1, 2);
        const bufferWidth = Math.max(1, Math.round(width * density));
        const bufferHeight = Math.max(1, Math.round(height * density));
        if (canvas.width !== bufferWidth) canvas.width = bufferWidth;
        if (canvas.height !== bufferHeight) canvas.height = bufferHeight;
        context.setTransform(bufferWidth / width, 0, 0, bufferHeight / height, 0, 0);
        const marks = drawLiveSignal(context, width, height, layer.current);
        drawn.current = marks ? {points:layer.current.points,marks} : null;
      });
    };
    const observer = new ResizeObserver(([entry]) => {
      ({width, height} = entry.contentRect);
      schedule();
    });
    observer.observe(canvas);
    invalidate.current = schedule;
    schedule();

    return () => {
      invalidate.current = null;
      observer.disconnect();
      if (frame !== null) cancelAnimationFrame(frame);
    };
  }, []);

  useEffect(() => {
    function update() {
      layer.current = {points: liveSource?.getPoints() ?? points, incidents, thresholds};
      invalidate.current?.();
    }
    update();
    return liveSource?.subscribe(update);
  }, [points, incidents, thresholds, liveSource]);

  const latest = points.at(-1)?.v;
  const description = latest == null ? `${label} 시그널 · 현재 값 없음` : `${label} 시그널 · ${formatValue(latest)} ${unit}`;
  // Pointer hit testing uses the last painted frame, even if a new snapshot arrived.
  // The time links below the plot offer the same navigation by keyboard.
  return <canvas ref={canvasRef} className="live-signal-canvas" role="img" aria-label={description}
    onClick={onInspect && (event => {
      const frame = drawn.current;
      if (!frame) return;
      const x = event.clientX - event.currentTarget.getBoundingClientRect().left;
      const nearest = frame.marks.reduce((a,b) => Math.abs(b.x-x) < Math.abs(a.x-x) ? b : a);
      if (Math.abs(nearest.x-x) <= 22) onInspect(nearest,frame.points);
    })}
    style={{display: 'block', width: '100%', height: '100%'}}>{description}</canvas>;
}

export default memo(LiveSignalChart);
