// Actuators of commit 7011681 inside one apartment (V22 spec §5.4): ceiling sprinkler heads with
// water, the water valve under the boiler, the boiler's LED and flame, the load-shedding socket.
// Drawn from the published state; transitions in 0.5 s like the other actuators.
import { Html } from '@react-three/drei';
import { useFrame } from '@react-three/fiber';
import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import * as THREE from 'three';
import { boilerVisual, smartPlugVisual, sprinklerVisual, waterValveVisual } from '../domain/actuatorVisual';
import { CUT_DEVICE_CEILING } from '../domain/deviceAppearance';
import type { ApartmentGeom, BuildingGeom } from '../domain/layout';
import { PLINTH_M } from '../domain/plan';
import { SPRINKLER_HEADS } from '../domain/placement';
import { useLiveStore } from '../store/live';
import { approach, blink } from './anim';
import { planLocal } from './geom';
import { UNIT_BOX, fixedMat } from './materials';

const DROPS_PER_HEAD = 24;
const live = (id: string) => useLiveStore.getState().states.get(id);
const metal = () => fixedMat('sprinkler-metal', () => new THREE.MeshStandardMaterial({ color: '#cbd5e1', metalness: 0.8, roughness: 0.3 }));
const pipe = () => fixedMat('pipe', () => new THREE.MeshStandardMaterial({ color: '#a8a29e', metalness: 0.6, roughness: 0.4 }));
const blueHandle = () => fixedMat('water-handle', () => new THREE.MeshStandardMaterial({ color: '#2563eb', roughness: 0.4 }));
const plugMat = () => fixedMat('plug', () => new THREE.MeshStandardMaterial({ color: '#f1f5f9', roughness: 0.6 }));

function useLed() {
  const m = useMemo(() => new THREE.MeshStandardMaterial({ color: '#334155', emissive: '#000000', emissiveIntensity: 0, roughness: 0.4 }), []);
  useLayoutEffect(() => () => m.dispose(), [m]);
  return m;
}
const setLed = (m: THREE.MeshStandardMaterial, color: string | null, intensity = 2) => {
  m.color.set(color ?? '#334155');
  m.emissive.set(color ?? '#000000');
  m.emissiveIntensity = color ? intensity : 0;
};

