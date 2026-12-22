# -*- coding: utf-8 -*-
"""Генератор "залипалок": шарик прыгает внутри вращающихся колец и ищет выход.
Рисует сам (numpy + cv2), кадры отдаёт в ffmpeg. Каждое видео не похоже на остальные:
свои цвета, число колец, скорость, размер шарика, фон.
Запуск отдельно:  python balls.py 15   (15 длинных видео в папку "залипалки")."""
import math
import os
import random
import subprocess
import sys

import cv2
import numpy as np

W, H, FPS = 720, 640, 30
S = W / 1080.0          # все скорости и толщины заданы для 1080 и пересчитываются
MIN_SEC, MAX_SEC = 75, 170

PALETTES = [
    [(255, 80, 200), (80, 220, 255), (255, 230, 90), (120, 255, 150)],      # неон
    [(255, 140, 60), (255, 90, 120), (255, 200, 90), (255, 120, 200)],      # закат
    [(90, 255, 200), (60, 200, 255), (120, 160, 255), (200, 120, 255)],     # море
    [(255, 255, 255), (200, 200, 255), (160, 220, 255), (255, 200, 230)],   # лёд
    [(80, 255, 120), (200, 255, 80), (80, 255, 220), (255, 255, 120)],      # кислота
    [(255, 70, 70), (255, 150, 60), (255, 220, 80), (255, 100, 160)],       # огонь
]


def _hsv(h):
    c = cv2.cvtColor(np.uint8([[[int(h) % 180, 230, 255]]]), cv2.COLOR_HSV2RGB)[0, 0]
    return int(c[0]), int(c[1]), int(c[2])


def _bg(rng):
    top = np.array([rng.randint(8, 30), rng.randint(5, 25), rng.randint(15, 45)], float)
    bot = np.array([rng.randint(0, 12), rng.randint(0, 12), rng.randint(0, 20)], float)
    k = np.linspace(0, 1, H)[:, None, None]
    return (top * (1 - k) + bot * k).repeat(W, axis=1).astype(np.uint8)       # RGB


