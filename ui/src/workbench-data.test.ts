import {describe, expect, it} from 'vitest';
import {parseSnapshot, type Observation, type Snapshot} from './data';
import {appendPackets, extendPacketWindow, PACKET_CAPACITY, packetBytes, packetDigest, type PacketBuffers} from './workbench-data';

const deviceId = 'pump-1';
const origin = Date.parse('2026-01-01T00:00:00Z');

function sample(sequence: number, at = sequence, packet?: Observation['packet']): Snapshot {
  const observedAtUtc = new Date(origin + at).toISOString();
  const observation: Observation = {
    observationId: `11111111-1111-1111-1111-111111111111:${sequence}:actualFlowLpm`,
    signalKey: 'actualFlowLpm',
    value: 31,
    unit: 'L/min',
    quality: 'GOOD',
    observedAtUtc,
    ...(packet && {packet}),
  };
  return {
    schemaVersion:'dashboard-1', generatedAtUtc:observedAtUtc, upstreamState:'CONNECTED',
    sourceMode:'EMULATORS', message:null, inference:{state:'NOT_REGISTERED',message:'No model'},
    devices:[{
      deviceId, equipmentId:null, moduleId:null, connection:{state:'CONNECTED'}, ingestion:null,
      observations:[observation], diagnostics:null, warnings:[], review:null,
      engineState:'ARCHIVE_NOT_CONFIGURED', nativeSequence:null,
    }],
  };
}

describe('workbench evidence', () => {
  it('ties packet anomaly links only to observations inside the full precision event window', () => {
    const snapshot = sample(1,123);
    const device = snapshot.devices[0];
    const startAtUtc = '2026-01-01T00:00:00.1234567Z';
    device.review = {
      algorithmVersion:'flow-review-dotnet-dev-1',state:'READY',observedAtUtc:startAtUtc,
      rawErrorLpm:null,trendErrorLpm:null,contextReason:null,eventCount:1,omittedEventCount:0,
      events:[{eventId:1,disposition:'UNRESOLVED',startAtUtc,lastAtUtc:startAtUtc,
        sampleCount:1,peakDeviationLpm:1,endReason:null,relatedSignalKeys:['actualFlowLpm']}],
    };
    const matches = (fraction:string) => {
      device.observations[0].observedAtUtc = `2026-01-01T00:00:00.${fraction}Z`;
      return appendPackets({},snapshot)[deviceId][0].anomalous;
    };
    expect(['1234566','1234567','12345670','1234568'].map(matches)).toEqual([false,true,true,false]);
  });

  it('appends rows without shifting the viewed window or evicting its selected record', () => {
    let received = appendPackets({}, sample(0));
    const first = extendPacketWindow([],received[deviceId]).rows;
    received = appendPackets(received, sample(1));
    const extended = extendPacketWindow(first,received[deviceId]);
    expect(extended.rows).toEqual([first[0], received[deviceId][0]]);
    expect(extended.pending).toBe(0);

    for (let sequence = 2; sequence < PACKET_CAPACITY; sequence++) {
      received = appendPackets(received, sample(sequence));
    }
    const full = extendPacketWindow(extended.rows,received[deviceId]).rows;
    expect(full).toHaveLength(PACKET_CAPACITY);
    expect(full[0]).toBe(first[0]);
    for (let sequence = PACKET_CAPACITY; sequence <= PACKET_CAPACITY * 2; sequence++) {
      received = appendPackets(received, sample(sequence));
    }
    const held = extendPacketWindow(full,received[deviceId]);
    expect(held.rows).toBe(full);
    expect(held.pending).toBe(PACKET_CAPACITY);
    expect(received[deviceId]).not.toContain(first[0]);
    expect(extendPacketWindow([],received[deviceId]).rows.at(-1)?.sequence).toBe(PACKET_CAPACITY * 2);
  });

  it('retains the newest distinct observations without inflating occupancy on repeated snapshots', () => {
    let buffers: PacketBuffers = {};
    for (let sequence = 0; sequence < PACKET_CAPACITY + 3; sequence++) {
      buffers = appendPackets(buffers, sample(sequence));
    }
    const full = buffers[deviceId];
    expect(full).toHaveLength(PACKET_CAPACITY);
    expect(full[0].sequence).toBe(PACKET_CAPACITY + 2);
    expect(full.at(-1)?.sequence).toBe(3);
    expect(appendPackets(buffers, sample(PACKET_CAPACITY + 2))[deviceId]).toBe(full);
    expect(appendPackets(buffers, sample(1))[deviceId]).toBe(full);
  });

  it('keeps original evidence bytes and distinguishes normalized JSON', async () => {
    const withBytes = parseSnapshot(sample(1, 1, {bytesBase64:'YWJj', riskScore:0, sequenceId:0}));
    const row = appendPackets({},withBytes)[deviceId][0];
    expect(row.sequence).toBe(0);
    expect(row.risk).toBe(0);
    expect([...packetBytes(row).bytes]).toEqual([97,98,99]);
    expect(await packetDigest(row)).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
    const normalized = appendPackets({}, sample(2))[deviceId][0];
    const evidence = packetBytes(normalized);
    expect(evidence.source).toBe('Observation JSON · UTF-8');
    expect(JSON.parse(new TextDecoder().decode(evidence.bytes))).toEqual(normalized.observation);
    expect(() => parseSnapshot(sample(3,3,{bytesBase64:'%%%%'}))).toThrow();
  });
});
