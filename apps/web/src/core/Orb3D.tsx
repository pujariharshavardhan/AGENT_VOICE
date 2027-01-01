/**
 * Orb3D — AYRA's presence: a real glass ball with living light inside, raymarched in one fragment shader.
 *
 * Per pixel: a ray hits the (voice-deformed) sphere, BENDS as it enters the glass (Snell, IOR 1.45 — so the light
 * inside distorts like it would behind a real lens), then marches through an emissive volume of domain-warped noise
 * with thin bright plasma filaments and a glowing heart. On top sits the glass: Schlick fresnel, a studio softbox
 * reflected in the surface (the "window" highlight that makes product shots read as real), a faint dispersion fringe
 * at the rim, a hot specular point and a caustic focused under the ball. The edge is anti-aliased in screen space.
 *
 * Voice drives it: the surface ripples and swells with the level (mic while listening, playback while speaking),
 * the filaments speed up and brighten. Levels are read from refs inside the rAF loop — no React re-renders.
 */
import { useEffect, useRef } from "react";
import * as THREE from "three";
import type { AgentState } from "../contracts/events";
import { inputLevel, outputLevel } from "./levels";
import { lookFor } from "./orbLooks";

const FRAG = /* glsl */ `
precision highp float;
uniform vec2 uRes; uniform float uTime; uniform float uFlow; uniform float uLevel; uniform float uGlow;
uniform vec3 uA; uniform vec3 uB; uniform vec3 uC; uniform float uDark;

// --- 3D simplex noise (Ashima / Stefan Gustavson, MIT)
vec3 mod289(vec3 x){return x-floor(x*(1.0/289.0))*289.0;}
vec4 mod289(vec4 x){return x-floor(x*(1.0/289.0))*289.0;}
vec4 permute(vec4 x){return mod289(((x*34.0)+1.0)*x);}
vec4 taylorInvSqrt(vec4 r){return 1.79284291400159-0.85373472095314*r;}
float snoise(vec3 v){
  const vec2 C=vec2(1.0/6.0,1.0/3.0); const vec4 D=vec4(0.0,0.5,1.0,2.0);
  vec3 i=floor(v+dot(v,C.yyy)); vec3 x0=v-i+dot(i,C.xxx);
  vec3 g=step(x0.yzx,x0.xyz); vec3 l=1.0-g; vec3 i1=min(g.xyz,l.zxy); vec3 i2=max(g.xyz,l.zxy);
  vec3 x1=x0-i1+C.xxx; vec3 x2=x0-i2+C.yyy; vec3 x3=x0-D.yyy;
  i=mod289(i);
  vec4 p=permute(permute(permute(i.z+vec4(0.0,i1.z,i2.z,1.0))+i.y+vec4(0.0,i1.y,i2.y,1.0))+i.x+vec4(0.0,i1.x,i2.x,1.0));
  float n_=0.142857142857; vec3 ns=n_*D.wyz-D.xzx;
  vec4 j=p-49.0*floor(p*ns.z*ns.z); vec4 x_=floor(j*ns.z); vec4 y_=floor(j-7.0*x_);
  vec4 x=x_*ns.x+ns.yyyy; vec4 y=y_*ns.x+ns.yyyy; vec4 h=1.0-abs(x)-abs(y);
  vec4 b0=vec4(x.xy,y.xy); vec4 b1=vec4(x.zw,y.zw);
  vec4 s0=floor(b0)*2.0+1.0; vec4 s1=floor(b1)*2.0+1.0; vec4 sh=-step(h,vec4(0.0));
  vec4 a0=b0.xzyw+s0.xzyw*sh.xxyy; vec4 a1=b1.xzyw+s1.xzyw*sh.zzww;
  vec3 p0=vec3(a0.xy,h.x); vec3 p1=vec3(a0.zw,h.y); vec3 p2=vec3(a1.xy,h.z); vec3 p3=vec3(a1.zw,h.w);
  vec4 norm=taylorInvSqrt(vec4(dot(p0,p0),dot(p1,p1),dot(p2,p2),dot(p3,p3)));
  p0*=norm.x; p1*=norm.y; p2*=norm.z; p3*=norm.w;
  vec4 m=max(0.6-vec4(dot(x0,x0),dot(x1,x1),dot(x2,x2),dot(x3,x3)),0.0); m=m*m;
  return 42.0*dot(m*m,vec4(dot(p0,x0),dot(p1,x1),dot(p2,x2),dot(p3,x3)));
}
mat2 rot(float a){ float c=cos(a), s=sin(a); return mat2(c,-s,s,c); }

// swirling field: twisted around the vertical axis, drifting with uFlow
vec3 swirl(vec3 p){
  p.xz *= rot(uFlow*0.6 + p.y*1.5);
  p.xy *= rot(uFlow*0.22);
  return p;
}

// studio lighting reflected in the glass. Environment (dim room, floor tinted by the orb's own light) is returned in
// .rgb of studioEnv; the lights themselves (a softbox with a divider, a strip light) are HDR-bright, so they show
// even where glass only reflects ~4% — exactly why real glass balls show a crisp "window" highlight.
vec3 studioEnv(vec3 r){
  float sky = smoothstep(-0.2, 0.9, r.y);
  vec3 floorCol = mix(uA, uB, 0.35) * 0.35;
  return mix(floorCol, mix(vec3(0.06, 0.07, 0.11), vec3(0.78, 0.82, 0.92), 1.0 - uDark), sky);
}
vec3 studioLights(vec3 r){
  float front = step(0.0, r.z);
  // an overhead softbox: reflects as a soft bright crescent across the top of the glass (how real glass balls
  // read in product photography), plus a faint rim strip on the right — no hard-edged shapes
  float top = smoothstep(0.62, 0.9, r.y) * smoothstep(0.75, 0.25, abs(r.x + 0.12)) * front;
  float strip = smoothstep(0.05, 0.0, abs(r.x - 0.7)) * smoothstep(0.45, 0.25, abs(r.y + 0.05)) * front;
  return vec3(1.0) * top * 3.2 + mix(uB, vec3(1.0), 0.6) * strip * 1.6;
}

void main(){
  vec2 uv = (gl_FragCoord.xy - 0.5*uRes) / min(uRes.x, uRes.y) * 2.0;
  vec3 ro = vec3(0.0, 0.0, 3.2);
  vec3 rd = normalize(vec3(uv*0.43, -1.0));

  // voice deforms the surface: low-order ripples travelling round the silhouette
  float ang = atan(uv.y, uv.x);
  float rip = sin(ang*3.0 + uTime*2.3)*0.5 + sin(ang*5.0 - uTime*3.1)*0.3 + sin(ang*2.0 + uTime*1.4)*0.2;
  float R = 1.0 + 0.03*uLevel + 0.045*uLevel*rip + 0.006*sin(uTime*1.1);

  float b = dot(ro, rd);
  float dc = sqrt(max(dot(ro, ro) - b*b, 0.0));                  // closest distance of the ray to the centre
  float px = 2.0 / min(uRes.x, uRes.y) * 0.43 * 3.2;             // one pixel, in world units at the ball
  float alpha = smoothstep(-px, px, R - dc);                     // anti-aliased silhouette
  if (alpha <= 0.0) { gl_FragColor = vec4(0.0); return; }

  float hh = max(b*b - (dot(ro, ro) - R*R), 0.0);
  float t0 = -b - sqrt(hh);
  vec3 pe = ro + rd*t0;
  vec3 N = normalize(pe);
  float ndv = clamp(dot(N, -rd), 0.0, 1.0);

  // ---- refraction into the glass, then the emissive volume, front to back
  vec3 rr = refract(rd, N, 1.0/1.45);
  float chord = max(-2.0*dot(pe, rr), 0.0);
  const int STEPS = 24;
  float dt = chord / float(STEPS);
  vec3 acc = vec3(0.0); float trans = 1.0;
  float ign = fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715))));
  float jit = 0.5 + (ign - 0.5) * 0.6;            // gentle, even dither: no step banding, no speckle
  float energy = 0.55 + 0.45*uGlow + 1.0*uLevel;
  for (int i = 0; i < STEPS; i++) {
    vec3 p = pe + rr*((float(i) + jit) * dt);
    float r = length(p) / R;
    vec3 q = swirl(p * 1.1);
    vec3 w = vec3(snoise(q + vec3(0.0, uFlow*0.3, 0.0)), snoise(q + vec3(5.2, 1.3, uFlow*0.2)), 0.0);
    float n = 0.65*snoise(q + 0.9*w) + 0.25*snoise(q*2.1 + 0.6*w + 7.1);
    float band = smoothstep(-0.2, 0.85, n);                       // broad clouds of light
    float fil = pow(1.0 - abs(n), 9.0);                           // thin plasma filaments where the field crosses zero
    float core = exp(-r*r*3.0);                                   // a bright heart
    float shell = 1.0 - smoothstep(0.62, 0.97, r);                // clear glass near the surface: depth
    float clump = smoothstep(-0.25, 0.55, w.y);                    // filaments gather into a few tendrils
    float dens = ((band*0.14 + fil*2.0*clump) * shell + core*0.7) * energy;
    vec3 col = mix(uA, uB, smoothstep(-0.35, 0.75, n + core*0.6));
    col = mix(col, uC, smoothstep(0.35, 0.95, w.x*0.5 + 0.5) * 0.75);
    col += vec3(1.0) * fil * clump * 0.4;                                // filaments burn white-hot
    float a = 1.0 - exp(-dens * dt * 2.4);
    acc += trans * a * col * (1.45 + core*2.4);
    trans *= 1.0 - a;
    if (trans < 0.02) break;
  }

  // ---- the glass
  float F = 0.04 + 0.96*pow(1.0 - ndv, 5.0);                     // Schlick, IOR ~1.5
  vec3 Rf = reflect(rd, N);
  vec3 deep = mix(uA, uB, 0.25) * mix(0.8, 0.16, uDark);          // luminous glass body, never a dark hole
  vec3 col = acc + trans * deep;
  col = mix(col, studioEnv(Rf), clamp(F * 1.25, 0.0, 1.0));
  col += studioLights(Rf) * F;
  vec3 L = normalize(vec3(-0.45, 0.7, 0.9));
  float sp = max(dot(Rf, L), 0.0);
  col += vec3(1.0) * (pow(sp, 600.0) * 1.6 + pow(sp, 40.0) * 0.06);
  // dispersion: a thin spectral fringe right at the rim, like real glass splitting light
  vec3 spectrum = 0.5 + 0.5*cos(6.2831*(ndv*2.2 + vec3(0.0, 0.33, 0.67)));
  col += spectrum * smoothstep(0.35, 0.0, ndv) * 0.22;
  col += mix(uB, vec3(1.0), 0.45) * pow(1.0 - ndv, 7.0) * 0.8;     // total-internal-reflection rim
  col += uB * pow(max(-N.y, 0.0), 3.0) * 0.22 * (0.6 + uGlow);     // caustic focused under the ball
  col = mix(col, col + vec3(0.92, 0.95, 1.0) * 0.18, (1.0 - uDark) * (0.35 + 0.65*pow(1.0 - ndv, 2.0)));   // milky on light UI

  // filmic tone map (ACES approx) — rich mids, highlights roll off instead of clipping
  col *= mix(0.92, 0.6, uDark);                                   // darker stage → lower exposure, deeper colour
  col = clamp((col*(2.51*col + 0.03)) / (col*(2.43*col + 0.59) + 0.14), 0.0, 1.0);
  gl_FragColor = vec4(col, alpha);
}`;