class Escape:
    """Шарик внутри колец. В каждом кольце есть дырка, кольца вращаются. Вылетел - кольцо лопается."""

    def __init__(self, rng, pal):
        self.rng, self.pal = rng, pal
        self.cx, self.cy = W / 2, H / 2 + 10
        n = rng.randint(4, 7)
        outer = min(W, H) * 0.46
        inner = outer * rng.uniform(0.22, 0.3)
        self.r_ball = max(10, inner * rng.uniform(0.13, 0.2))
        self.g = rng.uniform(1300, 1900) * S
        self.rings = []
        for i in range(n):
            r = inner + (outer - inner) * i / (n - 1)
            self.rings.append({"r": r, "a": rng.uniform(0, 6.28), "w": rng.choice([-1, 1]) * rng.uniform(0.4, 1.3),
                               "gap": rng.uniform(0.5, 0.8) - 0.03 * i, "col": pal[i % len(pal)], "alive": True,
                               "pop": 0.0})
        self.parts = []
        self.trail = []
        self.rounds = 0
        self.t = 0.0
        self.done = False
        self.stop_after = False
        self.round_starts = [0.0]
        self.new_ball()

    def new_ball(self):
        a = self.rng.uniform(0, 6.28)
        r0 = self.rings[0]["r"] * 0.3
        self.p = np.array([self.cx + math.cos(a) * r0, self.cy + math.sin(a) * r0])
        self.v = np.array([self.rng.uniform(-400, 400), self.rng.uniform(-400, 0)]) * S
        self.trail = []
        self.hue = self.rng.uniform(0, 180)

    def burst(self, col, n=36, at=None):
        at = self.p if at is None else at
        for _ in range(n):
            a = self.rng.uniform(0, 6.28)
            s = self.rng.uniform(150, 650) * S
            self.parts.append([at[0], at[1], math.cos(a) * s, math.sin(a) * s, 1.0, col])

    def step(self, dt):
        self.t += dt
        if self.done:
            for p in self.parts:
                p[0] += p[2] * dt
                p[1] += p[3] * dt
                p[3] += 500 * S * dt
                p[4] -= dt * 1.2
            self.parts = [p for p in self.parts if p[4] > 0]
            return
        for rg in self.rings:
            rg["a"] += rg["w"] * dt
            if not rg["alive"]:
                rg["pop"] = max(0.0, rg["pop"] - dt * 2.2)
        sub = 4
        for _ in range(sub):
            self._phys(dt / sub)
        for p in self.parts:
            p[0] += p[2] * dt
            p[1] += p[3] * dt
            p[3] += 500 * S * dt
            p[4] -= dt * 1.4
        self.parts = [p for p in self.parts if p[4] > 0]
        self.trail.append(self.p.copy())
        self.trail = self.trail[-26:]

    def _phys(self, dt):
        self.v[1] += self.g * dt
        self.p += self.v * dt
        d = self.p - (self.cx, self.cy)
        dist = math.hypot(*d)
        ang = math.atan2(d[1], d[0])
        for rg in self.rings:
            if not rg["alive"]:
                continue
            # кольцо - тонкая стенка на радиусе r; шарик внутри не должен пересечь её, если не в дырке
            if dist + self.r_ball >= rg["r"] and dist - self.r_ball <= rg["r"] + 12 * S:
                diff = (ang - rg["a"] + math.pi) % (2 * math.pi) - math.pi
                if abs(diff) < rg["gap"] / 2 and dist < rg["r"] + 2:
                    continue                      # в дырке: пролетает
                if dist + self.r_ball >= rg["r"] and dist < rg["r"]:
                    n = d / max(dist, 1e-6)
                    self.p = np.array([self.cx, self.cy]) + n * (rg["r"] - self.r_ball)
                    vn = float(np.dot(self.v, n))
                    if vn > 0:
                        self.v -= 2 * vn * n
                        self.v *= 1.015
                        sp = math.hypot(*self.v)
                        if sp > 1700 * S:
                            self.v *= 1700 * S / sp
                        self.burst(rg["col"], 4, self.p)
                    d = self.p - (self.cx, self.cy)
                    dist = math.hypot(*d)
        # какое кольцо осталось снаружи? если шарик вышел за живое кольцо - оно лопается
        for rg in self.rings:
            if rg["alive"] and dist - self.r_ball > rg["r"] + 6 * S:
                rg["alive"], rg["pop"] = False, 1.0
                self.burst(rg["col"], 46, np.array([self.cx + math.cos(rg["a"]) * rg["r"],
                                                    self.cy + math.sin(rg["a"]) * rg["r"]]))
        alive = [r for r in self.rings if r["alive"]]
        if not alive and dist > self.rings[-1]["r"] + 60 * S:
            self.rounds += 1
            self.burst(self.pal[self.rounds % len(self.pal)], 90)
            if self.stop_after:             # логический конец видео: шарик вылетел, все кольца лопнули
                self.done = True
                return
            self.round_starts.append(self.t)
            for rg in self.rings:
                rg["alive"], rg["a"] = True, self.rng.uniform(0, 6.28)
            self.new_ball()

    def draw(self, img, glow):
        for rg in self.rings:
            if rg["alive"]:
                a0 = math.degrees(rg["a"] + rg["gap"] / 2)
                a1 = math.degrees(rg["a"] - rg["gap"] / 2) + 360
                for im, th in ((glow, max(3, int(14 * S))), (img, max(2, int(5 * S)))):
                    cv2.ellipse(im, (int(self.cx), int(self.cy)), (int(rg["r"]), int(rg["r"])), 0, a0, a1, rg["col"], th,
                                cv2.LINE_AA)
            elif rg["pop"] > 0:
                rr = int(rg["r"] * (1 + (1 - rg["pop"]) * 0.25))
                cv2.circle(glow, (int(self.cx), int(self.cy)), rr, rg["col"], max(1, int(6 * S * rg["pop"])), cv2.LINE_AA)
        n = len(self.trail)
        col = _hsv(self.hue + self.t * 40)
        for p in self.parts:
            c = tuple(int(v * max(0.0, p[4])) for v in p[5])
            cv2.circle(glow, (int(p[0]), int(p[1])), max(2, int(4 * S)), c, -1, cv2.LINE_AA)
        if self.done:
            return
        for i, p in enumerate(self.trail):
            k = (i + 1) / n
            cv2.circle(glow, (int(p[0]), int(p[1])), int(self.r_ball * (0.4 + 0.6 * k)),
                       tuple(int(c * k) for c in col), -1, cv2.LINE_AA)
        cv2.circle(img, (int(self.p[0]), int(self.p[1])), int(self.r_ball), col, -1, cv2.LINE_AA)
        cv2.circle(img, (int(self.p[0] - self.r_ball * 0.3), int(self.p[1] - self.r_ball * 0.3)),
                   max(2, int(self.r_ball * 0.3)), (255, 255, 255), -1, cv2.LINE_AA)


