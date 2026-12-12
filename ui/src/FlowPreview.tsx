import {useEffect, useRef, useState} from 'react';

type Preview = {
  startTick: number;
  stepTicks: number;
  primary: (number | null)[];
  target: number[];
  reference: number[];
};

const format = (value: number|null) => value === null ? '결측' : value.toFixed(3);

export default function FlowPreview({data, onset, hz}: {data: Preview; onset: number; hz: number}) {
  const plot = useRef<HTMLCanvasElement>(null);
  const last = data.primary.length - 1;
  const [cursor, setCursor] = useState(last);
  const at = (tick: number) => (tick - data.startTick) / data.stepTicks;
  const seconds = (data.startTick + data.stepTicks * cursor - onset) / hz;

  useEffect(() => {
    const canvas = plot.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const values = data.primary.filter((v): v is number => v !== null);
    const low = Math.min(...values, ...data.reference, ...data.target);
    const high = Math.max(...values, ...data.reference, ...data.target);
    const middle = (low + high) / 2;
    const span = Math.max(1, high - low);
    const observer = new ResizeObserver(() => {
      const width = canvas.clientWidth;
      const height = canvas.clientHeight;
      const dpr = window.devicePixelRatio || 1;
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      const y = (value: number) => height / 2 - (value - middle) / span * (height - 16);
      function line(samples: (number | null)[], color: string, stepped = false) {
        if (!ctx) return;
        ctx.beginPath();
        ctx.lineWidth = stepped ? 1 : 1.5;
        ctx.strokeStyle = color;
        ctx.setLineDash(stepped ? [4,4] : []);
        let previous: number|null = null;
        samples.forEach((value, i) => {
          if (value !== null) {
            const x = width * i / last;
            if (previous === null) ctx.moveTo(x, y(value));
            else {
              if (stepped) ctx.lineTo(x, y(previous));
              ctx.lineTo(x, y(value));
            }
          }
          previous = value;
        });
        ctx.stroke();
      }
      line(data.target, '#a1a1aa', true);
      line(data.reference, '#a5b4fc');
      line(data.primary, '#38bdf8');
    });
    observer.observe(canvas);
    return () => observer.disconnect();
  }, [data, last]);

  const description = `${seconds.toFixed(1)}초, 주계 ${format(data.primary[cursor])}, 기준계 ${format(data.reference[cursor])}, 목표 ${format(data.target[cursor])} L/min`;
  return <section className="dl-preview" aria-label="유량 재생">
    <header>
      <h3>유량 추이 <small>L/min · {hz / data.stepTicks} Hz</small></h3>
      <div>
        <span>주계 <b>{format(data.primary[cursor])}</b></span>
        <span>기준계 <b>{format(data.reference[cursor])}</b></span>
        <span>목표 <b>{format(data.target[cursor])}</b></span>
      </div>
    </header>
    <div className="dl-plot">
      <canvas ref={plot} role="img" aria-label="주계와 기준계의 유량 추이 및 목표선. 시점 선택으로 각 값을 확인할 수 있습니다."/>
      <i style={{left: `${100 * at(onset) / last}%`}} aria-hidden="true"/>
      <i className="dl-cursor" style={{left: `${100 * cursor / last}%`}} aria-hidden="true"/>
      <input type="range" aria-label="계측 시점 선택" aria-valuetext={description}
        min={0} max={last} value={cursor} onChange={event=>setCursor(event.currentTarget.valueAsNumber)}/>
    </div>
    <div className="dl-axis"><span>{(data.startTick-onset)/hz} s</span><span style={{left: `${100 * at(onset) / last}%`}}>0 s</span>
      <output>선택 {seconds.toFixed(1)} s</output><span>+{((data.startTick+last*data.stepTicks-onset)/hz).toFixed(1)} s</span>
    </div>
  </section>;
}