const VERT = /* glsl */ `void main(){ gl_Position = vec4(position.xy, 0.0, 1.0); }`;

/** `dark`: force the dark-stage lighting regardless of the page theme (the voice call stage is always dark). */
export default function Orb3D({ state, dark: forceDark }: { state: AgentState; dark?: boolean }) {
  const host = useRef<HTMLDivElement>(null);
  const stateRef = useRef(state);
  stateRef.current = state;
  const darkRef = useRef(forceDark);
  darkRef.current = forceDark;

  useEffect(() => {
    const el = host.current;
    if (!el) return;
    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: false, alpha: true, premultipliedAlpha: false, powerPreference: "high-performance" });
    } catch {
      el.dataset.fallback = "1";
      return;
    }
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    renderer.setPixelRatio(dpr);
    renderer.setClearColor(0x000000, 0);
    Object.assign(renderer.domElement.style, { width: "100%", height: "100%", display: "block" });
    el.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
    const start = lookFor(stateRef.current);
    const dark = () => (darkRef.current ?? document.documentElement.dataset.theme === "dark") ? 1 : 0;
    const uniforms = {
      uRes: { value: new THREE.Vector2(1, 1) }, uTime: { value: 0 }, uFlow: { value: 0 }, uLevel: { value: 0 },
      uGlow: { value: start.glow }, uDark: { value: dark() },
      uA: { value: new THREE.Color(start.a) }, uB: { value: new THREE.Color(start.b) }, uC: { value: new THREE.Color(start.c) },
    };
    const mat = new THREE.ShaderMaterial({ vertexShader: VERT, fragmentShader: FRAG, uniforms, transparent: true, depthTest: false });
    const geo = new THREE.PlaneGeometry(2, 2);
    scene.add(new THREE.Mesh(geo, mat));

    const resize = () => {
      const w = Math.max(1, el.clientWidth), h = Math.max(1, el.clientHeight);
      renderer.setSize(w, h, false);
      uniforms.uRes.value.set(w * dpr, h * dpr);
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(el);

    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    const target = { a: new THREE.Color(), b: new THREE.Color(), c: new THREE.Color() };
    let raf = 0, last = performance.now(), level = 0, flow = 0, t = 0;
    const frame = (now: number) => {
      raf = requestAnimationFrame(frame);
      if (document.visibilityState !== "visible") return;
      const dt = Math.min(0.05, (now - last) / 1000);
      last = now;
      const s = stateRef.current;
      const look = lookFor(s);
      const k = 1 - Math.exp(-dt * 4);                                   // ~250 ms crossfade between states
      target.a.set(look.a); target.b.set(look.b); target.c.set(look.c);
      uniforms.uA.value.lerp(target.a, k); uniforms.uB.value.lerp(target.b, k); uniforms.uC.value.lerp(target.c, k);
      const raw = s === "speaking" ? outputLevel.current : s === "listening" ? inputLevel.current : 0;
      level += (Math.min(1, raw * 1.3) - level) * (1 - Math.exp(-dt * (raw > level ? 14 : 4)));   // fast attack, soft release
      uniforms.uGlow.value += (look.glow - uniforms.uGlow.value) * k;
      uniforms.uLevel.value = reduced ? 0 : level;
      uniforms.uDark.value += (dark() - uniforms.uDark.value) * k;
      if (!reduced) {
        t += dt;
        flow += dt * (look.speed + level * 1.4) * 0.35;
      }
      uniforms.uTime.value = t;
      uniforms.uFlow.value = flow;
      renderer.render(scene, camera);
    };
    raf = requestAnimationFrame(frame);

    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
      geo.dispose();
      mat.dispose();
      renderer.dispose();
      renderer.forceContextLoss();
      renderer.domElement.remove();
    };
  }, []);

  return <div ref={host} className="orb3d-canvas" />;
}
