import { useEffect, useRef, useState } from "react";
import { useI18n } from "./i18n";

const tau = Math.PI * 2;
const { sin, cos } = Math;
const media = "(prefers-reduced-motion: reduce)";

type Focus = { name: string; score: number };
type Props = { focus?: Focus; signature?: string; share?: number };

export function OrbitBrand() {
  const { t } = useI18n();
  return (
    <span className="orbit-brand">
      <svg
        viewBox="0 0 40 40"
        width="37"
        height="37"
        fill="none"
        aria-hidden="true"
      >
        <g
          stroke="currentColor"
          strokeWidth="1.9"
          transform="rotate(-36 20 20)"
        >
          <circle cx="20" cy="20" r="15.1" />
          <ellipse cx="20" cy="20" rx="18.9" ry="8.5" />
          <ellipse cx="20" cy="20" rx="20.6" ry="3.1" />
        </g>
        <circle
          cx="27"
          cy="6.7"
          r="3.2"
          fill="currentColor"
          stroke="var(--bg)"
          strokeWidth="1.4"
        />
      </svg>
      {t("星鉴")}<span>{t("模型观测台")}</span>
    </span>
  );
}

// Compute a tilted bundle of light filaments in 3D. A stable seed keeps
// each trace continuous across frames. The outer arc alone encodes a share.
function instrument(canvas: HTMLCanvasElement) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  let seed = 197;
  const rand = () =>
    (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296;
  const dust = Array.from({ length: 990 }, () => ({
    x: (rand() - 0.5) * 540,
    y: (rand() - 0.5) * 420,
    r: 0.15 + rand() ** 3 * 0.85,
    a: rand(),
  }));
  const streams = Array.from({ length: 110 }, (_, i) => ({
    v: (tau * i) / 110,
    jitter: rand(),
    phase: rand(),
    radius: 0.75 + rand() * 0.25,
  }));
  const count = 156;
  const angles = Array.from({ length: count + 1 }, (_, i) => {
    const a = (tau * i) / count;
    return { a, x: cos(a), y: sin(a), sparkle: rand() };
  });
  const glow = (
    x: number,
    y: number,
    r: number,
    color: string,
    strength: number,
  ) => {
    const g = ctx.createRadialGradient(x, y, 0, x, y, r);
    g.addColorStop(0, color);
    g.addColorStop(1, color + "00");
    ctx.globalAlpha = strength;
    ctx.fillStyle = g;
    ctx.fillRect(x - r, y - r, 2 * r, 2 * r);
  };
  return (
    time: number,
    light: boolean,
    mx: number,
    my: number,
    share: number,
    key: number,
    highlighted: number,
  ) => {
    const w = canvas.width,
      h = canvas.height;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.save();
    ctx.translate(w / 2, h / 2);
    const unit = Math.min(w / 482, h / 406);
    ctx.scale(unit, unit);
    const color = light ? "#b64014" : "#ffb373";
    const pale = light ? "#4f3e79" : "#f4e5d8";
    ctx.fillStyle = pale;
    for (const star of dust) {
      ctx.globalAlpha = star.a * (0.43 + 0.25 * sin(time * 1.8 + star.y));
      ctx.fillRect(
        star.x + star.a * mx * 9,
        star.y + star.a * my * 9,
        star.r,
        star.r,
      );
    }
    ctx.translate(mx * 4, my * 4 - 4);
    ctx.rotate(-0.42 + sin(time * 0.39) * 0.046 + 0.18 * mx);
    glow(80, -35, 175, light ? "#fbac79" : "#b04625", light ? 0.18 : 0.26);
    glow(-91, 22, 155, light ? "#c3b8ff" : "#6c59b1", light ? 0.2 : 0.32);
    const tilt = 0.72 + 0.052 * sin(time * 0.67) + 0.14 * my;
    // Thin etched calibration rings.
    for (const radius of [203, 213]) {
      ctx.beginPath();
      ctx.lineWidth = 0.65;
      ctx.globalAlpha = radius === 203 ? 0.25 : 0.14;
      ctx.strokeStyle = pale;
      ctx.ellipse(0, 0, radius, radius * tilt, 0, 0, tau);
      ctx.stroke();
    }
    ctx.lineWidth = 0.9;
    ctx.globalAlpha = 0.36;
    ctx.beginPath();
    for (let i = 0; i < 120; i++) {
      const a = (i * tau) / 120,
        r = 211 + (i % 10 === 0 ? 6 : 1.2);
      ctx.moveTo(208 * cos(a), 208 * tilt * sin(a));
      ctx.lineTo(r * cos(a), r * tilt * sin(a));
    }
    ctx.stroke();
    ctx.globalCompositeOperation = light ? "source-over" : "lighter";
    const glowAngle = -0.7 + 0.33 * sin(time * 0.5);
    const spin = time * 0.46 + key * 0.016 + mx * 0.38;
    const wave = time * 0.57 + key * 0.013 + my * 0.45;
    const d = new Float32Array(2 * (count + 1));
    const ink = ctx.createLinearGradient(-190, -16, 135, 80);
    const colors = light
      ? ["#35478e", "#7358a6", "#c35542", "#d6400a", "#b7520e"]
      : ["#7868e8", "#b193dc", "#ff9169", "#ff6134", "#ffa35c"];
    colors.forEach((c, i) => ink.addColorStop(i / 4, c));
    glow(128 * cos(glowAngle), 116 * tilt * sin(glowAngle), 125, color, 0.12);
    for (const strand of streams) {
      const { v, phase, radius, jitter } = strand;
      const width = 38 * radius;
      const sv = sin(v + wave);
      // Project the cross-section of a twisted torus, with perspective.
      ctx.beginPath();
      for (let i = 0; i <= count; i++) {
        const { a, x, y } = angles[i];
        const b = v + 2 * a + spin;
        const u = cos(b),
          z = sin(b);
        const r =
          130 +
          width * u +
          12 * sin(3 * a - wave + sv * 0.6) +
          7 * sv +
          9 * cos(a + spin);
        const height =
          (width + 14) * z +
          23 * sin(2 * a + wave) +
          8 * sin(4 * a + spin + sv) +
          highlighted * 9 * u;
        const depth = r * y * 0.58 + height * 0.8;
        const s = 1 / (1 - depth / 1120);
        const px = (d[2 * i] = r * x * s);
        const py = (d[2 * i + 1] = (r * y * tilt - height * 0.68) * s);
        ctx.lineTo(px, py);
      }
      ctx.strokeStyle = ink;
      ctx.lineWidth = 0.48 + phase * 0.46;
      ctx.globalAlpha =
        (light ? 0.12 : 0.071) + 0.16 * jitter ** 3 + 0.065 * (sv + 1);
      ctx.stroke();
      ctx.fillStyle = light ? "#963911" : "#ffd29f";
      ctx.globalAlpha = 0.28 + 0.44 * jitter;
      for (let i = 0; i < count; i += 3) {
        const j = (i + Math.floor(phase * count)) % count;
        const dot = 0.25 + angles[j].sparkle * jitter * 1.1;
        ctx.fillRect(d[2 * j], d[2 * j + 1], dot, dot);
      }
      // Independent glints follow the actual projected trajectory.
      const f = ((phase + time * (0.039 + jitter * 0.046)) % 1) * count;
      const j = Math.floor(f) * 2;
      const x = d[j] + (d[j + 2] - d[j]) * (f % 1);
      const y = d[j + 1] + (d[j + 3] - d[j + 1]) * (f % 1);
      if (phase > 0.78) glow(x, y, 6 + jitter * 5, color, light ? 0.15 : 0.41);
      ctx.globalAlpha = 0.9;
      ctx.beginPath();
      ctx.arc(x, y, 0.6 + phase * 0.86, 0, tau);
      ctx.fill();
    }
    ctx.globalCompositeOperation = "source-over";
    if (share > 0) {
      // Canvas ellipse parameters are not polar angles. Use a circular
      // normalized dial in the orbit's own plane, before projection.
      const start = -Math.PI * 0.73;
      const end = start + tau * share;
      ctx.strokeStyle = color;
      ctx.globalAlpha = 0.86;
      ctx.lineWidth = 1.75 + highlighted;
      ctx.beginPath();
      ctx.ellipse(0, 0, 203, 203 * tilt, 0, start, end);
      ctx.stroke();
      const x = 203 * cos(end),
        y = 203 * tilt * sin(end);
      glow(x, y, 21, color, 0.7);
      ctx.globalAlpha = 1;
      ctx.fillStyle = light ? "#af3e00" : "#fff4e3";
      ctx.beginPath();
      ctx.arc(x, y, 3.8, 0, tau);
      ctx.fill();
    }
    ctx.restore();
  };
}

