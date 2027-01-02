const RAMP = " `'.^:*;+!cxeoa#%&@";
const MOODS = {
  asleep: { iris: [122, 100, 170], open: 0.04, pupil: 1.2 },
  awake: { iris: [164, 122, 241], open: 1, pupil: 1 },
  looking: { iris: [186, 156, 243], open: 0.84, pupil: 0.72 },
  careful: { iris: [255, 92, 96], open: 1.04, pupil: 0.6 },
  working: { iris: [150, 89, 239], open: 0.92, pupil: 0.8 },
  pleased: { iris: [122, 226, 170], open: 0.96, pupil: 1.12 },
  lost: { iris: [150, 140, 160], open: 0.5, pupil: 1.25 },
};

const step = (a, b, x) => { const k = Math.min(1, Math.max(0, (x - a) / (b - a))); return k * k * (3 - 2 * k); };
const hash = (x, y) => { const v = Math.sin(x * 127.1 + y * 311.7) * 43758.5453; return v - Math.floor(v); };
function noise(x, y, wrap) {
  const i = Math.floor(x), j = Math.floor(y), u = x - i, v = y - j, s = u * u * (3 - 2 * u), t = v * v * (3 - 2 * v);
  const at = (a, b) => hash(((a % wrap) + wrap) % wrap, b);
  return (at(i, j) * (1 - s) + at(i + 1, j) * s) * (1 - t) + (at(i, j + 1) * (1 - s) + at(i + 1, j + 1) * s) * t;
}

export class Eye {
  constructor(canvas) {
    this.canvas = canvas;
    this.pen = canvas.getContext("2d", { alpha: false });
    this.calm = matchMedia("(prefers-reduced-motion: reduce)");
    this.mood = "asleep"; this.iris = [...MOODS.asleep.iris]; this.open = 0.04; this.pupil = 1.2;
    this.segments = 0; this.lit = 0; this.glow = [];
    this.gaze = [0, 0]; this.aim = [0, 0]; this.nextLook = 1; this.blinkAt = -9; this.nextBlink = 3;
    this.t = 0; this.last = 0;
    new ResizeObserver(() => this.fit()).observe(canvas);
    addEventListener("pointermove", (event) => this.follow(event), { passive: true });
    document.addEventListener("visibilitychange", () => this.run());
    this.calm.addEventListener("change", () => this.run());
    this.fit();
  }

  fit() {
    const { clientWidth: width, clientHeight: height } = this.canvas;
    const sharp = Math.min(2, devicePixelRatio || 1), size = `${width} ${height} ${sharp}`;
    if (!width || !height || size === this.fitted) return;
    this.fitted = size;
    this.canvas.width = width * sharp; this.canvas.height = height * sharp;
    this.pen.setTransform(sharp, 0, 0, sharp, 0, 0);
    this.size = Math.max(6.5, Math.min(10, height / 36));
    this.pen.font = `600 ${this.size}px ui-monospace, "Cascadia Mono", "SF Mono", "Roboto Mono", Menlo, Consolas, monospace`;
    this.pen.textBaseline = "top";
    this.cell = [this.pen.measureText("0").width, this.size * 1.1];
    this.columns = Math.ceil(width / this.cell[0]); this.rows = Math.ceil(height / this.cell[1]);
    this.width = width; this.height = height;
    this.draw(1);
    this.run();
  }

  feel(mood) {
    if (mood === this.mood) return;
    if (this.mood !== "asleep") this.blinkAt = this.t;
    this.mood = mood;
    this.run();
  }

  ring(total, lit = 0) { this.segments = total; this.lit = lit; this.run(); }

  look(x, y, seconds = 2) { this.aim = [x, y]; this.nextLook = this.t + seconds; }

  follow(event) {
    const box = this.canvas.getBoundingClientRect();
    const held = (value) => Math.max(-1, Math.min(1, value));
    this.look(held(((event.clientX - box.left) / box.width - 0.5) * 2), held(((event.clientY - box.top) / box.height - 0.5) * 1.4), 2.4);
  }

