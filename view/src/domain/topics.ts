// Topics of the Complex/… contract (Monitor v2 spec §7) as seen by the view.

export type DeviceLayer = 'raw' | 'state' | 'ack' | 'cmd';

export type TopicInfo =
  | { layer: DeviceLayer; area: string; unitId: string; deviceType: string; deviceId: string }
  | { layer: 'model' }
  | { layer: 'clock' }
  | { layer: 'scenarios' }
  | { layer: 'status'; service: string }
  | { layer: 'risk'; area: string; unitId: string; risk: string }
  | { layer: 'plan' | 'execution' | 'faults'; area: string; unitId: string }
  | { layer: 'autonomy' }
  | { layer: 'controlResult' };

const ROOT = 'Complex';
const DEVICE_LAYERS: readonly string[] = ['raw', 'state', 'ack', 'cmd'];

export function parseTopic(topic: string): TopicInfo | null {
  const parts = topic.split('/');
  if (parts[0] !== ROOT || parts.some((p) => p === '')) return null;
  if (parts.length === 2) {
    if (parts[1] === 'model') return { layer: 'model' };
    if (parts[1] === 'clock') return { layer: 'clock' };
    if (parts[1] === 'scenarios') return { layer: 'scenarios' };
    if (parts[1] === 'autonomy') return { layer: 'autonomy' };
    return null;
  }
  if (parts.length === 3 && parts[1] === 'status') return { layer: 'status', service: parts[2] };
  if (parts.length === 3 && parts[1] === 'control' && parts[2] === 'result') return { layer: 'controlResult' };
  if (parts.length === 4 && (parts[1] === 'plan' || parts[1] === 'execution')) {
    return { layer: parts[1], area: parts[2], unitId: parts[3] };
  }
  if (parts.length === 5 && parts[1] === 'execution' && parts[4] === 'faults') return { layer: 'faults', area: parts[2], unitId: parts[3] };
  if (parts.length === 6 && parts[1] === 'analysis' && parts[4] === 'risk') {
    return { layer: 'risk', area: parts[2], unitId: parts[3], risk: parts[5] };
  }
  if (parts.length === 5 && DEVICE_LAYERS.includes(parts[1])) {
    const [, layer, area, unitId, deviceType] = parts;
    return { layer: layer as DeviceLayer, area, unitId, deviceType, deviceId: `${unitId}.${deviceType}` };
  }
  return null;
}

export function deviceTopic(layer: DeviceLayer, area: string, unitId: string, deviceType: string): string {
  return `${ROOT}/${layer}/${area}/${unitId}/${deviceType}`;
}

/** The filters the `view` user reads (view spec §5.3), with their QoS (§6.1). */
export const SUBSCRIPTIONS: Record<string, { qos: 0 | 1 }> = {
  'Complex/model': { qos: 1 },
  'Complex/clock': { qos: 1 },
  'Complex/scenarios': { qos: 1 },
  'Complex/status/#': { qos: 1 },
  'Complex/state/#': { qos: 1 },
  'Complex/ack/#': { qos: 1 },
  'Complex/raw/#': { qos: 0 },
  // V22: the manager's side of the loop, for the regia's timeline and the autonomy badge.
  'Complex/analysis/+/+/risk/+': { qos: 1 },
  'Complex/plan/+/+': { qos: 1 },
  'Complex/execution/+/+': { qos: 1 },
  'Complex/execution/+/+/faults': { qos: 1 },
  'Complex/autonomy': { qos: 1 },
  'Complex/control/result': { qos: 1 },
};

export const CLOCK_CONTROL_TOPIC = 'Complex/control/clock';
