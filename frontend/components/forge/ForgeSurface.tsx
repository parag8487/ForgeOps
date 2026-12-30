// SPDX-License-Identifier: Apache-2.0
"use client";

import { forwardRef, useEffect, useImperativeHandle, useRef } from "react";
import type { ForgeLight } from "./DeployLine";

export interface ForgeSurfaceHandle {
  /** One cool sweep of light across the brushed steel surface. */
  finish: () => void;
  /** Emits a short burst of sparks at (x, y) in stage coordinates. */
  burst: (x: number, y: number, count?: number, bad?: boolean) => void;
  /** Re-evaluates active lights and wakes the animation loop if needed. */
  wake: () => void;
}

interface Spark {
  x: number;
  y: number;
  vx: number;
  vy: number;
  t: number;
  life: number;
  bad: boolean;
}

const FRAG = `precision highp float;
uniform vec2 size; uniform float scale; uniform vec4 lamp[8];
float h(vec2 p){ p=fract(p*vec2(123.34,456.21)); p+=dot(p,p+45.32); return fract(p.x*p.y); }
float n(vec2 p){ vec2 i=floor(p),f=fract(p); f=f*f*(3.-2.*f); return mix(mix(h(i),h(i+vec2(1,0)),f.x),mix(h(i+vec2(0,1)),h(i+vec2(1,1)),f.x),f.y); }
void main(){
  vec2 p=vec2(gl_FragCoord.x,size.y-gl_FragCoord.y)/scale;
  float brush=.5*n(vec2(p.x*.009,p.y*.9))+.32*n(vec2(p.x*.03+7.,p.y*1.9))+.18*n(vec2(p.x*.11,p.y*2.7));
  float grain=.35+1.5*brush*brush;
  vec3 c=vec3(0.);
  for(int i=0;i<8;i++){
    vec4 l=lamp[i]; if(l.z<=.001) continue;
    vec2 d=p-l.xy; float r=length(d);
    float pool=exp(-r/46.)*.42+exp(-r*r/36000.)*.13;
    float streak=exp(-abs(d.x)/20.)*exp(-abs(d.y)/115.)*.34+exp(-abs(d.x)/95.)*exp(-abs(d.y)/210.)*.12;
    vec3 near=vec3(1.,.62,.25), far=vec3(.92,.25,.05);
    if(l.w>.5&&l.w<1.5){ near=vec3(1.,.38,.36); far=vec3(.75,.08,.12); }
    if(l.w>1.5){ near=vec3(.62,.72,.8); far=vec3(.32,.42,.52); }
    c+=l.z*mix(far,near,exp(-r/60.))*(pool*.75+streak)*grain;
  }
  c+=(h(gl_FragCoord.xy)-.5)/255.;
  gl_FragColor=vec4(max(c,0.),0.);
}`;

const VERT = "attribute vec2 a;void main(){gl_Position=vec4(a,0.,1.);}";

