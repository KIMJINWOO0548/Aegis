import {describe, expect, it, vi} from 'vitest';
import {drawLiveSignal, incidentMarks} from './LiveSignalChart';

function recordingCanvas() {
  const context = {
    beginPath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    stroke: vi.fn(),
    clearRect: vi.fn(),
    setLineDash: vi.fn(),
    arc: vi.fn(),
    fill: vi.fn(),
  };
  return {context, canvas: context as unknown as CanvasRenderingContext2D};
}

describe('live signal Canvas', () => {
  it('uses only a retained sample in the incident, never a gap or the nearest unrelated reading', () => {
    const stamp = (n:number) => new Date(n).toISOString();
    const points = [
      {t:0,v:1,id:'before'}, {t:5,v:null,id:'gap',marker:'gap' as const},
      {t:6,v:0,id:'inside'}, {t:10,v:4,id:'after'},
    ];
    const incidents = [[2,4],[5,7],[15,20]].map(([a,b]) => ({startAtUtc:stamp(a),lastAtUtc:stamp(b)}));
    const marks = incidentMarks(points, incidents);
    expect(marks).toHaveLength(2);
    expect(marks[0].point).toBeUndefined();
    expect(marks[1].point).toBe(points[2]);
    const {canvas} = recordingCanvas();
    const drawn = drawLiveSignal(canvas, 118, 160, {points, incidents});
    expect(drawn?.map(mark => mark.x)).toEqual([29,69]);
  });

  it('does not equate different wire timestamps within one millisecond', () => {
    const startAtUtc='2026-01-01T00:00:00.1234567Z';
    const point={t:Date.parse(startAtUtc), observedAtUtc:'2026-01-01T00:00:00.1234568Z',v:1,id:'other'};
    expect(incidentMarks([point],[{startAtUtc,lastAtUtc:startAtUtc}])[0].point).toBeUndefined();
  });
  it('retains an isolated zero without joining it across a transport gap', () => {
    const {context, canvas} = recordingCanvas();
    drawLiveSignal(canvas, 400, 160, {points: [
      {t: 0, v: 0, id: 'zero'},
      {t: 1000, v: null, id: 'gap', marker: 'transport'},
      {t: 2000, v: 3, id: 'resumed'},
    ]});

    const signalStarts = context.moveTo.mock.calls.slice(2);
    const signalEnds = context.lineTo.mock.calls.slice(2);
    expect(signalStarts).toHaveLength(2);
    expect(signalEnds).toHaveLength(2);
    expect(signalStarts[0][1]).toBe(signalEnds[0][1]);
    expect(signalStarts[0][1]).toBeGreaterThan(signalStarts[1][1]);
  });

  it('uses configured thresholds and marks only incidents within the plot', () => {
    const {context, canvas} = recordingCanvas();
    drawLiveSignal(canvas, 400, 160, {
      points: [{t: 0, v: 1, id: 'first'}, {t: 1000, v: 2, id: 'second'}],
      thresholds: [0, 3],
      incidents: [
        {startAtUtc: new Date(1000).toISOString(), lastAtUtc: new Date(1000).toISOString()},
        {startAtUtc: new Date(2000).toISOString(), lastAtUtc: new Date(2000).toISOString()},
      ],
    });

    expect(context.setLineDash.mock.calls).toEqual([[[4, 4]], [[]]]);
    const [[, upper], [, lower], [, first], [markerX, markerTop]] = context.moveTo.mock.calls;
    const [, second] = context.lineTo.mock.calls[2];
    expect(upper).toBeLessThan(second);
    expect(lower).toBeGreaterThan(first);
    expect(context.lineTo.mock.calls.at(-1)?.[0]).toBe(markerX);
    expect(context.lineTo.mock.calls.at(-1)?.[1]).toBeGreaterThan(markerTop);
    expect(context.arc.mock.calls).toHaveLength(1);
    expect(context.arc.mock.calls[0].slice(0, 3)).toEqual([markerX, second, 2]);
  });
});