class Multiply:
    """Шарики внутри круга: каждый удар о стенку добавляет ещё один шарик, круг светится сильнее."""

    def __init__(self, rng, pal):
        self.rng, self.pal = rng, pal
        self.cx, self.cy = W / 2, H / 2 + 10
        self.R = min(W, H) * 0.45
        self.r_ball = rng.uniform(14, 22) * S
        self.g = rng.uniform(900, 1500) * S
        self.balls = []
        self.flash = 0.0
        self.spin = 0.0
        self.t = 0.0
        self.rounds = 0
        self.done = False
        self.stop_after = False
        self.round_starts = [0.0]
        self.parts = []
        self.add(1)

    def add(self, k):
        for _ in range(k):
            if len(self.balls) >= 70:
                return
            a = self.rng.uniform(0, 6.28)
            r = self.R * 0.4
            self.balls.append({"p": np.array([self.cx + math.cos(a) * r, self.cy + math.sin(a) * r * 0.6]),
                               "v": np.array([self.rng.uniform(-500, 500), self.rng.uniform(-500, 100)]) * S,
                               "col": self.pal[len(self.balls) % len(self.pal)], "tr": []})

    def step(self, dt):
        self.t += dt
        self.spin += dt * 0.6
        self.flash = max(0.0, self.flash - dt * 3)
        for p in self.parts:
            p[0] += p[2] * dt
            p[1] += p[3] * dt
            p[3] += 500 * S * dt
            p[4] -= dt * 1.2
        self.parts = [p for p in self.parts if p[4] > 0]
        if self.done:
            return
        for _ in range(3):
            for b in list(self.balls):
                b["v"][1] += self.g * dt / 3
                b["p"] += b["v"] * dt / 3
                d = b["p"] - (self.cx, self.cy)
                dist = math.hypot(*d)
                if dist + self.r_ball >= self.R:
                    n = d / max(dist, 1e-6)
                    b["p"] = np.array([self.cx, self.cy]) + n * (self.R - self.r_ball)
                    vn = float(np.dot(b["v"], n))
                    if vn > 0:
                        b["v"] -= 2 * vn * n
                        b["v"] *= 1.01
                        sp = math.hypot(*b["v"])
                        if sp > 1500 * S:
                            b["v"] *= 1500 * S / sp
                        self.flash = 1.0
                        if self.rng.random() < 0.5:
                            self.add(1)
        for b in self.balls:
            b["tr"].append(b["p"].copy())
            b["tr"] = b["tr"][-10:]
        if len(self.balls) >= 70:
            self.rounds += 1
            for b in self.balls:              # все шарики лопаются салютом
                for _ in range(4):
                    a = self.rng.uniform(0, 6.28)
                    sp = self.rng.uniform(100, 500) * S
                    self.parts.append([b["p"][0], b["p"][1], math.cos(a) * sp, math.sin(a) * sp, 1.0, b["col"]])
            self.flash = 1.0
            self.balls = []
            if self.stop_after:
                self.done = True
                return
            self.round_starts.append(self.t)
            self.add(1)

    def draw(self, img, glow):
        col = self.pal[0]
        th = int((6 + 8 * self.flash) * S)
        cv2.circle(glow, (int(self.cx), int(self.cy)), int(self.R), col, th + 6, cv2.LINE_AA)
        cv2.circle(img, (int(self.cx), int(self.cy)), int(self.R), col, max(2, int(5 * S)), cv2.LINE_AA)
        for p in self.parts:
            c = tuple(int(v * max(0.0, p[4])) for v in p[5])
            cv2.circle(glow, (int(p[0]), int(p[1])), max(2, int(4 * S)), c, -1, cv2.LINE_AA)
        if self.done:
            return
        for b in self.balls:
            for i, p in enumerate(b["tr"]):
                k = (i + 1) / len(b["tr"])
                cv2.circle(glow, (int(p[0]), int(p[1])), int(self.r_ball * k), tuple(int(c * k * 0.7) for c in b["col"]),
                           -1, cv2.LINE_AA)
            cv2.circle(img, (int(b["p"][0]), int(b["p"][1])), int(self.r_ball), b["col"], -1, cv2.LINE_AA)
        txt = str(len(self.balls))
        (tw, tht), _ = cv2.getTextSize(txt, cv2.FONT_HERSHEY_DUPLEX, 3.0 * S, 4)
        cv2.putText(img, txt, (int(self.cx - tw / 2), int(self.cy + tht / 2)), cv2.FONT_HERSHEY_DUPLEX, 3.0 * S,
                    (70, 70, 90), 4, cv2.LINE_AA)


