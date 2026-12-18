"""Motion for the eye: gaze, blinking, glances and per-mood effects. Pure Python, no terminal code."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from management.control_centre.eye import Look
from management.control_centre.eye_preferences import BACKGROUNDS, FORMS, THEMES
from management.control_centre.status import Mood

AMBER = (1.0, 0.66, 0.22)
GREY = (0.58, 0.57, 0.64)


@dataclass(frozen=True)
class Style:
    iris: tuple
    openness: float
    pupil: float
    squint: float = 0.0
    veins: float = 0.5


STYLES = {
    Mood.OFFLINE: Style(GREY, 0.10, 1.35, veins=0.25),
    Mood.ONLINE: Style((0.36, 0.88, 0.56), 1.0, 1.0),
    Mood.STARTING: Style((0.68, 0.52, 1.0), 0.92, 1.1),
    Mood.MAINTENANCE: Style(AMBER, 0.85, 1.05, squint=0.15),
    Mood.TESTING: Style((0.30, 0.84, 0.96), 0.80, 0.80, squint=0.55),
    Mood.ERROR: Style((1.0, 0.22, 0.30), 1.0, 0.55, veins=1.25),
    Mood.LOST: Style((0.66, 0.50, 0.56), 0.72, 1.2, veins=0.7),
}


# What the "auto" background shows for each state.
SCENES = {Mood.OFFLINE: "none", Mood.ONLINE: "stars", Mood.STARTING: "warp", Mood.MAINTENANCE: "embers",
          Mood.TESTING: "rain", Mood.ERROR: "storm", Mood.LOST: "ripples"}
FADE_SECONDS = 0.6
PULSE_SECONDS = 1.3


def _lerp(a, b, k):
    return a + (b - a) * k


def _mix(a, b, k):
    return tuple(_lerp(x, y, k) for x, y in zip(a, b))


class Animator:
    """Call update() every frame, then look() for the frame's parameters."""

    def __init__(self, seed=None):
        self.rng = random.Random(seed)
        self.mood = Mood.OFFLINE
        self.style = STYLES[self.mood]
        self.accent = None
        self.reduced_motion = False
        self.detail = 2
        self.t = 0.0
        self.gaze = [0.0, 0.0]
        self.velocity = [0.0, 0.0]
        self.pointer = None
        self.pointer_at = -99.0
        self.idle_target = (0.0, 0.0)
        self.next_saccade = 1.0
        self.next_blink = 2.5
        self.blink_at = -9.0
        self.double_blink = False
        self.glance = None  # (target, until)
        self.glitch_until = -9.0
        self.next_glitch = 1.0
        self.flicker = 1.0
        self.next_flicker = 0.5
        self.surprise = 0.0
        self.squeeze = 0.0  # 0 to 1; a tight pupil that relaxes slowly
        self.changed_at = 0.0
        self.theme = self.theme_from = "original"
        self.theme_started = -1.0
        self.form = self.next_form = "human"
        self.background = "none"  # what was chosen, which may be "auto"
        self.scene = "none"  # what's on screen
        self.backdrop = 1.0
        self.pulsed_at = -9.0

    # Inputs -------------------------------------------------------------------------------------

    def set_mood(self, mood, accent=None):
        if mood != self.mood:
            self.mood = mood
            self.changed_at = self.t
            self.next_glitch = self.t + 0.2
            if not self.reduced_motion:
                self.blink_at = self.t  # a blink hides the change of colour
                self.pulsed_at = self.t
        self.accent = accent

    def point(self, gx, gy):
        if self.t - self.pointer_at > 3.0:
            self.surprise = 1.0  # the pupil widens when someone comes back
        self.pointer = (max(-1.0, min(1.0, gx)), max(-1.0, min(1.0, gy)))
        self.pointer_at = self.t

    def look_at(self, gx, gy, seconds=1.4):
        """Glance somewhere (the live log panel, say) and then return."""
        if not self.reduced_motion:
            self.glance = ((gx, gy), self.t + seconds)

    def constrict(self, amount):
        self.squeeze = max(self.squeeze, min(1.0, amount))

    def startle(self):
        self.surprise = max(self.surprise, 0.6)

    def set_theme(self, name, *, immediately=False):
        if name not in THEMES:
            raise ValueError("Unknown eye theme.")
        if self.reduced_motion or immediately:
            self.theme = self.theme_from = name
            return
        if name == self.theme:
            return
        progress = self.theme_progress()
        if name == self.theme_from:
            self.theme, self.theme_from = name, self.theme
            self.theme_started = self.t - (1 - progress) * 0.72
        else:
            self.theme_from = self.theme if progress >= 0.5 else self.theme_from
            self.theme = name
            self.theme_started = self.t

    def set_form(self, name, *, immediately=False):
        """Change shape. The eye blinks, and opens as something else."""
        if name not in FORMS:
            raise ValueError("Unknown eye form.")
        self.next_form = name
        if self.reduced_motion or immediately or self.mood == Mood.OFFLINE:
            self.form = name
        elif name != self.form:
            self.blink_at, self.double_blink = self.t, False

    def set_background(self, name, *, immediately=False):
        if name not in BACKGROUNDS:
            raise ValueError("Unknown eye background.")
        self.background = name
        if self.reduced_motion or immediately:
            self.scene, self.backdrop = self.wanted_scene(), 1.0

    def wanted_scene(self):
        return SCENES[self.mood] if self.background == "auto" else self.background

    def _change_scene(self, dt):
        wanted = self.wanted_scene()
        if self.reduced_motion:
            self.scene, self.backdrop = wanted, 1.0
        elif self.scene != wanted:
            self.backdrop -= dt / FADE_SECONDS
            if self.backdrop <= 0 or self.scene == "none":
                self.scene, self.backdrop = wanted, 0.0
        else:
            self.backdrop = min(1.0, self.backdrop + dt / FADE_SECONDS)
        if self.form != self.next_form and self._blink(self.t) > 0.9:
            self.form = self.next_form
        elif self.form != self.next_form and self.t - self.blink_at > 0.3:
            self.form = self.next_form  # A slow frame skipped the shut moment.

    def theme_progress(self):
        if self.reduced_motion or self.theme == self.theme_from:
            return 1.0
        return min(1.0, (self.t - self.theme_started) / 0.72)

    # Simulation ---------------------------------------------------------------------------------

    def update(self, dt):
        dt = max(0.0, min(dt, 0.25))
        self.t += dt
        t = self.t
        style = STYLES[self.mood]
        k = 1 - math.exp(-dt * 5)
        self.style = Style(
            _mix(self.style.iris, style.iris, k),
            _lerp(self.style.openness, style.openness, k),
            _lerp(self.style.pupil, style.pupil, k),
            _lerp(self.style.squint, style.squint, k),
            _lerp(self.style.veins, style.veins, k),
        )
        self.surprise = max(0.0, self.surprise - dt * 0.9)
        self.squeeze = max(0.0, self.squeeze - dt * 0.12)
        target = self._target(t)
        # A stiff, slightly underdamped spring gives quick saccades that settle without wobbling.
        stiffness, damping = (60.0, 13.0) if not self.reduced_motion else (14.0, 8.0)
        steps = max(1, math.ceil(dt * 30))
        step = dt / steps
        for _ in range(steps):
            for i in (0, 1):
                force = (target[i] - self.gaze[i]) * stiffness - self.velocity[i] * damping
                self.velocity[i] += force * step
                self.gaze[i] += self.velocity[i] * step
        self._blink_schedule(t)
        self._change_scene(dt)
        self._effects(t)

    def _target(self, t):
        if self.glance and t < self.glance[1]:
            return self.glance[0]
        self.glance = None
        if self.mood == Mood.OFFLINE:
            return (0.0, 0.35)
        if self.pointer and t - self.pointer_at < 3.0:
            return self.pointer
        if self.reduced_motion:
            return (0.0, 0.0)
        if t >= self.next_saccade:
            if self.mood == Mood.TESTING:
                # Reading: short hops left to right, then a sweep back.
                x = self.idle_target[0] + 0.18
                self.idle_target = (-0.5 if x > 0.55 else x, 0.1)
                self.next_saccade = t + self.rng.uniform(0.25, 0.5)
            else:
                spread = 0.25 if self.mood == Mood.MAINTENANCE else 0.5
                home = self.rng.random() < 0.35
                self.idle_target = (0.0, 0.0) if home else (
                    self.rng.uniform(-spread, spread), self.rng.uniform(-spread * 0.6, spread * 0.6))
                self.next_saccade = t + self.rng.uniform(1.0, 3.6)
        jitter = 0.0
        if self.mood == Mood.ERROR:
            jitter = 0.02 * math.sin(t * 37)  # a faint tremor
        return (self.idle_target[0] + jitter, self.idle_target[1])

    def _blink_schedule(self, t):
        if t >= self.next_blink and self.mood != Mood.OFFLINE:
            self.blink_at = t
            self.double_blink = self.rng.random() < 0.18
            self.next_blink = t + self.rng.uniform(3.0, 7.0)

    def _blink(self, t):
        """0 when open, 1 when shut. A fast close and slower open, as real lids move."""
        since = t - self.blink_at
        if self.double_blink and 0.30 <= since < 0.62:
            since -= 0.32
        if since < 0 or since > 0.30:
            return 0.0
        if since < 0.08:
            return since / 0.08
        return max(0.0, 1 - (since - 0.08) / 0.22) ** 1.5

    def _effects(self, t):
        if self.reduced_motion:
            self.flicker = 1.0
            return
        if self.mood == Mood.LOST:
            if t >= self.next_flicker:
                self.flicker = self.rng.choice((0.25, 0.45, 0.7, 1.0, 1.0))
                self.next_flicker = t + self.rng.uniform(0.05, 0.6)
        else:
            self.flicker = 1.0
        if self.mood == Mood.ERROR and t >= self.next_glitch:
            self.glitch_until = t + self.rng.uniform(0.12, 0.35)
            self.next_glitch = t + self.rng.uniform(1.5, 4.5)

    # Output -------------------------------------------------------------------------------------

    def look(self):
        t = self.t
        s = self.style
        mood = self.mood
        openness = s.openness
        glow = 0.0
        scan = None
        if mood == Mood.OFFLINE and not self.reduced_motion:
            openness += 0.05 * math.sin(t * 0.8)  # slow, sleepy breathing
        if mood == Mood.MAINTENANCE and not self.reduced_motion:
            glow = 0.22 * (0.5 + 0.5 * math.sin(t * 1.6))
        if mood == Mood.STARTING and not self.reduced_motion:
            scan = (t * 0.45) % 1.0
        openness *= 1 - self._blink(t) if not self.reduced_motion or mood == Mood.OFFLINE else 1
        glitch = 0.0
        if mood == Mood.ERROR and not self.reduced_motion and t < self.glitch_until:
            glitch = 0.75
        pupil = s.pupil * (1 + 0.35 * self.surprise) * (1 - 0.62 * self.squeeze)
        transition = self.theme_progress()
        return Look(
            gaze_x=self.gaze[0],
            gaze_y=self.gaze[1],
            openness=max(0.0, openness),
            squint=s.squint,
            pupil=pupil,
            iris=s.iris,
            accent=self.accent,
            glow=glow,
            scan=scan,
            glitch=glitch,
            flicker=self.flicker,
            tint=(0.9, 0.2, 0.25) if self.flicker < 1 else None,
            veins=s.veins,
            detail=self.detail,
            seed=int(t * 10) % 997,
            theme=self.theme,
            theme_from=self.theme_from,
            theme_mix=transition ** 2 * (3 - 2 * transition),
            still=self.reduced_motion,
            form=self.form,
            background=self.scene,
            backdrop=round(max(0.0, self.backdrop), 3),
            pulse=self.pulse(),
        )

    def pulse(self):
        """0 to 1 while a ring of light spreads out after something changed, otherwise None."""
        since = (self.t - self.pulsed_at) / PULSE_SECONDS
        return since if 0 <= since < 1 and not self.reduced_motion else None

    def animating(self):
        """True while something on screen moves on its own, so idle frames can be skipped."""
        if self.reduced_motion:
            return False
        if self.backdrop < 1 or self.form != self.next_form or self.pulse() is not None:
            return True
        if self.theme_progress() < 1 or (self.theme != "original" and self.style.openness > 0.02):
            return True
        if self.mood in (Mood.STARTING, Mood.MAINTENANCE, Mood.LOST, Mood.OFFLINE):
            return True
        return self.t < self.glitch_until or self.squeeze > 0

    def drifting(self):
        """True while only the scene, or the form's own slow movement, is on the go. That needs fewer frames."""
        return not self.reduced_motion and (self.scene != "none" or self.form in ("orb", "insect", "planet", "hologram", "classic"))
