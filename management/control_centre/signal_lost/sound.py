"""Signal Lost's sounds, made from numbers at first use, and a small player that can layer them.

Nothing is downloaded. The files are written once to a cache folder. On Windows they play through
winmm's MCI, which can play several at once; elsewhere through paplay, aplay or afplay if present.
Without any of those the game is silent.
"""
import math
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

RATE = 22050
CACHE = Path(tempfile.gettempdir()) / "actualic-signal-lost-v1"


def _np():
    import numpy as np
    return np


def _time(seconds):
    np = _np()
    return np.arange(int(seconds * RATE), dtype=np.float64) / RATE


def _noise(seconds, seed):
    np = _np()
    return np.random.default_rng(seed).uniform(-1, 1, int(seconds * RATE))


def _lowpass(signal, amount):
    """A one-pole filter; amount near 1 keeps only the low end."""
    np = _np()
    out = np.empty_like(signal)
    level = 0.0
    keep = 1 - amount
    for i, value in enumerate(signal):  # short sounds only, so a plain loop is fine
        level += keep * (value - level)
        out[i] = level
    return out


def _smooth(signal, width):
    np = _np()
    kernel = np.ones(width) / width
    return np.convolve(signal, kernel, mode="same")


def _envelope(length, attack, release):
    np = _np()
    env = np.ones(length)
    a, r = max(1, int(attack * RATE)), max(1, int(release * RATE))
    env[:a] = np.linspace(0, 1, a)
    env[-r:] *= np.linspace(1, 0, r)
    return env


def _stereo(left, right=None):
    np = _np()
    right = left if right is None else right
    return np.stack([left, right], axis=1)


def drone(seed, base, seconds=24.0, grit=0.25):
    """Low detuned tones that beat against each other, with a breath of filtered noise."""
    np = _np()
    t = _time(seconds)
    rng = np.random.default_rng(seed)
    left = right = 0
    for k, ratio in enumerate((1.0, 1.007, 1.5, 2.013, 0.5)):
        phase = rng.uniform(0, math.tau)
        wobble = 0.6 * np.sin(math.tau * rng.uniform(0.03, 0.11) * t)
        tone = np.sin(math.tau * base * ratio * t + phase + wobble) / (k + 1.4)
        left = left + tone * (1 + 0.3 * np.sin(math.tau * 0.07 * t + k))
        right = right + tone * (1 + 0.3 * np.cos(math.tau * 0.05 * t + k))
    air = _smooth(_noise(seconds, seed + 1), 40) * grit * (0.6 + 0.4 * np.sin(math.tau * 0.09 * t))
    fade = _envelope(len(t), 2.0, 2.0)
    return _stereo((left + air) * fade * 0.28, (right + air) * fade * 0.28)


def buzz(seconds=9.0):
    """A shortwave buzzer: rough bursts of a low square wave, the same over and over, never explained."""
    np = _np()
    t = _time(seconds)
    square = np.sign(np.sin(math.tau * 118 * t)) * 0.6 + np.sign(np.sin(math.tau * 236.5 * t)) * 0.2
    gate = ((t % 1.25) < 0.95).astype(float)
    gate = _smooth(gate, 200)
    hiss = _smooth(_noise(seconds, 5), 3) * 0.18
    fade = 0.7 + 0.3 * np.sin(math.tau * 0.13 * t) ** 2
    return _stereo((square * gate + hiss) * fade * 0.32)


def bell(seed=0, seconds=6.0, distance=0.0, strike=1.0):
    """A cracked, slightly out-of-tune bell: inharmonic partials, each fading at its own speed."""
    np = _np()
    t = _time(seconds)
    rng = np.random.default_rng(seed)
    base = 196 * rng.uniform(0.97, 1.03)
    out = 0
    for ratio, decay, level in ((0.5, 1.6, 0.6), (1.0, 1.1, 1.0), (1.19, 0.9, 0.7), (1.5, 0.8, 0.5),
                                (2.0, 0.6, 0.45), (2.52, 0.45, 0.35), (3.03, 0.35, 0.25), (4.15, 0.22, 0.2)):
        detune = rng.uniform(0.996, 1.004)
        out = out + level * np.exp(-t / decay) * np.sin(math.tau * base * ratio * detune * t + rng.uniform(0, 6))
    out = out * strike
    if distance:
        out = _lowpass(out, 0.35 + 0.5 * distance) * (1 - 0.5 * distance)
    return _stereo(out * 0.32, np.roll(out, int(0.012 * RATE)) * 0.32)


def sting(seed=0, seconds=1.6):
    """The loud one: a burst of noise and a screech that falls apart. Played rarely, on purpose."""
    np = _np()
    t = _time(seconds)
    noise = _noise(seconds, seed)
    sweep = np.sin(math.tau * np.cumsum(2400 * np.exp(-t * 2.2) + 140) / RATE)
    harsh = np.clip((sweep * 1.6 + noise * 0.9) * 2.2, -1, 1)
    env = np.exp(-t * 1.9) * _envelope(len(t), 0.004, 0.25)
    left = harsh * env
    right = np.roll(harsh, 90) * env
    return _stereo(left * 0.92, right * 0.92)