export function OrbitArt({ focus, signature = "", share = 0 }: Props) {
  const { locale } = useI18n();
  const ref = useRef<HTMLCanvasElement>(null);
  const [running, setRunning] = useState(() => !matchMedia(media).matches);
  const target = useRef({ share: 0, key: 0, running, on: false });
  const redraw = useRef<() => void>(() => {});
  useEffect(() => {
    const pref = matchMedia(media);
    const change = () => setRunning(!pref.matches);
    change();
    pref.addEventListener("change", change);
    return () => pref.removeEventListener("change", change);
  }, []);
  useEffect(() => {
    const key = [...(signature + (focus?.name ?? ""))].reduce(
      (h, c) => (h * 31 + c.charCodeAt(0)) % 251,
      0,
    );
    target.current = {
      share: focus?.score ?? share,
      key,
      running,
      on: !!focus,
    };
    redraw.current();
  }, [focus?.name, focus?.score, signature, running, share]);

  useEffect(() => {
    const canvas = ref.current!;
    const draw = instrument(canvas);
    if (!draw) return;
    let frame = 0,
      last = 0,
      time = 0,
      visible = true;
    let x = 0,
      y = 0,
      key = target.current.key,
      share = target.current.share,
      highlight = 0;
    let pointer: { x: number; y: number } | null = null;
    const move = (event: PointerEvent) => {
      if (event.pointerType === "touch" || !target.current.running) return;
      pointer = { x: event.clientX, y: event.clientY };
    };
    const release = () => {
      pointer = null;
    };
    // Sample once per rendered frame. The art's centre is the neutral point;
    // a smooth falloff keeps even the far corners responsive without clipping.
    const follow = (dt: number) => {
      let dx = 0,
        dy = 0;
      if (pointer) {
        const rect = canvas.getBoundingClientRect();
        const reachX = Math.max(rect.width * 0.65, window.innerWidth * 0.29, 1);
        const reachY = Math.max(
          rect.height * 0.78,
          window.innerHeight * 0.35,
          1,
        );
        dx =
          0.92 * Math.tanh((pointer.x - rect.left - rect.width / 2) / reachX);
        dy =
          0.74 * Math.tanh((pointer.y - rect.top - rect.height / 2) / reachY);
      }
      const ease = 1 - Math.exp(-dt * (pointer ? 10 : 4.8));
      x += (dx - x) * ease;
      y += (dy - y) * ease;
    };
    const show = (now: number) => {
      if (!visible || document.hidden || !canvas.width || !canvas.height)
        return;
      const to = target.current;
      if (to.running) frame = requestAnimationFrame(show);
      const dt = Math.min(0.07, (now - last) / 1000);
      if (to.running && last > 0 && dt < 0.032) return;
      last = now;
      if (to.running) {
        time += dt;
        follow(dt);
      }
      const f = to.running ? 1 - Math.exp(-dt * 7) : 1;
      key += (to.key - key) * f;
      highlight += (+to.on - highlight) * f;
      share += (to.share - share) * f;
      draw(
        time,
        document.documentElement.dataset.theme !== "dark",
        x,
        y,
        share,
        key,
        highlight,
      );
    };
    const wake = () => {
      cancelAnimationFrame(frame);
      frame = 0;
      last = 0;
      if (document.hidden || !target.current.running) release();
      show(performance.now());
    };
    // Candidate hover updates the target; keep the current animation clock.
    redraw.current = () => {
      if (!frame || !target.current.running) wake();
    };
    const resize = new ResizeObserver(() => {
      const scale = Math.min(devicePixelRatio, 2);
      canvas.width = Math.round(canvas.clientWidth * scale);
      canvas.height = Math.round(canvas.clientHeight * scale);
      wake();
    });
    const inView = new IntersectionObserver((entries) => {
      visible = entries[0].isIntersecting;
      wake();
    });
    const theme = new MutationObserver(wake);
    theme.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });
    resize.observe(canvas);
    inView.observe(canvas);
    document.addEventListener("visibilitychange", wake);
    window.addEventListener("pointermove", move, { passive: true });
    document.documentElement.addEventListener("pointerleave", release);
    window.addEventListener("pointercancel", release);
    window.addEventListener("blur", release);
    return () => {
      resize.disconnect();
      inView.disconnect();
      theme.disconnect();
      cancelAnimationFrame(frame);
      document.removeEventListener("visibilitychange", wake);
      window.removeEventListener("pointermove", move);
      document.documentElement.removeEventListener("pointerleave", release);
      window.removeEventListener("pointercancel", release);
      window.removeEventListener("blur", release);
    };
  }, []);
  return (
    <div className="orbit-art" data-running={running}>
      <canvas ref={ref} aria-hidden="true" />
      {focus && (
        <output className="orbit-readout" key={focus.name}>
          {focus.name}{" "}
          <b>
            {(focus.score * 100).toLocaleString(locale, {
              maximumFractionDigits: 1,
            })}
            %
          </b>
        </output>
      )}
    </div>
  );
}