  run() {
    cancelAnimationFrame(this.frame);
    if (document.hidden || !this.columns) return;
    if (this.calm.matches) { this.settle(); this.draw(1); return; }
    const loop = (now) => {
      this.frame = requestAnimationFrame(loop);
      if (now - this.last < 55) return;
      const passed = Math.min(0.2, (now - this.last) / 1000); this.last = now; this.t += passed;
      this.move(passed);
    };
    this.frame = requestAnimationFrame(loop);
  }

  settle() {
    const mood = MOODS[this.mood];
    this.iris = [...mood.iris]; this.open = mood.open; this.pupil = mood.pupil; this.gaze = [0, 0];
    this.glow = Array.from({ length: this.segments }, (_, i) => (i < this.lit ? 1 : 0.34));
  }

  move(passed) {
    const mood = MOODS[this.mood], near = 1 - Math.exp(-passed * 6), slow = 1 - Math.exp(-passed * 3);
    this.iris = this.iris.map((part, i) => part + (mood.iris[i] - part) * near);
    this.open += (mood.open - this.open) * slow; this.pupil += (mood.pupil - this.pupil) * slow;
    this.glow.length = Math.min(this.glow.length, this.segments);
    for (let i = 0; i < this.segments; i++) {
      const want = i < this.lit ? 1 : 0.34, now = this.glow[i] ?? 0;
      if (want === 1 && now < 0.5) this.glow[i] = 1.9;
      else this.glow[i] = now + (want - now) * near;
    }
    if (this.t > this.nextLook) {
      const scan = this.mood === "looking" || this.mood === "working";
      this.aim = scan ? [this.aim[0] > 0 ? -0.85 : 0.85, 0.1] : Math.random() < 0.45 ? [0, 0.1] : [Math.random() * 1.2 - 0.6, Math.random() * 0.7 - 0.2];
      this.nextLook = this.t + (scan ? 1.1 : 1.8 + Math.random() * 2.6);
    }
    this.gaze = this.gaze.map((part, i) => part + (this.aim[i] - part) * (1 - Math.exp(-passed * 8)));
    if (this.t > this.nextBlink) { this.blinkAt = this.t; this.nextBlink = this.t + 2.8 + Math.random() * 4; }
    const since = this.t - this.blinkAt, shut = since < 0.5 ? Math.exp(-(((since - 0.13) / 0.08) ** 2)) : 0;
    this.draw(1 - shut);
  }

  draw(lid) {
    const { pen, columns, rows, width, height } = this, [across, down] = this.cell;
    const reach = Math.min(width * 0.44, height * 0.8), open = Math.max(0.03, this.open * lid);
    pen.fillStyle = "#09080c"; pen.fillRect(0, 0, width, height);
    for (let row = 0; row < rows; row++) {
      const y = ((row + 0.5) * down - height * 0.6) / reach;
      for (let column = 0; column < columns; column++) {
        const x = ((column + 0.5) * across - width / 2) / reach;
        const [r, g, b, letter] = this.light(x, y, open, column, row);
        const bright = Math.max(r, g, b);
        if (bright < 13) continue;
        const glyph = letter || RAMP[Math.min(RAMP.length - 1, Math.round((Math.min(255, bright) / 255) ** 0.7 * (RAMP.length - 1)))];
        const lift = Math.min(255 / bright, 1.4);
        pen.fillStyle = `rgb(${r * lift | 0},${g * lift | 0},${b * lift | 0})`;
        pen.fillText(glyph, column * across, row * down);
      }
    }
  }