export function ApartmentExtras({ b, apt, realHeights }: { b: BuildingGeom; apt: ApartmentGeom; realHeights: boolean }) {
  const y0 = PLINTH_M + apt.floor * b.floorHeight;
  const ceiling = realHeights ? b.floorHeight - 0.3 : CUT_DEVICE_CEILING;
  const at = (u: number, v: number, h: number): [number, number, number] => {
    const [x, z] = planLocal(b, u, v, apt.mirrored);
    return [x, y0 + h, z];
  };
  const turn = apt.mirrored ? Math.PI : 0;
  const heads = useMemo(() => SPRINKLER_HEADS.map((h) => at(h.u, h.v, ceiling)), [b, apt, ceiling]);   // eslint-disable-line react-hooks/exhaustive-deps

  const water = useMemo(() => new THREE.MeshBasicMaterial({ color: '#7dd3fc', transparent: true, opacity: 0.7, depthWrite: false }), []);
  const sheet = useMemo(() => new THREE.MeshBasicMaterial({ color: '#38bdf8', transparent: true, opacity: 0, depthWrite: false }), []);
  const dropGeom = useMemo(() => new THREE.SphereGeometry(0.03, 5, 3), []);
  useLayoutEffect(() => () => { water.dispose(); sheet.dispose(); dropGeom.dispose(); }, [water, sheet, dropGeom]);
  const sprinklerLed = useLed(), boilerLed = useLed(), plugLed = useLed();
  const flameMat = useMemo(() => new THREE.MeshBasicMaterial({ color: '#fb923c', transparent: true, opacity: 0 }), []);
  useLayoutEffect(() => () => flameMat.dispose(), [flameMat]);

  const drops = useRef<THREE.InstancedMesh>(null);
  const handle = useRef<THREE.Mesh>(null);
  const flowDot = useRef<THREE.Mesh>(null);
  const flame = useRef<THREE.Mesh>(null);
  const cur = useRef({ spray: 0, handle: 0, flame: 0 });
  const matrix = useMemo(() => new THREE.Matrix4(), []);
  const [shedW, setShedW] = useState(0);

  useFrame(({ clock }, dt) => {
    const t = clock.elapsedTime;
    const c = cur.current;
    // sprinkler
    const sp = sprinklerVisual(live(`${apt.id}.sprinkler`)?.state ?? {});
    c.spray = approach(c.spray, sp.spraying ? 1 : 0, dt);
    sheet.opacity = 0.35 * c.spray;
    setLed(sprinklerLed, sp.faultLed ? '#ef4444' : sp.spraying ? '#38bdf8' : null, sp.faultLed ? 3 * blink(t, 2) : 2);
    if (drops.current) {
      drops.current.visible = c.spray > 0.01;
      if (drops.current.visible) {
        const fall = ceiling - 0.05;
        heads.forEach((hp, i) => {
          for (let k = 0; k < DROPS_PER_HEAD; k++) {
            const ph = (t * 1.3 + k / DROPS_PER_HEAD + i * 0.17) % 1;
            const a = k * 2.399963;
            const r = 0.1 + ph * 0.75;
            matrix.makeScale(1, 2.2, 1).setPosition(hp[0] + Math.cos(a) * r, hp[1] - 0.08 - ph * fall * c.spray, hp[2] + Math.sin(a) * r);
            drops.current!.setMatrixAt(i * DROPS_PER_HEAD + k, matrix);
          }
        });
        drops.current.instanceMatrix.needsUpdate = true;
      }
    }
    // water valve
    const wv = waterValveVisual(live(`${apt.id}.water_valve`)?.state ?? {});
    c.handle = approach(c.handle, wv.open ? 0 : Math.PI / 2, dt, Math.PI / 2);
    if (handle.current) handle.current.rotation.y = c.handle;
    if (flowDot.current) {
      flowDot.current.visible = wv.open && wv.flowing;
      flowDot.current.position.x = -0.25 + ((t * 0.8) % 1) * 0.5;
    }
    // boiler
    const bs = live(`${apt.id}.boiler`);
    const bv = boilerVisual(bs?.state ?? {}, bs?.powerW ?? 0);
    setLed(boilerLed, bv.led === 'on' ? '#22c55e' : bv.led === 'eco' ? '#eab308' : null);
    c.flame = approach(c.flame, bv.flame ? 1 : 0, dt);
    flameMat.opacity = 0.9 * c.flame;
    if (flame.current) {
      flame.current.visible = c.flame > 0.01;
      flame.current.scale.setScalar(0.8 + 0.25 * Math.sin(t * 13) * c.flame);
    }
    // smart plug
    const pv = smartPlugVisual(live(`${apt.id}.smart_plug`)?.state ?? {});
    setLed(plugLed, pv.shed ? '#f97316' : '#22c55e', pv.shed ? 2.5 : 1.2);
    const w = pv.shed ? Math.round(pv.shedW) : 0;
    if (w !== shedW) setShedW(w);
  });

  const boilerH = realHeights ? 1.45 : 0.85;
  return (
    <group>
      {heads.map((p, i) => (
        <group key={i} position={p} userData={{ deviceId: `${apt.id}.sprinkler` }}>
          <mesh material={metal()} position={[0, 0.04, 0]}><cylinderGeometry args={[0.03, 0.03, 0.08, 8]} /></mesh>
          <mesh material={metal()} position={[0, -0.01, 0]}><cylinderGeometry args={[0.09, 0.05, 0.025, 12]} /></mesh>
          <mesh material={sprinklerLed} position={[0.07, 0.02, 0]}><sphereGeometry args={[0.02, 6, 4]} /></mesh>
          <mesh material={sheet} position={[0, -(ceiling - 0.02), 0]} rotation={[-Math.PI / 2, 0, 0]}><circleGeometry args={[0.85, 20]} /></mesh>
        </group>
      ))}
      <instancedMesh ref={drops} args={[dropGeom, water, SPRINKLER_HEADS.length * DROPS_PER_HEAD]} frustumCulled={false}
        visible={false} userData={{ deviceId: `${apt.id}.sprinkler` }} />

      <group position={at(6.15, 0.75, realHeights ? 0.45 : 0.4)} rotation={[0, turn, 0]} userData={{ deviceId: `${apt.id}.water_valve` }}>
        <mesh material={pipe()} rotation={[0, 0, Math.PI / 2]}><cylinderGeometry args={[0.03, 0.03, 0.6, 8]} /></mesh>
        <mesh material={pipe()}><sphereGeometry args={[0.06, 10, 6]} /></mesh>
        <mesh ref={handle} geometry={UNIT_BOX} material={blueHandle()} position={[0, 0.08, 0]} scale={[0.22, 0.035, 0.07]} />
        <mesh ref={flowDot} material={water} visible={false}><sphereGeometry args={[0.035, 6, 4]} /></mesh>
      </group>

      <group position={at(6.15, 0.53, boilerH)} rotation={[0, turn, 0]} userData={{ deviceId: `${apt.id}.boiler` }}>
        <mesh material={fixedMat('boiler-window', () => new THREE.MeshStandardMaterial({ color: '#1f2937', roughness: 0.2 }))}
          rotation={[Math.PI / 2, 0, 0]}><cylinderGeometry args={[0.07, 0.07, 0.02, 16]} /></mesh>
        <mesh ref={flame} material={flameMat} position={[0, 0, 0.02]} visible={false}><coneGeometry args={[0.04, 0.1, 8]} /></mesh>
        <mesh material={boilerLed} position={[0.13, 0.12, 0.01]}><sphereGeometry args={[0.022, 6, 4]} /></mesh>
      </group>

      <group position={at(10.38, 4.4, realHeights ? 0.3 : 0.3)} rotation={[0, (apt.mirrored ? 1 : -1) * Math.PI / 2, 0]}
        userData={{ deviceId: `${apt.id}.smart_plug` }}>
        <mesh geometry={UNIT_BOX} material={plugMat()} scale={[0.12, 0.12, 0.04]} />
        <mesh material={plugLed} position={[0.035, 0.035, 0.025]}><sphereGeometry args={[0.012, 6, 4]} /></mesh>
        {shedW > 0 && (
          <Html center position={[0, 0.3, 0]} style={{ pointerEvents: 'none' }} zIndexRange={[16, 0]}>
            <div className="label" style={{ background: '#f97316', color: '#0f172a', borderColor: 'transparent' }}>⚡ −{shedW} W</div>
          </Html>
        )}
      </group>
    </group>
  );
}