def render(path, seed, seconds=None, ffmpeg="ffmpeg", kind=None):
    """Рисует одно видео. Длина около `seconds` (или 70-130 сек), но кончается всегда на логическом конце:
    шарик вылетел из всех колец (или шариков набралось 70) и всё салютом лопнуло.
    Рядом кладёт файл .json с моментами, где начинаются раунды."""
    import json
    rng = random.Random(seed)
    pal = list(rng.choice(PALETTES))
    rng.shuffle(pal)
    kind = kind or ("escape" if seed % 3 else "multiply")
    sim = Escape(rng, pal) if kind == "escape" else Multiply(rng, pal)
    target = seconds or rng.uniform(70, 130)
    bg = _bg(rng)
    cmd = [ffmpeg, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
           "-i", "-", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "29", "-pix_fmt", "yuv420p",
           "-movflags", "+faststart", path]
    pr = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    frames, tail = 0, 0
    try:
        while True:
            sim.step(1 / FPS)
            if sim.t >= target:
                sim.stop_after = True
            img = bg.copy()
            glow = np.zeros_like(img)
            sim.draw(img, glow)
            g = cv2.GaussianBlur(cv2.resize(glow, (W // 3, H // 3)), (0, 0), 5)
            g = cv2.resize(g, (W, H))
            out = cv2.add(cv2.add(img, glow // 2), g)
            pr.stdin.write(out.tobytes())
            frames += 1
            if sim.done:
                tail += 1
                if tail > FPS * 1.5 or not sim.parts:
                    break
            if sim.t > target + 120:        # страховка: что-то пошло не так
                break
        pr.stdin.close()
    except (BrokenPipeError, OSError):
        pass
    err = pr.stderr.read().decode(errors="replace")
    pr.wait()
    if pr.returncode:
        raise RuntimeError("ffmpeg: " + err[-300:])
    with open(os.path.splitext(path)[0] + ".json", "w", encoding="utf-8") as f:
        json.dump({"dur": round(frames / FPS, 2), "rounds": [round(x, 2) for x in sim.round_starts], "kind": kind}, f)
    return path


def generate(folder, count=15, seconds=None, ffmpeg="ffmpeg", log=print):
    os.makedirs(folder, exist_ok=True)
    have = [f for f in os.listdir(folder) if f.startswith("шарик_") and f.endswith(".mp4")]
    start = len(have) + 1
    for i in range(count):
        n = start + i
        path = os.path.join(folder, f"шарик_{n:02d}.mp4")
        log(f"Рисую залипалку {i + 1}/{count} (длинная, около минуты-двух; кончается, когда шарик вырвался)...")
        render(path, seed=5000 + n * 7919, seconds=seconds, ffmpeg=ffmpeg)
    log(f"Готово: {count} видео в папке {folder}")


if __name__ == "__main__":
    c = int(sys.argv[1]) if len(sys.argv) > 1 else 15
    s = int(sys.argv[2]) if len(sys.argv) > 2 else None
    generate("залипалки", c, s)
