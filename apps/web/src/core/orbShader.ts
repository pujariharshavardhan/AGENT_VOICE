/** Core sphere shaders: layered simplex-noise displacement, two-colour gradient, fresnel rim. */

// Ashima Arts 3D simplex noise (MIT).
const SIMPLEX = /* glsl */ `
vec3 mod289(vec3 x){return x-floor(x*(1.0/289.0))*289.0;}
vec4 mod289(vec4 x){return x-floor(x*(1.0/289.0))*289.0;}
vec4 permute(vec4 x){return mod289(((x*34.0)+1.0)*x);}
vec4 taylorInvSqrt(vec4 r){return 1.79284291400159-0.85373472095314*r;}
float snoise(vec3 v){
  const vec2 C=vec2(1.0/6.0,1.0/3.0);
  const vec4 D=vec4(0.0,0.5,1.0,2.0);
  vec3 i=floor(v+dot(v,C.yyy));
  vec3 x0=v-i+dot(i,C.xxx);
  vec3 g=step(x0.yzx,x0.xyz);
  vec3 l=1.0-g;
  vec3 i1=min(g.xyz,l.zxy);
  vec3 i2=max(g.xyz,l.zxy);
  vec3 x1=x0-i1+C.xxx;
  vec3 x2=x0-i2+C.yyy;
  vec3 x3=x0-D.yyy;
  i=mod289(i);
  vec4 p=permute(permute(permute(i.z+vec4(0.0,i1.z,i2.z,1.0))+i.y+vec4(0.0,i1.y,i2.y,1.0))+i.x+vec4(0.0,i1.x,i2.x,1.0));
  float n_=0.142857142857;
  vec3 ns=n_*D.wyz-D.xzx;
  vec4 j=p-49.0*floor(p*ns.z*ns.z);
  vec4 x_=floor(j*ns.z);
  vec4 y_=floor(j-7.0*x_);
  vec4 x=x_*ns.x+ns.yyyy;
  vec4 y=y_*ns.x+ns.yyyy;
  vec4 h=1.0-abs(x)-abs(y);
  vec4 b0=vec4(x.xy,y.xy);
  vec4 b1=vec4(x.zw,y.zw);
  vec4 s0=floor(b0)*2.0+1.0;
  vec4 s1=floor(b1)*2.0+1.0;
  vec4 sh=-step(h,vec4(0.0));
  vec4 a0=b0.xzyw+s0.xzyw*sh.xxyy;
  vec4 a1=b1.xzyw+s1.xzyw*sh.zzww;
  vec3 p0=vec3(a0.xy,h.x);
  vec3 p1=vec3(a0.zw,h.y);
  vec3 p2=vec3(a1.xy,h.z);
  vec3 p3=vec3(a1.zw,h.w);
  vec4 norm=taylorInvSqrt(vec4(dot(p0,p0),dot(p1,p1),dot(p2,p2),dot(p3,p3)));
  p0*=norm.x;p1*=norm.y;p2*=norm.z;p3*=norm.w;
  vec4 m=max(0.6-vec4(dot(x0,x0),dot(x1,x1),dot(x2,x2),dot(x3,x3)),0.0);
  m=m*m;
  return 42.0*dot(m*m,vec4(dot(p0,x0),dot(p1,x1),dot(p2,x2),dot(p3,x3)));
}
`;