  light(x, y, open, column, row) {
    const [tr, tg, tb] = this.iris, side = Math.max(0, 1 - x * x);
    const top = -0.58 * open * side ** 0.70, low = 0.42 * open * side ** 0.85;
    if (Math.abs(x) < 1 && y > top && y < low) return this.ball(x, y, y - top);
    const over = top - y, under = y - low, inside = Math.abs(x) < 1.02;
    const rim = !inside ? 0 : y < 0 ? 0.74 * Math.exp(-((Math.max(over, 0) / 0.035) ** 2)) : 0.44 * Math.exp(-((Math.max(under, 0) / 0.03) ** 2));
    const crease = Math.abs(x) < 1.08 ? 0.30 * Math.exp(-(((over - 0.13 - 0.03 * side) / 0.03) ** 2)) * step(1.08, 0.6, Math.abs(x)) : 0;
    let letter = "", strength = Math.max(rim, crease);
    if (over > 0 && over < 0.11 + 0.05 * side && Math.abs(x) < 0.95 && column % 2 === 0) {
      strength = Math.max(strength, 0.55 * (1 - over / 0.17)); letter = x < -0.18 ? "\\" : x > 0.18 ? "/" : "|";
    }
    if (strength > 0.06) return [150 * strength + tr * 0.25 * strength, 138 * strength + tg * 0.25 * strength, 182 * strength + tb * 0.25 * strength, letter];
    const away = Math.hypot(x * 0.8, y * 1.25), haze = 0.15 * Math.exp(-(((away - 0.72) / 0.32) ** 2)) * (0.6 + 0.6 * noise(column * 0.5, row * 0.6 + this.t * 0.12, 997));
    const star = hash(column, row + 7) > 0.988 ? 0.34 * (0.7 + 0.3 * Math.sin(this.t * 1.3 + column)) * step(0.7, 1, away) : 0;
    return [tr * haze + 170 * star, tg * haze + 160 * star, tb * haze + 215 * star, star > haze ? "." : ""];
  }

  ball(x, y, below) {
    const [tr, tg, tb] = this.iris, gx = this.gaze[0] * 0.32, gy = this.gaze[1] * 0.14;
    const u = (x - gx) / 0.45, v = (y - gy) / 0.45, r = Math.hypot(u, v), turn = Math.atan2(v, u) / (Math.PI * 2) + 0.5;
    const round = Math.sqrt(Math.max(0, 1 - (x * x + y * y) * 0.82)), key = 0.72 + 0.5 * (-x * 0.42 - y * 0.55);
    const shade = step(-0.02, 0.24, below) * (0.35 + 0.65 * round);
    const glint = Math.max(1 - step(0.05, 0.08, Math.hypot(x - gx * 0.6 + 0.12, y - gy * 0.6 + 0.15)),
                           0.6 * (1 - step(0.02, 0.045, Math.hypot(x - gx * 0.6 - 0.13, y - gy * 0.6 - 0.12))));
    let colour;
    if (r < 1) {
      const pupil = Math.min(0.56, 0.28 * this.pupil), fibre = 0.6 * noise(turn * 34, r * 2.4, 34) + 0.4 * noise(turn * 17, r * 5 + 9, 17);
      const collar = Math.exp(-(((r - pupil - 0.15) / 0.06) ** 2));
      const edge = this.segments ? 0.66 : 0.80;
      let glow = (0.30 + 1.05 * fibre ** 1.5 + 0.34 * collar + 0.34 * (u * 0.5 + v * 0.62)) * (1 - 0.86 * step(edge, edge + 0.12, r));
      glow *= step(pupil - 0.04, pupil + 0.05, r);
      if (this.mood === "looking") glow *= 0.8 + 0.6 * Math.exp(-(((v + 1 - (this.t * 0.9 % 2)) / 0.13) ** 2));
      colour = [tr * glow, tg * glow, tb * glow];
      if (this.segments && r > 0.76 && r < 0.98) {
        const place = ((turn + 0.25) % 1) * this.segments, index = Math.floor(place), gap = Math.min(place - index, index + 1 - place) / this.segments;
        if (gap > 0.008) {
          const on = this.glow[index] ?? 0;
          colour = [tr * on * 0.8 + 70 * Math.max(0, on - 0.34), tg * on * 0.8 + 80 * Math.max(0, on - 0.34), tb * on * 0.8 + 60 * Math.max(0, on - 0.34)];
        }
      }
    } else {
      const white = 226 * key * (1 - 0.35 * (1 - step(1, 1.25, r)));
      colour = [white, white * 0.95, white * 1.02];
    }
    return colour.map((part) => Math.min(255, part * shade * (1 - glint) + 250 * glint));
  }
}
