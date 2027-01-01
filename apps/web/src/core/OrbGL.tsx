/**
 * The Core — WebGL sphere (Three.js + React Three Fiber).
 * Lazy-loaded so first paint never waits on WebGL.
 * Audio drives uniforms through refs read in useFrame; nothing here re-renders per frame.
 */
import { useEffect, useMemo, useRef } from "react";
import { Canvas, useFrame } from "@react-three/fiber";
import * as THREE from "three";
import type { AgentState } from "../contracts/events";
import { CROSSFADE_TAU, ORB_STATES, PULSE_PERIOD_S, type OrbParams } from "./states";
import { coreFragment, orbFragment, orbVertex, haloFragment, haloVertex, shellFragment } from "./orbShader";
import { inputLevel, outputLevel, toolCount } from "./levels";
import { hash01 } from "../lib/format";

const MAX_MARKERS = 8;
const ACCENT = new THREE.Color("#2563EB");

const TARGET_COLORS = Object.fromEntries(
  (Object.keys(ORB_STATES) as AgentState[]).map((k) => [
    k,
    { a: new THREE.Color(...ORB_STATES[k].colorA), b: new THREE.Color(...ORB_STATES[k].colorB) },
  ]),
) as Record<AgentState, { a: THREE.Color; b: THREE.Color }>;

interface Live {
  a: THREE.Color;
  b: THREE.Color;
  amp: number;
  levelAmp: number;
  scale: number;
  levelScale: number;
  speed: number;
  churn: number;
  glow: number;
  inW: number;
  outW: number;
  ring: number;
  markers: number;
  pulse: number;
}

function fromParams(p: OrbParams): Live {
  return {
    a: new THREE.Color(...p.colorA),
    b: new THREE.Color(...p.colorB),
    amp: p.amp,
    levelAmp: p.levelAmp,
    scale: p.scale,
    levelScale: p.levelScale,
    speed: p.speed,
    churn: p.churn,
    glow: p.glow,
    inW: p.driver === 1 ? 1 : 0,
    outW: p.driver === 2 ? 1 : 0,
    ring: p.ring,
    markers: p.markers,
    pulse: p.pulse,
  };
}

