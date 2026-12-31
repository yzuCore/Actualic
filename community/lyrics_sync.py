import asyncio
from collections import deque
from statistics import median
import time

import discord

from community import lyrics as timing
from community.lyrics import LEAD
from community.music_ui import song_bar
from community.song_clock import FAILED, carried_on, moved, place, same_song
from core.application_emojis import icon

STEP = 3
AFTER = 8
CHECK = 1
MOVE = 8
PAUSED = 300
WATCH = 3
CROWD = 6
SOON = 1.5
LATE = 9
AGAIN = 5
OFF = 0.4
JUMP = 1.5
SLOWEST = 1500
FINDING = 45


class Step(discord.ui.Button):
    def __init__(self, label, pressed, *, style=discord.ButtonStyle.secondary):
        super().__init__(label=label, style=style)
        self.pressed = pressed

    async def callback(self, interaction):
        await self.pressed(interaction)


class SyncButton(discord.ui.Button):
    def __init__(self, pressed):
        emoji = icon("music_sync")
        super().__init__(emoji=emoji, label=None if emoji else "Sync", style=discord.ButtonStyle.secondary)
        self.pressed = pressed

    async def callback(self, interaction):
        await self.pressed(interaction)


async def sync_again(card, bot, user_id, interaction):
    words = card.words
    if words is None or time.monotonic() - words.synced < AGAIN:
        await interaction.response.defer()
        return
    words.synced = time.monotonic()
    if words.watch and getattr(bot, "stats_fm", None) is not None:
        await bot.stats_fm.start_over(user_id)
    if card.words is not words:
        await interaction.response.defer()
        return
    words.resync()
    await card.draw(interaction)


watching = set()
delays = deque(maxlen=15)


def lead():
    return max(LEAD, min(SLOWEST, median(delays))) if delays else LEAD


def busy(text):
    return f"-# {icon('shazam_loading') or icon('reply_loading') or ''} {text}".replace("#  ", "# ")


