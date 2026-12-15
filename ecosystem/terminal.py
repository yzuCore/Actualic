"""Run Actualic's synthetic Laboratory in the animated terminal Control Centre."""

import argparse
from dataclasses import replace
from functools import partial

from ecosystem.simulation import laboratory
from management.control_centre.__main__ import available, reduced_motion_enabled
from management.control_centre.backend import Action
from management.control_centre.demo import DemoBackend
from management.control_centre.status import Snapshot


CASES = {
    "p": ("Member below moderator", "Member with equal role", "Server owner"),
    "j": ("Discord reconnect", "Discord still unavailable", "Host unavailable"),
    "i": ("Interrupted SQLite write",),
    "r": ("Restore a database checkpoint",),
}
LABELS = {"p": "Check permissions", "j": "Simulate an outage",
          "i": "Interrupt a write", "r": "Restore a checkpoint"}


class LaboratoryBackend(DemoBackend):
    title = "Laboratory"
    instances = ("synthetic",)

    def __init__(self):
        super().__init__(tour=False)

    def _reset(self):
        self.jobs.clear()
        self.started = {}
        self.snap = {"synthetic": Snapshot("synthetic", service="active", discord=True)}

    def _run_tour(self, now):
        elapsed = now - self.begun
        state = (True, None)
        for threshold, candidate in ((2, (False, None)), (5, (False, "running")), (8, (True, "passed"))):
            if elapsed >= threshold:
                state = candidate
        snap = self.snap["synthetic"]
        if (snap.discord, snap.tests) != state:
            snap.discord, snap.tests = state
            self._log("INFO", "synthetic", "Synthetic Discord " + ("connected." if snap.discord else "unavailable."), True)

    def snapshots(self):
        with self.lock:
            if self.tour:
                self._run_tour(self.clock())
            return {name: replace(snap) for name, snap in self.snap.items()}

    def actions(self):
        return [Action(key, LABELS[key], partial(self.rehearse, key), instances=self.instances)
                for key in CASES]

    def rehearse(self, key, instance, emit):
        with self.lock:
            self.tour = False
            self._steady(instance)
            self.snap[instance].tests = "running"
        try:
            results = laboratory()
            for name in CASES[key]:
                emit(name)
                for label, value in results[name]:
                    emit(f"  {label} · {value}")
        except Exception:
            with self.lock:
                self.snap[instance].tests = "failed"
            raise
        with self.lock:
            self.snap[instance].tests = "passed"
        return f"{LABELS[key]} complete. See the scenario log."


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reduced-motion", action="store_true")
    args = parser.parse_args(argv)
    if not available():
        parser.exit(1, "Install the console dependencies from config/requirements-console.txt.\n")
    from ecosystem.__main__ import ROOT
    from ecosystem.studio.launch import build

    build("laboratory", root=ROOT, reduced_motion=reduced_motion_enabled(args.reduced_motion)).run()


if __name__ == "__main__":
    main()
