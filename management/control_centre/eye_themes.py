from math import tau

import numpy as np


def ring(value, centre, width):
    return np.exp(-((value - centre) / width) ** 2)


def sentinel(r, angle, x, y, pupil, t, detail):
    width = pupil * (0.35 + 0.04 * np.sin(t * 1.1))
    slit = (x / width) ** 2 + (y / (0.73 + 0.18 * pupil)) ** 4
    fibres = 0.25 + 0.62 * np.sin(44 * angle + 8 * r + 2 * np.sin(11 * angle - 4 * r)) ** 2
    fibres *= 0.56 + 0.44 * np.sin(12 * r + 3 * angle) ** 2
    fissure = 0.26 * ring(slit, 1, 0.24)
    return np.where(slit < 1, 0.013, fibres + fissure)


def eclipse(r, angle, x, y, pupil, t, detail):
    horizon = 0.47 + (pupil - 0.27) * 0.27
    arc = 0.69 + 0.31 * np.sin(7 * angle - 1.3 * t + 2 * np.sin(5 * angle + t))
    flame = ring(r, horizon + 0.11 + 0.045 * np.sin(13 * angle - t), 0.12) * arc
    stream = 0.53 * np.exp(-np.maximum(r - horizon, 0) * 4) * (0.25 + np.sin(23 * angle - 5 * r + t) ** 4)
    return np.where(r < horizon, 0.012, flame + stream + 0.63 * ring(r, horizon + 0.018, 0.023))


def oracle(r, angle, x, y, pupil, t, detail):
    turn = angle - t * 0.46
    outer = ring(r, 0.86, 0.048) * (0.28 + 0.65 * (np.cos(24 * turn) > 0.42))
    spokes = ring(r, 0.64 + 0.11 * np.cos(6 * turn), 0.046)
    counter = ring(r, 0.57 + 0.09 * np.cos(6 * (angle + t * 0.31) + tau / 12), 0.034)
    iris = 0.17 + outer + 0.67 * spokes + 0.52 * counter + 0.57 * ring(r, 0.41, 0.033)
    return np.where(r < pupil * 0.82, 0.018, iris)


def fractured(r, angle, x, y, pupil, t, detail):
    split = (angle / tau * 10 + 0.18 * np.sin(8 * r + angle)) % 1
    shard = np.floor(angle / tau * 10 + 0.5)
    offset = 0.08 * np.sin(shard * 2.4 + t * 1.35)
    local = r - offset
    edge = 0.66 + 0.16 * np.sin(shard * 1.7)
    facet = 0.33 + 0.36 * np.sin(8 * angle + 2 * local) ** 2 + 0.55 * ring(local, edge, 0.05)
    gaps = (split < 0.075) | ((local > edge) & (local < edge + 0.08))
    fragments = (local > edge + 0.10) & (np.abs(split - 0.49) < 0.27)
    visible = (r > pupil) & ~gaps & ((local < edge) | fragments)
    return np.where(visible, facet, 0.022)


def mechanical(r, angle, x, y, pupil, t, detail):
    blades = 7
    turn = angle - 0.25 * np.sin(t * 1.27)
    sector = (turn + 0.52 * r) * blades / tau % 1
    edge = pupil * (0.95 + 0.21 * np.sin(t * 1.27)) / np.cos((turn + tau / (2 * blades)) % (tau / blades) - tau / (2 * blades))
    brushed = (sector * 0.40 + 0.12 * np.sin(r * 98 + 5 * sector) ** 2) * (r < 0.84)
    seam = 0.43 * ring(sector, 0.08, 0.065) * (r < 0.84)
    rim = 0.47 * ring(r, 0.92, 0.035) + 0.24 * ring(r, 0.84, 0.02)
    bolts = 0.45 * ring(r, 0.91, 0.065) * ring((angle * blades / tau) % 1, 0.5, 0.09)
    return np.where(r < edge, 0.015, 0.105 + brushed + seam + rim + bolts)


def void(r, angle, x, y, pupil, t, detail):
    drift = 0.03 * np.sin(5 * angle + t * 0.64)
    contour = 0.22 * ring(r, 0.84 + drift, 0.052) * (0.55 + 0.45 * np.sin(2 * angle - 0.6 * t) ** 2)
    echo = 0.13 * ring(r, 0.57 - drift, 0.046) * np.maximum(0, np.sin(angle + 0.43 * t))
    return 0.012 + contour + echo


def binary(r, angle, x, y, pupil, t, detail):
    left = np.hypot(x + 0.38 + 0.06 * np.sin(t * 1.8), y - 0.18 * np.sin(t * 1.08))
    right = np.hypot(x - 0.38 + 0.07 * np.sin(t * 1.2), y + 0.15 * np.sin(t * 1.63 + 1.2))
    radius = pupil * 0.73
    channels = 0.38 * ring(left, radius + 0.19, 0.065) + 0.38 * ring(right, radius + 0.19, 0.065)
    bridge = 0.36 * ring(y, 0, 0.055) * np.exp(-(x / 0.46) ** 2)
    grid = 0.15 * (np.sin(x * 29 + t) ** 8 + np.sin(y * 26 - t) ** 8)
    return np.where((left < radius) | (right < radius), 0.012, 0.23 + bridge + channels + grid + 0.37 * ring(r, 0.87, 0.03))


def crimson(r, angle, x, y, pupil, t, detail):
    orbit = (angle - t * 0.64 + tau / 6) % (tau / 3) - tau / 6
    head = (orbit / 0.15) ** 2 + ((r - 0.59) / 0.078) ** 2 < 1
    tail = (orbit > 0) & (orbit < 0.45) & (np.abs(r - 0.59 + orbit * 0.28) < 0.065 - 0.11 * orbit)
    red = 0.67 + 0.17 * np.sin(35 * angle + 10 * r) ** 2 - 0.23 * ring(r, 0.62, 0.029)
    return np.where((r < pupil * 0.86) | head | tail, 0.013, red)


SHADERS = {fn.__name__: fn for fn in (sentinel, eclipse, oracle, fractured, mechanical, void, binary, crimson)}