function Scene({ stateRef, seed, darkRef }: { stateRef: { current: AgentState }; seed: string; darkRef: { current: boolean } }) {
  const built = useMemo(() => {
    const s = hash01(seed);
    const uniforms = {
      uTime: { value: 0 },
      uAmp: { value: 0.08 },
      uChurn: { value: 0 },
      uSeed: { value: new THREE.Vector3(s * 37.1, s * 11.3 + 3, s * 23.7 + 7) },
      uColorA: { value: new THREE.Color() },
      uColorB: { value: new THREE.Color() },
      uGlow: { value: 0.5 },
      uDark: { value: 0 },
    };
    const group = new THREE.Group();
    const sphere = new THREE.Mesh(
      new THREE.IcosahedronGeometry(1, 48),
      new THREE.ShaderMaterial({ vertexShader: orbVertex, fragmentShader: orbFragment, uniforms }),
    );
    sphere.renderOrder = 2;

    // inner core: a small bright heart visible through the translucent body (depth)
    const coreUniforms = { uColor: { value: new THREE.Color() }, uIntensity: { value: 0.5 } };
    const innerCore = new THREE.Mesh(
      new THREE.SphereGeometry(0.62, 32, 32),
      new THREE.ShaderMaterial({ vertexShader: haloVertex, fragmentShader: coreFragment, uniforms: coreUniforms, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending }),
    );
    innerCore.renderOrder = 1;
    group.add(innerCore);
    group.add(sphere);

    // outer glass shell: rim light only
    const shellUniforms = { uColor: { value: new THREE.Color() }, uIntensity: { value: 0.5 } };
    const shell = new THREE.Mesh(
      new THREE.SphereGeometry(1.2, 64, 64),
      new THREE.ShaderMaterial({
        vertexShader: haloVertex,
        fragmentShader: shellFragment,
        uniforms: shellUniforms,
        transparent: true,
        depthWrite: false,
        blending: THREE.AdditiveBlending,
      }),
    );
    shell.renderOrder = 3;
    group.add(shell);

    // faint orbit rings that respond to state (speed/brightness), not to data
    const orbitMat = new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0, depthWrite: false });
    const orbitA = new THREE.Mesh(new THREE.TorusGeometry(1.36, 0.004, 6, 200), orbitMat);
    orbitA.rotation.set(Math.PI * 0.36, 0.22, 0);
    const orbitB = new THREE.Mesh(new THREE.TorusGeometry(1.46, 0.003, 6, 200), orbitMat);
    orbitB.rotation.set(Math.PI * 0.3, -0.4, 0.5);
    const orbits = new THREE.Group();
    orbits.add(orbitA, orbitB);
    group.add(orbits);

    const haloUniforms = { uColor: { value: new THREE.Color() }, uIntensity: { value: 0.6 } };
    const halo = new THREE.Mesh(
      new THREE.SphereGeometry(1.55, 48, 48),
      new THREE.ShaderMaterial({
        vertexShader: haloVertex,
        fragmentShader: haloFragment,
        uniforms: haloUniforms,
        side: THREE.BackSide,
        transparent: true,
        depthWrite: false,
        blending: THREE.AdditiveBlending,
      }),
    );
    group.add(halo);

    // thin listening ring facing the camera (normal blending so it reads on white)
    const ringMat = new THREE.MeshBasicMaterial({ color: ACCENT, transparent: true, opacity: 0, depthWrite: false });
    const ring = new THREE.Mesh(new THREE.TorusGeometry(1.42, 0.008, 8, 160), ringMat);
    ring.rotation.x = 0;
    group.add(ring);
    // a brighter arc segment on the ring so its rotation reads
    const arc = new THREE.Mesh(new THREE.TorusGeometry(1.42, 0.022, 8, 48, Math.PI * 0.35), ringMat.clone());
    ring.add(arc);

    const markerGeo = new THREE.SphereGeometry(0.055, 16, 16);
    const markers: THREE.Mesh<THREE.SphereGeometry, THREE.MeshBasicMaterial>[] = [];
    const markerPivot = new THREE.Group();
    markerPivot.rotation.x = Math.PI * 0.3;
    for (let i = 0; i < MAX_MARKERS; i++) {
      const m = new THREE.Mesh(markerGeo, new THREE.MeshBasicMaterial({ color: 0x52525b, transparent: true, opacity: 0 }));
      markers.push(m);
      markerPivot.add(m);
    }
    group.add(markerPivot);

    return { group, sphere, uniforms, halo, haloUniforms, ring, ringMat, arc, markers, markerPivot, innerCore, coreUniforms, shell, shellUniforms, orbits, orbitA, orbitB, orbitMat };
  }, [seed]);

  useEffect(
    () => () => {
      built.group.traverse((o) => {
        if (o instanceof THREE.Mesh) {
          o.geometry.dispose();
          (o.material as THREE.Material).dispose();
        }
      });
    },
    [built],
  );

  const live = useRef<Live>(fromParams(ORB_STATES[stateRef.current]));
  const phase = useRef(0);
  const clock = useRef(0);
  const level = useRef(0);
  const markerFade = useRef<number[]>(new Array(MAX_MARKERS).fill(0));

  useFrame((_, rawDt) => {
    const dt = Math.min(rawDt, 0.1);
    clock.current += dt;
    const target = ORB_STATES[stateRef.current];
    const L = live.current;
    // 180 ms cross-fade (exponential approach, interruptible by the next change)
    const k = 1 - Math.exp(-dt / CROSSFADE_TAU);
    const lerp = (a: number, b: number) => a + (b - a) * k;
    const tc = TARGET_COLORS[stateRef.current];
    L.a.lerp(tc.a, k);
    L.b.lerp(tc.b, k);
    L.amp = lerp(L.amp, target.amp);
    L.levelAmp = lerp(L.levelAmp, target.levelAmp);
    L.scale = lerp(L.scale, target.scale);
    L.levelScale = lerp(L.levelScale, target.levelScale);
    L.speed = lerp(L.speed, target.speed);
    L.churn = lerp(L.churn, target.churn);
    L.glow = lerp(L.glow, target.glow);
    L.ring = lerp(L.ring, target.ring);
    L.markers = lerp(L.markers, target.markers);
    L.pulse = lerp(L.pulse, target.pulse);
    // level drivers switch instantly: an orb still "speaking" after cancel is a lie
    L.inW = target.driver === 1 ? 1 : 0;
    L.outW = target.driver === 2 ? 1 : 0;

    const raw = inputLevel.current * L.inW + outputLevel.current * L.outW;
    level.current += (raw - level.current) * (raw > level.current ? 0.55 : 0.3);
    const lv = level.current;

    phase.current += dt * L.speed;
    const pulse = L.pulse * (0.5 + 0.5 * Math.sin((clock.current / PULSE_PERIOD_S) * Math.PI * 2));

    const u = built.uniforms;
    u.uTime.value = phase.current;
    u.uAmp.value = L.amp + L.levelAmp * lv;
    u.uChurn.value = L.churn;
    u.uColorA.value.copy(L.a);
    u.uColorB.value.copy(L.b);
    u.uGlow.value = L.glow + pulse * 0.4;

    const scale = L.scale + L.levelScale * lv + pulse * 0.06;
    built.sphere.scale.setScalar(scale);
    built.halo.scale.setScalar(scale);
    built.haloUniforms.uColor.value.copy(L.a);
    built.haloUniforms.uIntensity.value = 0.35 + 0.5 * L.glow + lv * 0.4 + pulse * 0.5;
    built.sphere.rotation.y += dt * 0.05;

    // listening: a thin blue ring that breathes with the mic level
    const ringPulse = 0.5 + 0.5 * Math.sin(clock.current * 3.2);
    built.ringMat.opacity = L.ring * (0.35 + 0.35 * ringPulse + lv * 0.3);
    built.ring.scale.setScalar(scale * (0.98 + 0.03 * ringPulse + lv * 0.08));
    built.ring.visible = L.ring > 0.01;
    built.arc.visible = false;
    built.uniforms.uDark.value += ((darkRef.current ? 1 : 0) - built.uniforms.uDark.value) * k;
    built.halo.visible = darkRef.current;

    // depth layers
    built.innerCore.visible = false; // the body is opaque now; depth comes from lighting
    built.shell.scale.setScalar(scale);
    built.shellUniforms.uColor.value.copy(L.a);
    built.shellUniforms.uIntensity.value = 0.25 + 0.35 * L.glow + pulse * 0.4;
    built.orbits.visible = false;
    built.shell.visible = darkRef.current;
    built.orbitA.rotation.z += dt * L.speed * 0.08;
    built.orbitB.rotation.z -= dt * L.speed * 0.05;
    built.orbits.scale.setScalar(1 + pulse * 0.03);

    // one marker per in-flight tool call; extra markers fade out as calls return
    const n = Math.min(MAX_MARKERS, toolCount.current);
    built.markerPivot.rotation.y += dt * 0.9;
    for (let i = 0; i < MAX_MARKERS; i++) {
      const want = i < n ? L.markers : 0;
      markerFade.current[i] = markerFade.current[i]! + (want - markerFade.current[i]!) * k;
      const m = built.markers[i]!;
      const ang = (i / Math.max(1, n)) * Math.PI * 2;
      const r = 1.38 + (i % 2) * 0.08;
      m.position.set(Math.cos(ang) * r, Math.sin(ang * 2) * 0.12, Math.sin(ang) * r);
      m.material.opacity = markerFade.current[i]!;
      m.material.color.set(darkRef.current ? 0xd4d4d8 : 0x52525b);
      m.visible = markerFade.current[i]! > 0.01;
    }
  });

  return <primitive object={built.group} />;
}

export default function OrbGL({ state, seed, dark = false }: { state: AgentState; seed: string; dark?: boolean }) {
  const darkRef = useRef(dark);
  darkRef.current = dark;
  const stateRef = useRef<AgentState>(state);
  stateRef.current = state;
  return (
    <Canvas
      camera={{ position: [0, 0, 4.4], fov: 45 }}
      dpr={[1, 2]}
      gl={{ antialias: true, alpha: true, powerPreference: "high-performance" }}
      style={{ width: "100%", height: "100%" }}
      aria-hidden
    >
      <Scene stateRef={stateRef} seed={seed} darkRef={darkRef} />
    </Canvas>
  );
}
