"""Desktop notifications when a bot needs attention or recovers, so the control centre can sit minimised."""

from __future__ import annotations

import os
import subprocess
import sys
import time

from management.control_centre.status import LABELS, Mood, classify

TROUBLE = frozenset({Mood.ERROR, Mood.LOST})
COOLDOWN = 120  # seconds between alerts of one kind for one bot
QUIET_AFTER_ACTION = 180  # a stop or restart started here isn't news

# Text reaches PowerShell through environment variables, never the command line, so nothing in a
# status message can be run as script. The AppUserModelID is Windows PowerShell's own.
TOAST = r"""
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$text = $xml.GetElementsByTagName('text')
[void]$text.Item(0).AppendChild($xml.CreateTextNode($env:ACTUALIC_ALERT_TITLE))
[void]$text.Item(1).AppendChild($xml.CreateTextNode($env:ACTUALIC_ALERT_BODY))
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe').Show($toast)
"""


def desktop(title, body):
    """Show a notification without waiting for it. False where this system has no way to."""
    env = {**os.environ, "ACTUALIC_ALERT_TITLE": title[:120], "ACTUALIC_ALERT_BODY": body[:240]}
    if sys.platform == "win32":
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", TOAST]
    elif sys.platform == "darwin":
        command = ["osascript", "-e", "display notification (system attribute \"ACTUALIC_ALERT_BODY\") "
                                      "with title (system attribute \"ACTUALIC_ALERT_TITLE\")"]
    else:
        command = ["notify-send", title[:120], body[:240]]
    try:
        subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return True
    except OSError:
        return False


class Alerts:
    def __init__(self, notify=desktop, clock=time.monotonic, enabled=True):
        self.notify = notify
        self.clock = clock
        self.enabled = enabled
        self.moods = {}
        self.sent = {}
        self.quiet_until = {}
        self.told = set()  # bots whose trouble was announced; only those get a recovery alert

    def expect(self, instance):
        """An action started here will change this bot's state; don't alert on that."""
        self.quiet_until[instance] = self.clock() + QUIET_AFTER_ACTION

    def observe(self, snaps):
        """Compare with the previous reading and return the alerts sent, as (title, body)."""
        out = []
        now = self.clock()
        for name, snap in snaps.items():
            mood = classify(snap)
            before, self.moods[name] = self.moods.get(name), mood
            if before is None or before == mood:
                continue
            if mood in TROUBLE and before not in TROUBLE:
                kind, title = "trouble", f"Actualic {name}: {LABELS[mood][0].lower()}"
                body = self.reason(snap, mood)
            elif before in TROUBLE and mood == Mood.ONLINE and name in self.told:
                kind, title, body = "recovered", f"Actualic {name} is healthy again", "Discord is connected."
            elif before == Mood.ONLINE and mood == Mood.OFFLINE:
                kind, title, body = "offline", f"Actualic {name} stopped", "The bot isn't running."
            else:
                continue
            if kind != "recovered" and now < self.quiet_until.get(name, 0):
                continue
            if kind == "recovered":
                self.told.discard(name)
            elif now - self.sent.get((name, kind), -COOLDOWN) < COOLDOWN:
                continue
            self.sent[(name, kind)] = now
            if kind == "trouble" and self.enabled:
                self.told.add(name)
            if self.enabled:
                self.notify(title, body)
                out.append((title, body))
        return out

    @staticmethod
    def reason(snap, mood):
        if mood == Mood.LOST:
            return "No contact with the host." if not snap.reachable else "Running, but not connected to Discord."
        if snap.fatal_event:
            return snap.fatal_event + "."
        if snap.service == "failed":
            return "The service failed."
        if snap.tests == "failed":
            return "Regression tests failed."
        return f"{snap.recent_errors} errors in the last ten minutes."