class Follower:
    def __init__(self, card, lyrics, *, profile=None, watch=None, spotted=None, song=None, seconds=None, line=None,
                 controls=True, linked=False):
        self.card, self.lyrics, self.profile, self.song = card, lyrics, profile, song
        self.controls, self.linked = controls, linked
        self.exact = profile is not None
        self.seconds, self.watch, self.spotted = seconds, None if profile else watch, spotted
        self.placed = time.time() if line is not None else 0
        self.hurry, self.synced, self.watching = False, -AGAIN, None
        self.start_watching()
        self.line = line if line is not None else next((n for n, text in enumerate(lyrics.lines) if text), 0)
        self.started = None
        self.since = time.time()
        self.skipped = None
        self.held = None
        self.estimated = self.paused = False
        self.task = None
        self.back = Step("Back", lambda press: self.move(press, -1))
        self.now = Step("Now", self.toggle, style=discord.ButtonStyle.primary)
        self.forward = Step("Forward", lambda press: self.move(press, 1))

    def start_watching(self):
        if self.watch is None:
            return
        self.watching = asyncio.create_task(self.keep_watching())
        watching.add(self.watching)
        self.watching.add_done_callback(watching.discard)

    def resync(self):
        self.placed = 0
        if self.profile is not None:
            playing = self.profile()
            if playing is not None and same_song(playing, *self.song):
                self.begin(playing.began)
            return
        self.lose_place()
        self.paused, self.held = False, None
        if self.watching is not None:
            self.watching.cancel()
        self.hurry = True
        self.start_watching()

    def buttons(self):
        if self.exact or not self.controls or self.settling or (self.paused and self.linked and not self.placed):
            return []
        return [self.back, self.now, self.forward] if self.lyrics.timed else [self.back, self.forward]

    @property
    def settling(self):
        return (self.linked and self.lyrics.timed and not self.exact and not self.placed
                and time.time() - self.since < FINDING)

    def bar(self):
        position = self.held if self.paused else self.position() + lead() if self.started is not None else None
        return "\n\n" + song_bar(position, self.seconds * 1000) if self.seconds and position is not None else ""

    def text(self, ended=False):
        if self.started is None and not self.controls:
            return self.bar().lstrip() + "\n-# Paused" if self.paused else busy("Finding your place. This can take up to half a minute.")
        text = self.lyrics.excerpt(self.line)
        if ended:
            return text
        if not self.lyrics.timed:
            return text + "\n\n-# Nobody has timed this song yet, so it can't follow along."
        if bar := self.bar():
            text += bar
        gap = "\n" if bar else "\n\n"
        if self.paused:
            return text + gap + "-# Paused"
        if self.skipped:
            return text + gap + busy("Syncing lyrics...")
        if self.started is None:
            if self.settling:
                return text + "\n\n" + busy("Finding your place. This can take up to half a minute.")
            text += "\n\n-# Press **Now** when you hear the big line."
            if self.linked:
                return text + " Or wait a moment, and stats.fm will find your place."
            return text + (" Your next song will follow by itself.\n-# To sync every song by itself, connect `statsfm`."
                           if self.watch else "")
        return text + (gap + "-# Timed from Last.fm. Use Back or Forward if it's off."
                       if self.estimated and self.controls and not self.settling else "")

    def position(self):
        return (time.time() - self.started) * 1000

    def follow_from(self, line):
        self.line = max(0, min(line, len(self.lyrics.lines) - 1))
        self.begin(time.time() - self.lyrics.times[self.line] / 1000, by_ear=True)

    def begin(self, started, *, estimated=False, by_ear=False):
        self.halt()
        self.started, self.estimated, self.paused, self.skipped, self.held = started, estimated, False, None, None
        self.exact = not (estimated or by_ear)
        if not by_ear:
            self.line = self.lyrics.at(self.position() + lead())
        self.now.label, self.now.style = "Pause", discord.ButtonStyle.secondary
        self.task = asyncio.create_task(self.run())

    def lose_place(self):
        self.halt()
        self.skipped = None
        self.held = self.position() if self.started is not None else self.held
        self.started, self.estimated, self.exact, self.since = None, False, False, time.time()
        self.now.label, self.now.style = "Now", discord.ButtonStyle.primary

    def halt(self):
        if self.task is not None and self.task is not asyncio.current_task():
            self.task.cancel()
        self.task = None

    def finish(self):
        self.halt()
        if self.watching is not None and self.watching is not asyncio.current_task():
            self.watching.cancel()
        self.watching = None

    async def next_look(self):
        if self.hurry:
            self.hurry = False
            return
        wait = WATCH
        if self.started is None and not self.paused:
            wait = min(wait, SOON)
        elif self.started is not None and self.seconds:
            left = self.started + self.seconds - time.time()
            wait = min(wait, left + 0.7) if left > 0 else min(wait, SOON) if left > -LATE else wait
        await asyncio.sleep(wait * max(1, len(watching) / CROWD))

    async def keep_watching(self):
        quiet, finding, looked, heard, blank = 0, 0, time.time(), self.exact, 0
        while quiet < PAUSED and (self.controls or finding < FINDING):
            settling = self.settling
            await self.next_look()
            if settling and not (self.settling or self.exact or self.paused) and not await self.redraw():
                break
            if self.use_profile():
                if not await self.redraw():
                    break
                return
            finding = 0 if self.started is not None or self.paused else finding + WATCH
            try:
                sight = await self.watch()
            except FAILED:
                quiet += WATCH
                continue
            before_that, looked = looked, time.time()
            heard = heard or bool(sight and sight.reading)
            blank = blank + 1 if heard and sight is not None and sight.silent else 0
            stopped = sight is None or (sight.reading is not None and not sight.reading.playing) or blank >= 2
            if stopped and (sight is None or same_song(sight.current, *self.song)):
                quiet += WATCH
                if not await self.pause(sight, quiet):
                    break
                continue
            quiet = 0
            if not same_song(sight.current, *self.song):
                began, exact = place(sight, None)
                if began is None and sight.before is not None:
                    known = self.started if self.exact else None
                    began = carried_on(self.song, sight.before, self.seconds, before_that, known)
                cover = sight.current.cover or (sight.reading.cover if sight.reading else None)
                await self.card.changed(sight.current._replace(began=began, cover=cover), exact)
                return
            began, exact = place(sight, self.seconds)
            if not await self.notice_skip(sight.reading, exact):
                break
            if self.paused and began is None:
                self.paused, self.since = False, time.time()
                if not await self.redraw():
                    break
            if self.exact and not exact and self.started is not None and self.position() < (self.seconds or 0) * 1000:
                continue
            newer = sight.reading.taken > self.placed if exact else not self.placed
            if (began is None or not newer or not self.lyrics.timed
                    or (self.started is not None and abs(self.started - began) < OFF and (self.exact or not exact))):
                continue
            if self.started is not None and self.exact and exact and abs(self.started - began) < JUMP:
                self.started = began
                if self.lyrics.at(self.position() + lead()) == self.line:
                    continue
            self.begin(began, estimated=not exact)
            if not await self.redraw():
                break
        await self.card.closed()

    def use_profile(self):
        playing = self.spotted() if self.spotted is not None and self.lyrics.timed else None
        if playing is None or not same_song(playing, *self.song):
            return False
        self.profile, self.watch, self.watching, self.placed = self.spotted, None, None, 0
        self.seconds = playing.seconds or self.seconds
        self.begin(playing.began)
        return True

    async def notice_skip(self, reading, exact):
        if self.started is None or self.placed or not self.lyrics.timed:
            return True
        if self.skipped is None:
            if not moved(reading, self.started):
                return True
            self.skipped = time.time()
        elif exact and abs(self.started - reading.began) >= OFF:
            return True
        elif exact or time.time() - self.skipped > FINDING or (reading and not moved(reading, self.started)):
            self.skipped = None
        else:
            return True
        return await self.redraw()

    async def pause(self, sight, quiet):
        if sight is not None:
            if self.paused or (sight.reading.taken if sight.reading else time.time()) <= self.placed:
                return True
            self.lose_place()
            self.paused = True
            if sight.reading and sight.reading.between:
                self.held = (sight.reading.taken - sight.reading.between[1]) * 1000
                if self.lyrics.timed:
                    self.line = self.lyrics.at(self.held)
            return await self.redraw()
        if self.started is None:
            return True
        if quiet >= 3 * WATCH and not self.placed and self.position() < (self.seconds or 0) * 1000:
            self.lose_place()
            self.paused = self.linked
            return await self.redraw()
        return True

    async def redraw(self):
        try:
            await self.draw()
        except discord.HTTPException:
            return False
        return True

    @property
    def channel(self):
        channel = getattr(getattr(self.card, "message", None), "channel", None)
        return getattr(channel, "id", None) or id(self.card)

    async def draw(self):
        sent = time.monotonic()
        timing.edited(self.channel)
        await self.card.draw()
        delays.append((time.monotonic() - sent) * 1000)

    async def run(self):
        try:
            following = await self.follow()
        except discord.HTTPException:
            following = None
        else:
            if following is None and self.watch:
                return
        if following is None:
            await self.card.closed()
        else:
            await self.card.changed(following)

    async def follow(self):
        waited, drawn, jumped = 0, time.monotonic(), False
        while True:
            if self.profile is not None:
                playing = self.profile()
                if playing is not None and not same_song(playing, *self.song):
                    return playing
                if (playing is None) != self.paused:
                    self.held = self.position() if playing is None else None
                    self.paused, waited = playing is None, 0
                    await self.draw()
                if playing is None:
                    if waited >= PAUSED:
                        return None
                    waited += CHECK
                    await asyncio.sleep(CHECK)
                    continue
                jumped = abs(self.started - playing.began) >= OFF
                self.started = playing.began
            line, since = self.lyrics.at(self.position() + lead()), time.monotonic() - drawn
            moving = self.seconds and self.position() < self.seconds * 1000
            due = (line != self.line and since >= timing.PACE) or (moving and since >= MOVE)
            if jumped or (due and not timing.room(self.channel)):
                self.line, drawn, jumped = line, time.monotonic(), False
                await self.draw()
            over = line >= len(self.lyrics.lines) - 1
            if self.profile is None and over and not (moving and self.watch):
                await asyncio.sleep(AFTER)
                return None
            soonest = max(0.05, timing.PACE - (time.monotonic() - drawn), timing.room(self.channel))
            ahead = self.position() + lead()
            late = self.lyrics.at(ahead) != self.line
            wait = soonest if late else MOVE if over else self.lyrics.wait(ahead, soonest)
            if moving:
                wait = min(wait, MOVE)
            await asyncio.sleep(wait if self.profile is None else min(wait, CHECK))

    async def move(self, interaction, direction):
        self.placed = time.time()
        if self.started is None:
            self.line = max(0, min(self.line + direction * STEP, len(self.lyrics.lines) - 1))
        else:
            self.follow_from(self.line + direction)
        await self.card.draw(interaction)

    async def toggle(self, interaction):
        self.placed = time.time()
        if self.started is None:
            self.follow_from(self.line)
        else:
            self.lose_place()
        await self.card.draw(interaction)