function isCalm(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

/**
 * Brushed steel WebGL lighting beneath the line and 2D sparks above it.
 * Draws only while something moves (active hot light, sweep, sparks, or pointer light settling),
 * and releases its WebGL context and listeners cleanly on unmount.
 */
export const ForgeSurface = forwardRef<
  ForgeSurfaceHandle,
  {
    lightsRef?: React.MutableRefObject<() => ForgeLight[]>;
    active?: boolean;
  }
>(function ForgeSurface({ lightsRef, active = false }, ref) {
  const metalRef = useRef<HTMLCanvasElement | null>(null);
  const airRef = useRef<HTMLCanvasElement | null>(null);
  const stateRef = useRef<{
    raf: number;
    last: number;
    w: number;
    h: number;
    seen: string;
    sweep: number;
    want: [number, number, number] | null;
    hand: [number, number, number] | null;
    sparks: Spark[];
    drawn: number;
    wake: () => void;
    burst: (x: number, y: number, count?: number, bad?: boolean) => void;
    finish: () => void;
  }>({
    raf: 0,
    last: 0,
    w: 0,
    h: 0,
    seen: "",
    sweep: 0,
    want: null,
    hand: null,
    sparks: [],
    drawn: 0,
    wake: () => undefined,
    burst: () => undefined,
    finish: () => undefined,
  });

  useImperativeHandle(ref, () => ({
    finish: () => stateRef.current.finish(),
    burst: (x, y, count = 12, bad = false) => stateRef.current.burst(x, y, count, bad),
    wake: () => stateRef.current.wake(),
  }));

  useEffect(() => {
    const metal = metalRef.current;
    const air = airRef.current;
    const stage = metal?.parentElement;
    if (!metal || !air || !stage) return;

    const s = stateRef.current;
    let disposed = false;

    const gl = metal.getContext("webgl", { premultipliedAlpha: true, antialias: false });
    // Without a graphics card a browser may paint an empty canvas white. The stage is dark by itself.
    const plain = () => {
      metal.style.visibility = "hidden";
    };
    metal.style.visibility = gl ? "" : "hidden";
    metal.addEventListener("webglcontextlost", plain);
    let uSize: WebGLUniformLocation | null = null;
    let uScale: WebGLUniformLocation | null = null;
    let uLamp: WebGLUniformLocation | null = null;

    if (gl) {
      const pr = gl.createProgram();
      if (pr) {
        const vs = gl.createShader(gl.VERTEX_SHADER);
        const fs = gl.createShader(gl.FRAGMENT_SHADER);
        if (vs && fs) {
          gl.shaderSource(vs, VERT);
          gl.compileShader(vs);
          gl.shaderSource(fs, FRAG);
          gl.compileShader(fs);
          if (
            gl.getShaderParameter(vs, gl.COMPILE_STATUS) &&
            gl.getShaderParameter(fs, gl.COMPILE_STATUS)
          ) {
            gl.attachShader(pr, vs);
            gl.attachShader(pr, fs);
            gl.bindAttribLocation(pr, 0, "a");
            gl.linkProgram(pr);
            gl.useProgram(pr);
            gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
            gl.bufferData(
              gl.ARRAY_BUFFER,
              new Float32Array([-1, -1, 3, -1, -1, 3]),
              gl.STATIC_DRAW,
            );
            gl.enableVertexAttribArray(0);
            gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
            uSize = gl.getUniformLocation(pr, "size");
            uScale = gl.getUniformLocation(pr, "scale");
            uLamp = gl.getUniformLocation(pr, "lamp");
          }
        }
      }
    }

    const pen = air.getContext("2d");
    const css = getComputedStyle(document.documentElement);
    const tint = [
      css.getPropertyValue("--hot-core").trim() || "#fff4c2",
      css.getPropertyValue("--hot").trim() || "#f97316",
      css.getPropertyValue("--stage-bad").trim() || "#e55b5b",
    ];

    const step = (now: number) => {
      s.raf = 0;
      if (disposed || document.hidden) return;
      const dt = Math.min(0.05, Math.max(0.001, (now - (s.last || now)) / 1000));
      s.last = now;
      const calm = isCalm();

      const w = stage.clientWidth;
      const h = stage.clientHeight;
      const k = Math.min(window.devicePixelRatio || 1, 1.5);
      if (w > 0 && h > 0 && (s.w !== w || s.h !== h)) {
        s.w = w;
        s.h = h;
        metal.width = Math.round(w * k);
        metal.height = Math.round(h * k);
        air.width = Math.round(w * k);
        air.height = Math.round(h * k);
        s.seen = "";
      }

      const baseLights = lightsRef?.current ? lightsRef.current() : [];
      const hasHot = baseLights.some(([, , , c]) => c === 0);
      const lamps: [number, number, number, number][] = baseLights.map(([x, y, str, c]) => [
        x,
        y,
        c === 0 && !calm ? str * (0.9 + 0.1 * Math.sin(now / 90 + x)) : str,
        c,
      ]);

      if (!calm && hasHot) {
        for (const [x, y, , c] of baseLights) {
          if (c === 0 && Math.random() < dt * 16) {
            const angle = -Math.PI / 2 - 0.9 * Math.random() + (Math.random() - 0.3) * 0.8;
            const v = 50 + Math.random() * 140;
            s.sparks.push({
              x,
              y,
              vx: Math.cos(angle) * v,
              vy: Math.sin(angle) * v,
              t: 0,
              life: 0.3 + Math.random() * 0.55,
              bad: false,
            });
          }
        }
      }

      if (s.sweep > 0) {
        s.sweep += dt / 1.4;
        if (s.sweep >= 1.15) {
          s.sweep = 0;
        } else {
          lamps.push([w * s.sweep, h / 2, Math.sin(Math.min(1, s.sweep) * Math.PI) * 1.15, 2]);
        }
      }

      let pointerMoving = false;
      if (s.want) {
        if (!s.hand) s.hand = [s.want[0], s.want[1], 0];
        const f = calm ? 1 : 1 - Math.exp(-dt * 9);
        for (let i = 0; i < 3; i++) {
          const delta = s.want[i] - s.hand[i];
          if (Math.abs(delta) > 0.015) pointerMoving = true;
          s.hand[i] += delta * f;
        }
        if (s.hand[2] > 0.01) lamps.push([s.hand[0], s.hand[1], s.hand[2] * 0.27, 2]);
      }

      const key = lamps.map((l) => l.map((x) => x.toFixed(2)).join(",")).join("|");
      if (metal.dataset.lights !== key) metal.dataset.lights = key;
      if (gl && uSize && uScale && uLamp && key !== s.seen) {
        s.seen = key;
        const data = new Float32Array(32);
        lamps.slice(0, 8).forEach((l, i) => data.set(l, i * 4));
        gl.viewport(0, 0, metal.width, metal.height);
        gl.uniform2f(uSize, metal.width, metal.height);
        gl.uniform1f(uScale, k);
        gl.uniform4fv(uLamp, data);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
      }

      if (pen && (s.sparks.length > 0 || s.drawn > 0)) {
        pen.setTransform(k, 0, 0, k, 0, 0);
        pen.clearRect(0, 0, w, h);
        pen.lineCap = "round";
        s.drawn = s.sparks.length;
        s.sparks = s.sparks.filter((sp) => (sp.t += dt) < sp.life);
        for (const sp of s.sparks) {
          sp.vy += 420 * dt;
          sp.x += sp.vx * dt;
          sp.y += sp.vy * dt;
          const q = sp.t / sp.life;
          pen.globalAlpha = 1 - q * q;
          pen.strokeStyle = sp.bad ? tint[2] : tint[q < 0.35 ? 0 : 1];
          pen.lineWidth = 1.7 * (1 - q * 0.6);
          pen.beginPath();
          pen.moveTo(sp.x, sp.y);
          pen.lineTo(sp.x - sp.vx * 0.022, sp.y - sp.vy * 0.022);
          pen.stroke();
        }
        pen.globalAlpha = 1;
      }

      // Stop scheduling rAF as soon as nothing on the surface is moving.
      if ((!calm && hasHot) || s.sweep > 0 || s.sparks.length > 0 || s.drawn > 0 || pointerMoving) {
        s.raf = requestAnimationFrame(step);
      }
    };

    const wake = () => {
      if (disposed || s.raf !== 0) return;
      s.last = performance.now();
      s.raf = requestAnimationFrame(step);
    };
    s.wake = wake;
    s.finish = () => {
      if (isCalm()) return;
      s.sweep = 0.001;
      wake();
    };
    s.burst = (x, y, count = 12, bad = false) => {
      if (isCalm()) return;
      for (let i = 0; i < count; i++) {
        const angle = -Math.PI * Math.random();
        const v = 60 + Math.random() * 200;
        s.sparks.push({
          x,
          y,
          vx: Math.cos(angle) * v,
          vy: Math.sin(angle) * v,
          t: 0,
          life: 0.35 + Math.random() * 0.6,
          bad,
        });
      }
      wake();
    };

    const onMove = (e: PointerEvent) => {
      const r = stage.getBoundingClientRect();
      s.want = [e.clientX - r.left, e.clientY - r.top, 1];
      wake();
    };
    const onLeave = () => {
      if (s.want) {
        s.want[2] = 0;
        wake();
      }
    };
    const onVisibility = () => {
      if (!document.hidden) wake();
    };
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(() => wake()) : null;
    ro?.observe(stage);

    stage.addEventListener("pointermove", onMove);
    stage.addEventListener("pointerleave", onLeave);
    document.addEventListener("visibilitychange", onVisibility);
    wake();

    return () => {
      disposed = true;
      if (s.raf !== 0) {
        cancelAnimationFrame(s.raf);
        s.raf = 0;
      }
      ro?.disconnect();
      stage.removeEventListener("pointermove", onMove);
      stage.removeEventListener("pointerleave", onLeave);
      document.removeEventListener("visibilitychange", onVisibility);
      metal.removeEventListener("webglcontextlost", plain);
      // A browser has only a few of these, so one that is not needed any more is given back. Not at once: React may put
      // the same canvas to use again, and its light would stay out.
      setTimeout(() => {
        if (!metal.isConnected) gl?.getExtension("WEBGL_lose_context")?.loseContext();
      }, 0);
    };
  }, [lightsRef]);

  // Whatever has changed around it may have changed where light comes from. It goes to rest by itself.
  useEffect(() => stateRef.current.wake());

  return (
    <>
      <canvas ref={metalRef} className="surface" aria-hidden="true" />
      <canvas ref={airRef} className="surface" aria-hidden="true" />
    </>
  );
});
