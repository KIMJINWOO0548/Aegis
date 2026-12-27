import { compareObservationTime, signalLabels, type Device, type Observation, type Snapshot } from './data';

export const PACKET_CAPACITY = 120;

export interface PacketRow {
  key: string;
  observation: Observation;
  channel: string;
  at: number;
  atUtc: string;
  sequence?: number;
  risk?: number;
  status: string;
  anomalous: boolean;
}

export type PacketBuffers = Record<string, readonly PacketRow[]>;

export function observationEvent(device:Device|undefined, observation:Observation, time=Date.parse(observation.observedAtUtc)) {
  const {signalKey,observedAtUtc} = observation;
  return device?.review?.events.find(item => item.relatedSignalKeys.includes(signalKey)
    && compareObservationTime(time,observedAtUtc,item.startAtUtc) >= 0
    && compareObservationTime(time,observedAtUtc,item.lastAtUtc) <= 0);
}

export function extendPacketWindow(rows: readonly PacketRow[], newestFirst: readonly PacketRow[]) {
  const shown = new Set(rows.map(row => row.key));
  const unseen = newestFirst.filter(row => !shown.has(row.key));
  const room = Math.max(0, PACKET_CAPACITY - rows.length);
  const added = unseen.slice(Math.max(0, unseen.length - room)).reverse();
  return {
    rows: added.length ? [...rows, ...added] : rows,
    pending: unseen.length - added.length,
  };
}

export function appendPackets(previous: PacketBuffers, snapshot: Snapshot): PacketBuffers {
  const buffers: PacketBuffers = Object.create(null);
  for (const device of snapshot.devices) {
    const previousRows = Object.hasOwn(previous, device.deviceId) ? previous[device.deviceId] : [];
    const lastSeen = new Map<string, number>();
    for (const row of previousRows) {
      const {signalKey} = row.observation;
      if (!lastSeen.has(signalKey)) lastSeen.set(signalKey, row.at);
    }
    const incoming = device.observations.flatMap(observation => {
      const {signalKey, observationId, observedAtUtc, packet, quality} = observation;
      const key = JSON.stringify([device.deviceId, signalKey, observationId, observedAtUtc]);
      const time = Date.parse(observedAtUtc);
      const lastTime = lastSeen.get(signalKey);
      if (lastTime !== undefined && (time < lastTime ||
        (time === lastTime && previousRows.some(row => row.key === key)))) return [];
      const event = observationEvent(device,observation,time);
      const issue = device.diagnostics?.evaluation === 'ANOMALOUS' &&
        device.diagnostics.issues.some(item => item.signalKey === signalKey);
      const collectorSequence = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}:(\d+):([^:]+)$/i.exec(observationId);
      const sequence = collectorSequence?.[2] === signalKey ? Number(collectorSequence[1]) : undefined;
      const anomalous = Boolean(event || issue);
      return [{
        key, observation, channel: signalLabels[signalKey] ?? signalKey,
        at: time, atUtc: new Date(time).toISOString(),
        sequence: packet?.sequenceId ?? (Number.isSafeInteger(sequence) ? sequence : undefined),
        risk: packet?.riskScore, status: anomalous ? 'ANOMALY' : quality, anomalous,
      }];
    });
    buffers[device.deviceId] = incoming.length
      ? [...incoming, ...previousRows].sort((a,b) => b.at - a.at).slice(0, PACKET_CAPACITY)
      : previousRows;
  }
  return buffers;
}

export function packetBytes({observation}: PacketRow) {
  if (observation.packet?.bytesBase64) {
    const payload = atob(observation.packet.bytesBase64);
    return {bytes: Uint8Array.from(payload, byte => byte.charCodeAt(0)), source: 'Source packet'};
  }
  const {observationId, signalKey, observedAtUtc, receivedAtUtc, value, unit, quality} = observation;
  const record = {observationId, signalKey, observedAtUtc, receivedAtUtc, value, unit, quality};
  return {bytes: new TextEncoder().encode(JSON.stringify(record)), source: 'Observation JSON · UTF-8'};
}

const hashes = new WeakMap<PacketRow, Promise<string | null>>();

export function packetDigest(row: PacketRow): Promise<string | null> {
  let pending = hashes.get(row);
  if (!pending) {
    pending = crypto.subtle
      ? crypto.subtle.digest('SHA-256', packetBytes(row).bytes)
        .then(digest => Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join(''))
        .catch(() => null)
      : Promise.resolve(null);
    hashes.set(row, pending);
  }
  return pending;
}

export function matchesPacket(row: PacketRow, device: Device | undefined, digest: string | null, query: string) {
  if (!query) return true;
  const {observation} = row;
  const fields = [device?.deviceId, device?.equipmentId, device?.moduleId, row.channel, observation.signalKey,
    observation.observationId, row.status, row.sequence, observation.packet?.sha256 ?? digest, row.atUtc];
  const text = fields.join(' ').toLocaleLowerCase();
  return query.toLocaleLowerCase().trim().split(/\s+/).every(term => text.includes(term));
}

export function exportPacket(row: PacketRow) {
  const {bytes} = packetBytes(row);
  const url = URL.createObjectURL(new Blob([bytes], {type: 'application/octet-stream'}));
  const download = document.createElement('a');
  download.href = url;
  download.download = `aegis-${row.observation.signalKey}-${row.sequence ?? row.atUtc.replace(/[:.]/g, '-')}.bin`;
  document.body.append(download);
  download.click();
  download.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
