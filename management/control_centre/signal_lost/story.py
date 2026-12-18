"""Signal Lost's story: rooms, replies and timing as plain data. No terminal, sound or numpy here.

The screen sends each typed line to Game.send and plays back the Beats it gets: lines to type out,
sounds, pauses, scene changes and scares. Game.idle lets the station act while nobody types.
"""
import random
import re
import time
from dataclasses import dataclass

PHRASE = "connect >> $null"
CLICKS_TO_WAKE = 6
CLICK_GAP = 1.6  # seconds allowed between pupil clicks


@dataclass(frozen=True)
class Beat:
    kind: str  # say, sound, loop, hush, wait, scene, scare, end, quit
    text: str = ""
    style: str = "sys"  # sys, ru, loud, faint, voice, you
    seconds: float = 0.0


def say(text, style="ru", seconds=0.0):
    return Beat("say", text, style, seconds)


def sound(name):
    return Beat("sound", name)


def wait(seconds):
    return Beat("wait", seconds=seconds)


def scene(name):
    return Beat("scene", name)


def scare(name="sting"):
    return Beat("scare", name)


class PupilClicks:
    """Counts clicks on the pupil. Six close together wake the signal; a slow or missed click starts over."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.count = 0
        self.last = -99.0

    def click(self, on_pupil):
        now = self.clock()
        if not on_pupil or now - self.last > CLICK_GAP:
            self.count = 0
        self.last = now
        if on_pupil:
            self.count += 1
        if self.count >= CLICKS_TO_WAKE:
            self.count = 0
            return True
        return False


def signal_lines(rng=random):
    """What the Control Centre log shows when something answers."""
    places = ["0.0000°N 0.0000°E", "61.7849°N 98.4312°E", "79.1205°N 51.0332°E", "67.3412°N 63.8817°E"]
    octets = [rng.randint(256, 999), rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255)]
    rng.shuffle(octets)  # one part is always above 255, so it can't be a real address
    where = rng.choice(places) if rng.random() < 0.5 else ".".join(map(str, octets))
    return ["[!] signal detected", "[!] source: null", f"[!!!] unidentified connection at {where}",
            "[?] Establish connection? [Y/N]"]


def is_phrase(line):
    return line.strip() == PHRASE


JOURNALS = {
    "журнал_1.txt": ("03:00. сигнал пришёл снова.\nникто его не отправлял.\nантенна смотрит в землю.", "сигнал"),
    "журнал_2.txt": ("оно повторяет наши голоса.\nсначала позже нас.\nпотом раньше.", "голоса"),
    "журнал_3.txt": ("смотритель голоден.\nмы кормим его тем, что помним.\nя уже не помню своё имя.", "имя"),
    "журнал_4.txt": ("не отвечай колоколам\nне отвечай колоколам\nне отвечай колоко̶л̶а̶м̶\nсчитай их.",
                     "колокола"),
}
MAP = """\
  ┌──────┐    ┌──────┐
  │ ВЫ   │────│ ВЫ   │
  │ ЗДЕСЬ│    │ ЗДЕСЬ│
  └──┬───┘    └──────┘
     │   ┌──────┐
     └───│ ВЫ   │
         │ ЗДЕСЬ│
         └──────┘"""
OPERATOR = "оператор: [имя удалено]\nсмена: бесконечная\nif you can read this, the eye is open."
FEED_REPLIES = {
    "сигнал": "вкусно. он звучит как ты.",
    "голоса": "теперь я говорю твоим голосом.",
    "имя": "ТВОЁ ИМЯ. теперь моё.",
    "колокола": "они звонят внутри.",
}
ROOMS = [
    "бетон. капает вода. где-то гудит.",
    "здесь кто-то был. стул ещё тёплый.",
    "плитка. слишком много плитки.",
    "на стене царапины. они складываются в цифры.",
    "темно. ты слышишь, как кто-то дышит в такт с тобой.",
    "дверь без ручки. за ней смеются.",
    "телевизор показывает этот коридор. в нём ты стоишь не там.",
    "лампа мигает три раза. потом ещё три.",
]
DIRECTIONS = {
    "n": (0, -1), "north": (0, -1), "север": (0, -1), "с": (0, -1),
    "s": (0, 1), "south": (0, 1), "юг": (0, 1), "ю": (0, 1),
    "e": (1, 0), "east": (1, 0), "восток": (1, 0), "в": (1, 0),
    "w": (-1, 0), "west": (-1, 0), "запад": (-1, 0), "з": (-1, 0),
}
NAMES = {(0, -1): "север", (0, 1): "юг", (1, 0): "восток", (-1, 0): "запад"}
UNKNOWN = ["?", "не понимаю.", "...", "повтори.", "мы это уже слышали."]


class Game:
    def __init__(self, seed=None, clock=time.monotonic):
        self.rng = random.Random(seed)
        self.clock = clock
        self.place = "station"
        self.read = []  # journals, in the order they were read
        self.memories = []
        self.door_open = False
        self.help_asked = 0
        self.exit_asked = 0
        self.position = (1, 2)
        self.target = (self.rng.choice((0, 2)), 0)
        self.bumps = 0
        self.moves = 0
        self.followed = False
        self.fed = []
        self.closeness = 0
        self.bells = 0
        self.ringing = False
        self.last_input = clock()
        self.whispered = False
        self.finished = False

    # Start and time -------------------------------------------------------------------------------

    def start(self):
        return [scene("connect"), sound("static"), say("открываю канал", "sys", 0.6), wait(0.6),
                say("> handshake 0x00 0x00 0x00", "faint"), wait(1.2), Beat("loop", "buzz"),
                say("СТАНЦИЯ 7 · РЕТРАНСЛЯТОР", "sys"), say("оператор не отвечает", "faint"), wait(1.5),
                Beat("hush"), scene("station"), Beat("loop", "drone_station"), say(">", "faint")]

    def idle(self):
        """Called every few seconds. Returns beats when the silence has gone on long enough."""
        quiet = self.clock() - self.last_input
        if self.place == "station" and quiet > 40 and not self.whispered:
            self.whispered = True
            return [sound("whisper_left"), say("...кто здесь?", "faint")]
        if self.place == "station" and len(self.read) >= 3 and not self.door_open and quiet > 6:
            self.door_open = True
            return [sound("door"), wait(1.0), say("дверь открыта.", "ru")]
        if self.place == "feeding" and quiet > 28:
            self.last_input = self.clock()
            self.closeness += 1
            if self.closeness >= 3:
                self.closeness = 1
                return [scare("sting"), say("Я ЖДАЛ.", "loud")]
            return [sound("voice_low"), Beat("scene", "feeding"), say("ближе.", "voice")]
        return []

    def beats_done(self):
        """The screen has played everything; the bells have stopped."""
        self.ringing = False

    def echo(self, text):
        """What the screen shows for what you typed. Deeper in, it starts to get it slightly wrong."""
        if self.place in ("station",) or not text or self.rng.random() > 0.18:
            return text
        letters = list(text)
        spot = self.rng.randrange(len(letters))
        letters[spot] = self.rng.choice("аеоуыяю?")
        return "".join(letters)

    # Input ----------------------------------------------------------------------------------------

    def send(self, line):
        self.last_input = self.clock()
        text = line.strip()
        words = text.casefold().split()
        if not words:
            return []
        if is_phrase(text):
            return [say("ты уже здесь.", "voice")]
        if words[0] in ("exit", "quit", "выход", "logout", "disconnect"):
            self.exit_asked += 1
            if self.exit_asked == 1:
                return [say("выхода нет.", "loud")]
            return [Beat("quit")]
        if self.ringing:
            self.ringing = False
            self.bells = 0
            return [Beat("hush"), scare("sting2"), say("НЕ ОТВЕЧАЙ КОЛОКОЛАМ.", "loud"), wait(2.0)] + self.ring()
        handler = getattr(self, f"_{self.place}")
        return handler(words, text)

    def _unknown(self, text):
        if self.rng.random() < 0.25 and len(text) < 40:
            return [say(text[::-1], "faint")]
        return [say(self.rng.choice(UNKNOWN), "faint")]

    def _station(self, words, text):
        word, rest = words[0], " ".join(words[1:])
        if word in ("help", "помощь", "?"):
            self.help_asked += 1
            return [say("помощи нет.", "ru")] if self.help_asked < 3 else [sound("whisper_right"), say("...ls", "faint")]
        if word in ("ls", "dir"):
            files = list(JOURNALS) + ["карта.txt", "колокол.wav", "дверь"]
            if "-a" in words:
                files.insert(0, ".оператор")
            return [say("  ".join(files), "sys")]
        if word in ("cat", "type", "open", "read", "less", "more", "listen", "play"):
            return self._open(rest)
        if word == "cd" or word == "go" or word in ("enter", "войти"):
            if "двер" in rest or rest in ("door", ".."):
                if not self.door_open:
                    return [say("заперто.", "ru")] if len(self.read) < 3 else [say("подожди.", "faint")]
                return self._enter_corridor()
            return [say("нет такого места.", "faint")]
        return self._unknown(text)

    def _open(self, name):
        name = name.strip()
        if name in JOURNALS:
            body, memory = JOURNALS[name]
            if name not in self.read:
                self.read.append(name)
                self.memories.append(memory)
            beats = [say(line, "ru", 0.4) for line in body.splitlines()]
            if name == "журнал_4.txt":
                beats = [sound("bell_far")] + beats
            return beats
        if name.startswith("карта"):
            return [say(MAP, "sys")]
        if name.startswith("колокол"):
            return [sound("bell"), wait(3.5), say("...", "faint")]
        if name == ".оператор":
            return [say(line, "faint", 0.3) for line in OPERATOR.splitlines()]
        if "двер" in name:
            return [say("это дверь.", "faint")]
        return [say("файл пуст. или нет.", "faint")]

    def _enter_corridor(self):
        self.place = "corridor"
        return [Beat("hush"), sound("door"), wait(2.2), scene("corridor"), Beat("loop", "drone_corridor"),
                say("коридор. темно.", "ru"), say("где-то впереди что-то жуёт.", "faint")]

    def _corridor(self, words, text):
        word = words[-1] if words[0] in ("go", "иди", "walk") and len(words) > 1 else words[0]
        if word in ("listen", "слушай", "слушать"):
            return self._listen()
        if word in ("look", "смотри", "l"):
            return [say(self.rng.choice(ROOMS), "ru")]
        if word in DIRECTIONS:
            return self._move(DIRECTIONS[word])
        if word in ("help", "помощь"):
            return [say("слушай.", "faint")]
        return self._unknown(text)

    def _listen(self):
        dx, dy = self.target[0] - self.position[0], self.target[1] - self.position[1]
        step = (1 if dx > 0 else -1, 0) if dx and (abs(dx) >= abs(dy) or self.rng.random() < 0.5) else (0, 1 if dy > 0 else -1)
        word = NAMES[step]
        side = {"восток": "steps_right", "запад": "steps_left"}.get(word, "chew")
        torn = word[: self.rng.randint(2, len(word))] + "..."
        return [sound(side), wait(1.4), say(torn, "faint")]

    def _move(self, step):
        x, y = self.position[0] + step[0], self.position[1] + step[1]
        if not (0 <= x <= 2 and 0 <= y <= 2):
            self.bumps += 1
            if self.bumps == 2:
                return [scare("sting"), say("СТЕНА.", "loud")]
            return [sound("steps"), say("стена.", "faint")]
        self.position = (x, y)
        self.moves += 1
        if self.position == self.target:
            return self._enter_feeding()
        beats = [sound("steps")]
        if self.moves == 3 and not self.followed:
            self.followed = True
            beats += [wait(1.2), sound("steps_behind"), wait(2.5), say("за тобой.", "loud")]
        else:
            beats.append(say(self.rng.choice(ROOMS), "ru"))
        return beats

    def _enter_feeding(self):
        self.place = "feeding"
        self.last_input = self.clock()
        return [Beat("hush"), sound("steps"), wait(1.5), say("здесь пахнет железом.", "ru"), wait(1.5),
                scene("feeding"), Beat("loop", "drone_feed"), sound("voice"), wait(1.2),
                say("Я ГОЛОДЕН.", "voice"), wait(1.0), say("ДАЙ.", "voice")]

    def _feeding(self, words, text):
        word, rest = words[0], " ".join(words[1:])
        if word in ("ls", "inventory", "i", "что", "inv"):
            left = [memory for memory in self.memories if memory not in self.fed]
            return [say("у тебя есть: " + (", ".join(left) if left else "глаз"), "sys")]
        if word in ("feed", "give", "дай", "корми", "кормить", "отдай"):
            return self._feed(rest)
        if word in ("help", "помощь"):
            return [say("ДАЙ.", "voice")]
        return [sound("voice_high"), say(self.rng.choice(["ДАЙ.", "ГОЛОДЕН.", "не то."]), "voice")]

    def _feed(self, thing):
        thing = thing.strip()
        left = [memory for memory in self.memories if memory not in self.fed]
        if thing in ("глаз", "eye", "the eye") and not left:
            self.place = "bells"
            return [Beat("hush"), sound("voice_low"), wait(2.0), say("ДА.", "voice"), sound("heartbeat"),
                    wait(3.0), say("спасибо.", "faint"), wait(2.5), scene("bells"), Beat("loop", "drone_bells"),
                    say("считай.", "ru"), wait(2.5)] + self.ring()
        if thing in left:
            self.fed.append(thing)
            self.closeness = 0
            beats = [sound("chew"), wait(2.4), say(FEED_REPLIES[thing], "voice")]
            if len(left) == 1:
                beats += [wait(1.2), sound("voice"), say("ЕЩЁ.", "voice"), wait(1.0), say("ГЛАЗ. ДАЙ ГЛАЗ.", "voice")]
            elif len(self.fed) >= 2:
                beats += [wait(0.8), say("ЕЩЁ.", "voice")]
            return beats
        if thing in ("глаз", "eye"):
            return [say("НЕ СЕЙЧАС. СНАЧАЛА ПАМЯТЬ.", "voice")]
        return [scare("sting2"), say("ЭТОГО У ТЕБЯ НЕТ.", "loud")]

    def ring(self):
        self.bells = self.rng.randint(3, 7)
        self.ringing = True
        beats = []
        for _ in range(self.bells):
            beats += [sound("bell"), wait(self.rng.uniform(1.6, 2.6))]
        return beats + [wait(1.0), say("сколько?", "ru")]

    def _bells(self, words, text):
        number = re.sub(r"\D", "", words[0])
        if not number:
            return [say("сколько?", "ru")]
        if int(number) == self.bells:
            return self._ending()
        self.bells = 0
        return [scare("sting"), say("НЕТ.", "loud"), wait(2.5)] + self.ring()

    def _ending(self):
        self.place = "end"
        self.finished = True
        return [Beat("hush"), wait(2.0), scene("end"), say("сигнал потерян.", "ru"), wait(2.5),
                say("[!] signal lost", "sys"), wait(0.8), say("[!] source: control centre", "sys"), wait(0.8),
                say("[!!!] connection reversed", "loud"), wait(1.2), say("[?] they can see you now", "faint"),
                wait(3.0), Beat("end")]

    def _end(self, words, text):
        return [say("...", "faint")]