def voice(seed=0, seconds=4.5, pitch=82.0):
    """The Watcher: a throat-like buzz pushed through shifting vowel shapes, bending out of tune."""
    np = _np()
    t = _time(seconds)
    rng = np.random.default_rng(seed)
    bend = pitch * (1 + 0.35 * np.sin(math.tau * 0.6 * t) + 0.2 * np.sin(math.tau * 3.1 * t + 1))
    phase = np.cumsum(bend) / RATE
    glottal = ((phase % 1.0) * 2 - 1) ** 3
    out = 0
    syllables = rng.uniform(2.4, 4.0)
    for formant, width in ((310, 0.5), (870, 0.7), (2250, 0.9)):
        drift = formant * (1 + 0.45 * np.sin(math.tau * syllables * t + rng.uniform(0, 6)))
        carrier = np.sin(math.tau * np.cumsum(drift) / RATE)
        out = out + glottal * carrier * width
    gate = 0.35 + 0.65 * (np.sin(math.tau * syllables * t) > -0.2)
    out = _smooth(out * gate, 3)
    backwards = out[::-1] * 0.35  # the end of the sentence leaks in before it's said
    mix = out + np.concatenate([backwards[len(out) // 3:], np.zeros(len(out) // 3)])[: len(out)]
    env = _envelope(len(t), 0.05, 0.6)
    return _stereo(mix * env * 0.36, np.roll(mix, 160) * env * 0.36)


def chew(seed=0, seconds=3.0):
    """Wet clicks at uneven gaps over a low groan."""
    np = _np()
    t = _time(seconds)
    rng = np.random.default_rng(seed)
    out = np.zeros(len(t))
    at = 0.05
    while at < seconds - 0.2:
        start, length = int(at * RATE), int(rng.uniform(0.03, 0.09) * RATE)
        burst = _noise(length / RATE, int(at * 1000)) * np.exp(-np.linspace(0, 7, length))
        out[start:start + length] += _smooth(burst, rng.integers(2, 9)) * rng.uniform(0.5, 1.0)
        at += rng.uniform(0.12, 0.42)
    groan = np.sin(math.tau * (55 + 8 * np.sin(math.tau * 0.8 * t)) * t) * 0.25 * _envelope(len(t), 0.3, 0.8)
    return _stereo((out + groan) * 0.5)


def steps(seed=0, count=4, pan=0.0):
    """Footsteps on concrete. pan -1 is fully left, 1 fully right."""
    np = _np()
    rng = np.random.default_rng(seed)
    seconds = count * 0.55 + 0.4
    out = np.zeros(int(seconds * RATE))
    for k in range(count):
        start = int((0.1 + k * rng.uniform(0.48, 0.62)) * RATE)
        length = int(0.12 * RATE)
        thud = _smooth(_noise(0.12, seed * 10 + k), 12) * np.exp(-np.linspace(0, 9, length))
        out[start:start + length] += thud[: len(out) - start]
    left, right = out * (1 - max(0.0, pan)), out * (1 + min(0.0, pan))
    return _stereo(left * 0.7, right * 0.7)


def whisper(seed=0, seconds=2.4, pan=0.0):
    """Breath shaped into syllables, from one side."""
    np = _np()
    t = _time(seconds)
    hiss = _noise(seconds, seed) - _smooth(_noise(seconds, seed), 6)
    shape = np.clip(np.sin(math.tau * 3.3 * t + seed), 0, 1) ** 2 * _envelope(len(t), 0.2, 0.5)
    out = hiss * shape
    return _stereo(out * 0.5 * (1 - max(0.0, pan)), out * 0.5 * (1 + min(0.0, pan)))


def static(seconds=1.2):
    np = _np()
    crackle = _noise(seconds, 9) * (_noise(seconds, 10) > 0.85)
    return _stereo((_smooth(_noise(seconds, 11), 2) * 0.15 + crackle * 0.4) * _envelope(int(seconds * RATE), 0.01, 0.2))


def heartbeat(seconds=6.0, rate=1.25):
    np = _np()
    t = _time(seconds)
    beat = np.zeros(len(t))
    for start in np.arange(0.1, seconds - 0.4, 1 / rate):
        for offset, level in ((0.0, 1.0), (0.22, 0.7)):
            idx = int((start + offset) * RATE)
            length = int(0.15 * RATE)
            pulse = np.sin(math.tau * 48 * np.arange(length) / RATE) * np.exp(-np.linspace(0, 6, length))
            beat[idx:idx + length] += pulse[: len(beat) - idx] * level
    return _stereo(beat * 0.55)


def door(seconds=2.6):
    np = _np()
    t = _time(seconds)
    creak = np.sin(math.tau * np.cumsum(180 + 120 * np.sin(math.tau * 1.7 * t) ** 2) / RATE)
    creak = creak * (0.5 + 0.5 * (np.sin(math.tau * 31 * t) > 0)) * _envelope(len(t), 0.1, 0.6)
    slam = np.zeros(len(t))
    start = int((seconds - 0.5) * RATE)
    length = len(t) - start
    slam[start:] = _smooth(_noise(length / RATE, 3), 20)[:length] * np.exp(-np.linspace(0, 8, length)) * 2
    return _stereo((creak * 0.25 + slam) * 0.5)


SOUNDS = {
    "drone_station": lambda: drone(1, 49.0, grit=0.20),
    "drone_corridor": lambda: drone(2, 41.2, grit=0.45),
    "drone_feed": lambda: drone(3, 36.7, grit=0.35),
    "drone_bells": lambda: drone(4, 55.0, grit=0.10),
    "buzz": buzz,
    "bell": lambda: bell(0),
    "bell_far": lambda: bell(1, distance=0.8),
    "sting": lambda: sting(0),
    "sting2": lambda: sting(1, 1.1),
    "voice": lambda: voice(0),
    "voice_low": lambda: voice(1, 5.5, 61.0),
    "voice_high": lambda: voice(2, 3.0, 131.0),
    "chew": lambda: chew(0),
    "steps": lambda: steps(0),
    "steps_left": lambda: steps(1, 3, -0.9),
    "steps_right": lambda: steps(2, 3, 0.9),
    "steps_behind": lambda: steps(3, 6, 0.0) * 1.4,
    "whisper_left": lambda: whisper(0, pan=-0.95),
    "whisper_right": lambda: whisper(1, pan=0.95),
    "static": static,
    "heartbeat": heartbeat,
    "door": door,
}


def make(name):
    """Write a sound to the cache if it isn't there yet, and return its path."""
    path = CACHE / f"{name}.wav"
    if path.exists():
        return path
    np = _np()
    samples = np.clip(SOUNDS[name](), -1, 1)
    CACHE.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".part")
    with wave.open(str(partial), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes((samples * 32000).astype("<i2").tobytes())
    os.replace(partial, path)
    return path


class Player:
    """Plays and layers sounds. Every failure is swallowed: the game never stops for audio."""

    def __init__(self, muted=False):
        self.muted = muted
        self.loops = {}  # alias -> name, replayed when they end
        self.count = 0
        self.processes = {}
        self.mci = None
        self.tool = None
        if muted:
            return
        if sys.platform == "win32":
            try:
                import ctypes
                self.mci = ctypes.windll.winmm.mciSendStringW
                self.buffer = ctypes.create_unicode_buffer(64)
            except (OSError, AttributeError):
                self.mci = None
        else:
            self.tool = next((tool for tool in ("paplay", "aplay", "afplay") if shutil.which(tool)), None)

    @property
    def available(self):
        return not self.muted and (self.mci is not None or self.tool is not None)

    def _send(self, command):
        try:
            self.mci(command, self.buffer, 64, 0)
            return self.buffer.value
        except Exception:
            return ""

    def play(self, name, alias=None):
        if not self.available:
            return None
        try:
            path = make(name)
        except Exception:
            return None
        self.count += 1
        alias = alias or f"sl{self.count}"
        self.stop(alias)
        if self.mci is not None:
            self._send(f'open "{path}" type waveaudio alias {alias}')
            self._send(f"play {alias}")
        else:
            try:
                self.processes[alias] = subprocess.Popen([self.tool, str(path)], stdout=subprocess.DEVNULL,
                                                         stderr=subprocess.DEVNULL)
            except OSError:
                return None
        return alias

    def playing(self, alias):
        if self.mci is not None:
            return self._send(f"status {alias} mode") == "playing"
        process = self.processes.get(alias)
        return process is not None and process.poll() is None

    def loop(self, name, alias):
        """Keep a sound going under everything else. Call tick() now and then to restart it."""
        if self.loops.get(alias) == name and self.playing(alias):
            return
        self.loops[alias] = name
        self.play(name, alias)

    def tick(self):
        for alias, name in list(self.loops.items()):
            if not self.playing(alias):
                self.play(name, alias)

    def stop(self, alias):
        if self.mci is not None:
            self._send(f"stop {alias}")
            self._send(f"close {alias}")
        process = self.processes.pop(alias, None)
        if process is not None and process.poll() is None:
            process.kill()

    def end_loop(self, alias):
        self.loops.pop(alias, None)
        self.stop(alias)

    def stop_all(self):
        self.loops.clear()
        if self.mci is not None:
            self._send("close all")
        for process in self.processes.values():
            if process.poll() is None:
                process.kill()
        self.processes.clear()

    def prepare(self, names=None):
        """Make every sound up front, so the first scare isn't late."""
        if not self.available:
            return
        for name in names or SOUNDS:
            try:
                make(name)
            except Exception:
                pass