export const orbVertex = /* glsl */ `
${SIMPLEX}
uniform float uTime;     // loop phase (radians-ish, already speed-scaled)
uniform float uAmp;      // total displacement amplitude
uniform float uChurn;    // high-frequency internal churn weight
uniform vec3 uSeed;      // per-session offset into noise space
varying float vNoise;
varying vec3 vNormalW;
varying vec3 vViewDir;

float field(vec3 p){
  // loop-friendly flow: move through noise on a circle so the ambient loop is periodic
  vec3 flow = vec3(cos(uTime), sin(uTime), sin(uTime*0.5)) * 0.55;
  float n = snoise(p*1.15 + uSeed + flow) * 0.65;
  n += snoise(p*2.3 + uSeed*1.7 - flow*1.3) * 0.25;
  n += snoise(p*5.5 + uSeed*2.3 + flow*3.0) * 0.18 * uChurn;
  return n;
}

void main(){
  float n = field(position);
  vNoise = n;
  vec3 displaced = position + normal * n * uAmp;
  vec4 world = modelMatrix * vec4(displaced, 1.0);
  vNormalW = normalize(mat3(modelMatrix) * normal);
  vViewDir = normalize(cameraPosition - world.xyz);
  gl_Position = projectionMatrix * viewMatrix * world;
}
`;

export const orbFragment = /* glsl */ `
uniform vec3 uColorA;
uniform vec3 uColorB;
uniform float uGlow;
uniform float uTime;
uniform float uDark;     // 1 on the dark theme: softer body, glowing rim
varying float vNoise;
varying vec3 vNormalW;
varying vec3 vViewDir;

void main(){
  vec3 N = normalize(vNormalW);
  vec3 V = normalize(vViewDir);
  float ndv = max(dot(N, V), 0.0);
  float fres = 1.0 - ndv;

  // soft two-tone pearl body
  float t = clamp(vNoise * 0.9 + 0.5 + N.y * 0.3, 0.0, 1.0);
  vec3 base = mix(uColorB, uColorA, t);

  // low-saturation iridescence: hue drifts with view angle, surface noise and time
  vec3 irid = 0.5 + 0.5 * cos(6.28318 * (vec3(0.0, 0.33, 0.67) + fres * 1.1 + vNoise * 0.5 + uTime * 0.04));
  base *= mix(vec3(1.0), irid, 0.08 + 0.1 * fres);

  // key light from upper left + soft fill (an inner glow, not a hard shade)
  vec3 L = normalize(vec3(-0.45, 0.65, 0.65));
  float diff = 0.72 + 0.32 * max(dot(N, L), 0.0);
  vec3 col = base * diff;

  // glossy specular highlight
  vec3 H = normalize(L + V);
  col += pow(max(dot(N, H), 0.0), 60.0) * 0.55;
  col += pow(max(dot(N, H), 0.0), 8.0) * 0.06;

  // rim: pearly white on light, softly luminous on dark
  vec3 rimCol = mix(vec3(1.0), uColorA * 1.35, uDark);
  col = mix(col, rimCol, pow(fres, 3.0) * mix(0.35, 0.75, uDark) * (0.6 + 0.4 * uGlow));
  col *= mix(1.0, 0.92, uDark);

  gl_FragColor = vec4(col, 1.0);
}
`;

/** Additive halo on a back-facing shell. */
export const haloVertex = /* glsl */ `
varying vec3 vNormalV;
void main(){
  vNormalV = normalize(normalMatrix * normal);
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
}
`;

export const haloFragment = /* glsl */ `
uniform vec3 uColor;
uniform float uIntensity;
varying vec3 vNormalV;
void main(){
  float i = pow(abs(vNormalV.z), 3.0) * uIntensity;
  gl_FragColor = vec4(uColor * i, i);
}
`;

/** Outer glass shell: rim-only fresnel, additive. */
export const shellFragment = /* glsl */ `
uniform vec3 uColor;
uniform float uIntensity;
varying vec3 vNormalV;
void main(){
  float f = pow(1.0 - abs(vNormalV.z), 3.2) * uIntensity;
  gl_FragColor = vec4(uColor * f, f);
}
`;

/** Inner core: soft glow brightest at the centre, fading to nothing at its edge (no hard disc). */
export const coreFragment = /* glsl */ `
uniform vec3 uColor;
uniform float uIntensity;
varying vec3 vNormalV;
void main(){
  float f = pow(abs(vNormalV.z), 3.0) * uIntensity;
  gl_FragColor = vec4(uColor * f, f);
}
`;
