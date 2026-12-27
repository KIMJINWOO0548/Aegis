import {describe, expect, it} from 'vitest';
import {fromMark, signalRange, sourcePoint} from './SignalOrigin';
import type {Point} from './data';

const observedAtUtc = '2026-01-01T00:00:00.1234567Z';
const incident = {startAtUtc:observedAtUtc,lastAtUtc:observedAtUtc};
const point:Point = {
  id:'raw', t:Date.parse(observedAtUtc), observedAtUtc, unit:'L/min',
  v:0, receivedValue:0, quality:'GOOD', thresholds:[0,10],
};
const origin = fromMark('module-01','actualFlowLpm',{point,incident},[point]);

describe('original signal inspection', () => {
  it('preserves zero, wire precision, and the limits of the captured sample', () => {
    expect(sourcePoint(origin)).toBe(point);
    expect(origin.observation?.observedAtUtc).toBe(observedAtUtc);
    expect(origin.observation?.value).toBe(0);
    expect(signalRange(origin.observation)).toBe('기준 0 – 10 L/min');
    expect(signalRange({unit:'kPa'})).toBe('기준 미설정');
  });

  it('rejects wrong channels, expired samples, transport gaps and near matches', () => {
    expect(sourcePoint({...origin,signal:'supplyPressureKpa'})).toBeUndefined();
    for (const points of [[],[{...point,id:'other'}],[{...point,marker:'transport' as const}],
      [{...point,observedAtUtc:'2026-01-01T00:00:00.1234568Z'}]]) {
      expect(sourcePoint({...origin,points})).toBeUndefined();
    }
    expect(fromMark('module-01','actualFlowLpm',{incident},[point]).observation).toBeUndefined();
  });

  it('keeps received values separate from chart gaps for invalid signals', () => {
    const bad = {...point,quality:'BAD',v:null,receivedValue:-3};
    const capture = fromMark('module-01','actualFlowLpm',{incident,point:bad},[bad]);
    expect(capture.observation?.value).toBe(-3);
    expect(sourcePoint(capture)?.v).toBeNull();
  });
});
