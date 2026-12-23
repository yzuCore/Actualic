"""Citrus Executor: write a Lua script, attach it, and execute its commands, with the orange watching.

    py -m citrus                 open the executor
    py -m citrus open a.lua      open it with these scripts in the hub

Needs textual and numpy (py -m pip install textual numpy). Every run goes through the same sandbox the
bot uses, with a pretend server, channel and author. If bot.json links a bot (see citrus/GUIDE.md), a
saved script of yours that runs without a problem is also put on the bot, ready to use on Discord.
"""
from pathlib import Path
import shlex
import time

from rich.style import Style
from rich.text import Text
from textual import on, work
from textual.app import App
from textual.screen import Screen
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Input, Label, ListItem, ListView, RichLog, Select, Static, TextArea
from textual.widgets.text_area import TextAreaTheme

from citrus import engine
from citrus.link import Link, LinkError
from citrus.logo import PIXELS
from citrus.orange import Orange

EXAMPLES = Path(__file__).with_name("examples")
# Amber on dark rind. PITH is for quiet text and still reads clearly on SURFACE; FAINT is only for decoration.
ORANGE, AMBER, CREAM, LEAF, RED = "#ff9a2e", "#ffc46b", "#f7e7cf", "#86d96a", "#ff6b5e"
PITH, FAINT, RIND = "#b09070", "#6e5238", "#3a2717"
DARK, SURFACE, RAISED = "#0d0805", "#150d07", "#211409"
EMBED_COLOURS = {"info": "#5865f2", "success": "#57f287", "warning": "#f0b232", "danger": "#ed4245",
                 "community": "#2bbbad", "music": "#9b59b6", "neutral": "#99aab5"}
NEW_SCRIPT = '''-- {name}: a fresh script. Press F5 to execute it.
command {{
  name = "hello",
  description = "Say hello",
  run = function(ctx)
    ctx:reply_embed {{
      title = "🍊 Hello, " .. ctx.author.display_name,
      description = "Fresh from Citrus.",
      colour = "success",
    }}
  end,
}}
'''
THEME = TextAreaTheme(
    name="citrus",
    base_style=Style(color=CREAM, bgcolor=SURFACE),
    gutter_style=Style(color=FAINT, bgcolor=SURFACE),
    cursor_style=Style(color=DARK, bgcolor=AMBER),
    cursor_line_style=Style(bgcolor=RAISED),
    cursor_line_gutter_style=Style(color=AMBER, bgcolor=RAISED, bold=True),
    bracket_matching_style=Style(bold=True, color=LEAF, underline=True),
    selection_style=Style(bgcolor="#4a2c10"),
)
GREETINGS = ("freshly squeezed and ready.", "zest mode on.", "no pips, no problems.", "peeled and ready to run.")


def shown_path(path):
    """A path as short as it can be told: from the Citrus folder for examples, else from here."""
    for base in (EXAMPLES.parent.parent, Path.cwd()):
        try:
            return str(Path(path).resolve().relative_to(base.resolve()))
        except ValueError:
            continue
    return str(path)


def context(words):
    """What a script sees as ctx when run here: you, in a pretend server."""
    return {"args": words, "text": " ".join(words), "prefix": "?",
            "author": {"id": "1", "name": "you", "display_name": "You", "mention": "@You"},
            "server": {"id": "1", "name": "Citrus test server", "member_count": 1,
                       "owner": {"id": "1", "name": "tester", "display_name": "Tester", "mention": "@Tester"}},
            "channel": {"id": "1", "name": "general"}}


def embed(reply):
    """One reply drawn like a Discord embed: a coloured bar down the side."""
    if reply.get("kind") == "text":
        return Text(reply.get("text", ""), style=CREAM)
    colour = reply.get("colour") or "neutral"
    bar = Text("▌ ", style=EMBED_COLOURS.get(colour, colour if colour.startswith("#") else ORANGE))
    out = Text()

    def line(words, style=""):
        out.append_text(bar)
        out.append(words + "\n", style=style)

    for part, style in ((reply.get("title"), f"bold {CREAM}"), (reply.get("description"), CREAM)):
        for row in (part or "").splitlines():
            line(row, style)
    for field in reply.get("fields") or []:
        line(field.get("name", ""), f"bold {CREAM}")
        for row in str(field.get("value", "")).splitlines():
            line("  " + row, CREAM)
    if reply.get("image"):
        line("🖼  " + reply["image"], PITH)
    if reply.get("footer"):
        line(reply["footer"], PITH)
    out.rstrip()
    return out


class OrangeView(Static):
    """The mascot. Redraws itself a dozen times a second."""

    def __init__(self, orange, **options):
        super().__init__(**options)
        self.orange = orange

    def on_mount(self):
        self.set_interval(1 / 12, self.redraw)

    def redraw(self):
        width, height = self.size.width, self.size.height
        if width and height:
            self.update(Text("\n").join(self.orange.draw(width, height, time.monotonic())))


def logo():
    """The orange logo in half-block characters: each character is two pixels, one above the other."""
    rows = []
    for top, bottom in zip(PIXELS[0::2], PIXELS[1::2]):
        row = Text()
        for i in range(0, len(top), 6):
            upper, lower = top[i:i + 6], bottom[i:i + 6]
            if upper == "......" and lower == "......":
                row.append(" ")
            elif upper == "......":
                row.append("▄", style=f"#{lower}")
            elif lower == "......":
                row.append("▀", style=f"#{upper}")
            else:
                row.append("▀", style=f"#{upper} on #{lower}")
        rows.append(row)
    return Text("\n").join(rows)


class Splash(Screen):
    """The loader: the logo and a bar while the sandbox warms up. Any key or click skips it."""

    SECONDS = 1.6
    DEFAULT_CSS = f"""
    Splash {{ background: {DARK}; align: center middle; }}
    Splash #splash {{ width: 40; height: auto; }}
    Splash Static {{ width: 100%; text-align: center; }}
    Splash #logo {{ margin-bottom: 1; }}
    Splash #bar {{ margin-top: 1; }}
    """

    def __init__(self):
        super().__init__()
        self.started, self.warm = time.monotonic(), False

    def compose(self):
        with Vertical(id="splash"):
            yield Static(logo(), id="logo")
            yield Static(Text.assemble(("citrus", f"bold {ORANGE}"), (" executor", CREAM)), id="word")
            yield Static(Text("Lua scripts for your own Actualic", style=PITH), id="tag")
            yield Static(id="bar")

    def on_mount(self):
        self.set_interval(1 / 30, self.tick)
        self.warm_up()

    @work(thread=True)
    def warm_up(self):
        try:  # loading Lua once now makes the first real run quick
            if engine.available():
                engine.load_script('command { name = "warm", run = function(ctx) end }', "warm.lua")
        finally:
            self.warm = True

    def tick(self):
        done = min(1.0, (time.monotonic() - self.started) / self.SECONDS)
        if not self.warm:
            done = min(done, 0.9)
        filled = round(done * 30)
        words = "ready" if done >= 1 else "squeezing the sandbox..."
        self.query_one("#bar", Static).update(Text.assemble(
            ("━" * filled, ORANGE), ("━" * (30 - filled), RIND), ("\n" + words, PITH)))
        if done >= 1 and time.monotonic() - self.started > self.SECONDS + 0.25:
            self.leave()

    def leave(self):
        if self.is_current:
            self.app.pop_screen()

    def on_key(self, event):
        event.stop()
        self.leave()

    def on_click(self):
        self.leave()


class Script:
    """One script in the hub: where it lives, its text as edited, and the stores its runs have kept."""

    def __init__(self, path, text=None):
        self.path = Path(path)
        self.text = self.path.read_text(encoding="utf-8") if text is None else text
        self.saved_text = self.text
        self.commands, self.attached_text = [], None
        self.store, self.user_store = {}, {}

    @property
    def name(self):
        return self.path.name

    @property
    def changed(self):
        return self.text != self.saved_text


class Executor(App):
    TITLE = "Citrus Executor"
    BINDINGS = [
        Binding("f5", "execute", "Execute", priority=True),
        Binding("f6", "attach", "Attach", priority=True),
        Binding("ctrl+s", "save", "Save", priority=True),
        Binding("ctrl+n", "new", "New script", priority=True),
        Binding("ctrl+o", "open", "Open", priority=True),
        Binding("ctrl+l", "clear", "Clear output", priority=True),
        Binding("ctrl+e", "empty", "Empty stores", priority=True),
        Binding("f8", "take_off", "Take off the bot", priority=True),
        Binding("ctrl+q", "quit", "Quit", priority=True),
    ]
    CSS = f"""
    Screen {{ background: {DARK}; color: {CREAM}; }}
    * {{ scrollbar-background: {SURFACE}; scrollbar-background-hover: {SURFACE}; scrollbar-background-active: {SURFACE};
         scrollbar-color: {RIND}; scrollbar-color-hover: {FAINT}; scrollbar-color-active: {ORANGE};
         scrollbar-corner-color: {SURFACE}; scrollbar-size: 1 1; }}

    /* Header: brand, file actions, status */
    #top {{ height: 1; background: {SURFACE}; padding: 0 1; }}
    #brand {{ width: auto; }}
    #files {{ width: 1fr; height: 1; align-horizontal: center; }}
    #files Button {{ height: 1; min-width: 0; padding: 0 1; margin: 0 1; border: none; background: {SURFACE};
                     color: {PITH}; text-style: none; }}
    #files Button:hover {{ color: {CREAM}; background: {RAISED}; }}
    #status {{ width: auto; padding: 0 1; }}

    #body {{ height: 1fr; padding: 1 1 0 1; }}
    .panel {{ background: {SURFACE}; border: round {RIND}; border-title-color: {PITH}; border-title-style: bold;
              border-subtitle-color: {FAINT}; }}
    .panel:focus-within {{ border: round {ORANGE} 70%; border-title-color: {AMBER}; }}

    /* Editor and its run bar */
    #middle {{ width: 1fr; margin-right: 1; }}
    #editor {{ height: 1fr; padding: 0; }}
    #code {{ height: 1fr; border: none; padding: 0 0 0 1; background: {SURFACE}; }}
    #runbar {{ height: 1; margin-top: 1; }}
    #execute {{ height: 1; min-width: 0; padding: 0 2; margin: 0 1 0 0; border: none; background: {ORANGE};
                color: {DARK}; text-style: bold; }}
    #execute:hover {{ background: {AMBER}; }}
    #execute:focus {{ background: {AMBER}; text-style: bold; }}
    #command {{ width: 22; margin-right: 1; }}
    #command > SelectCurrent {{ background: {RAISED}; color: {CREAM}; border: none; padding: 0 1; }}
    #command > SelectOverlay {{ background: {RAISED}; color: {CREAM}; border: round {RIND}; }}
    #words {{ width: 1fr; background: {RAISED}; color: {CREAM}; border: none; padding: 0 1; }}
    #words:focus {{ background: #2b1a0c; }}
    #words > .input--placeholder {{ color: {FAINT}; }}
    #attach {{ height: 1; min-width: 0; padding: 0 2; margin: 0 0 0 1; border: none; background: {RAISED};
               color: {PITH}; text-style: none; }}
    #attach:hover {{ color: {CREAM}; }}

    /* Sidebar */
    #side {{ width: 34; }}
    #side.narrow {{ width: 28; }}
    #mascot {{ height: 11; }}
    Screen.short #mascot {{ height: 8; }}
    Screen.tiny #mascot {{ height: 6; }}
    Screen.short #mood {{ margin-bottom: 0; }}
    Screen.tall #mascot {{ height: 17; }}
    #mood {{ height: 1; text-align: center; color: {PITH}; text-style: italic; margin-bottom: 1; }}
    #hub {{ height: 1fr; min-height: 4; padding: 0 1; }}
    #scripts {{ height: 1fr; background: {SURFACE}; }}
    #scripts > ListItem {{ background: {SURFACE}; color: {CREAM}; padding: 0 1; }}
    #scripts > ListItem.-highlight {{ background: {RAISED}; }}
    #scripts:focus > ListItem.-highlight {{ background: #3a2210; }}
    #storebox {{ height: auto; min-height: 3; max-height: 8; padding: 0 1; margin-top: 1; }}
    #stores {{ height: auto; }}

    /* Output and keys */
    #console {{ height: 9; margin: 1 1 0 1; padding: 0 1; background: {SURFACE}; }}
    Screen.short #console {{ height: 8; }}
    Screen.tiny #console {{ height: 7; }}
    #keys {{ height: 1; padding: 0 2; margin-top: 1; }}
    Screen.short #keys {{ margin-top: 0; }}
    #ask {{ dock: bottom; display: none; background: {RAISED}; border: none; height: 1; padding: 0 1; }}
    #ask.shown {{ display: block; }}
    """

    def __init__(self, paths=(), reduced_motion=False, splash=False):
        super().__init__()
        self.splash = splash
        self.orange = Orange(reduced_motion)
        self.link, self.link_problem, self.live = None, None, {}  # live: the text of each script on the bot
        try:
            self.link = Link.load()
        except LinkError as error:
            self.link_problem = str(error)
        self.scripts = []
        for path in [*sorted(EXAMPLES.glob("*.lua")), *sorted(Path("scripts").glob("*.lua")), *map(Path, paths)]:
            self._add(path)
        self.current = None
        self.loading = False

    def compose(self):
        with Horizontal(id="top"):
            yield Static(Text.assemble(("🍊 ", ""), ("citrus", f"bold {ORANGE}"), (" executor", PITH)), id="brand")
            with Horizontal(id="files"):
                yield Button("New", id="new", compact=True)
                yield Button("Open", id="open", compact=True)
                yield Button("Save", id="save", compact=True)
            yield Static(id="status")
        with Horizontal(id="body"):
            with Vertical(id="middle"):
                with Vertical(id="editor", classes="panel"):
                    languages = TextArea().available_languages
                    yield TextArea.code_editor("", language="lua" if "lua" in languages else None,
                                               compact=True, id="code")
                with Horizontal(id="runbar"):
                    yield Button("▶ Execute", id="execute", compact=True)
                    yield Select([], prompt="command", id="command", allow_blank=True, compact=True)
                    yield Input(placeholder="arguments", id="words", compact=True)
                    yield Button("Attach", id="attach", compact=True)
            with Vertical(id="side"):
                yield OrangeView(self.orange, id="mascot")
                yield Static(id="mood")
                with Vertical(id="hub", classes="panel"):
                    yield ListView(id="scripts")
                with Vertical(id="storebox", classes="panel"):
                    yield Static(id="stores")
        yield RichLog(id="console", classes="panel", wrap=True, markup=False, max_lines=500, min_width=20)
        yield Static(id="keys")
        yield Input(placeholder="Path to a .lua file, then Enter (Esc cancels)", id="ask", compact=True)

    def _keys(self, wide=True):
        out = Text()
        for key, words, short in (("F5", "execute", "run"), ("F6", "attach", "attach"), ("^S", "save", "save"),
                                  ("^N", "new", "new"), ("^O", "open", "open"), ("^E", "empty stores", "empty"),
                                  ("^L", "clear output", "clear"), *([("F8", "off the bot", "off")] if self.link else []),
                                  ("^Q", "quit", "quit")):
            out.append(f" {key} ", style=f"bold {AMBER} on {RAISED}")
            out.append(f" {words if wide else short}" + ("   " if wide else "  "), style=PITH)
        return out

    def on_mount(self):
        code = self.query_one("#code", TextArea)
        code.register_theme(THEME)
        code.theme = "citrus"
        self.query_one("#hub").border_title = "Scripts"
        self.query_one("#storebox").border_title = "Stores"
        self.query_one("#console").border_title = "Output"
        self._fill_hub()
        if self.scripts:
            self._show(self.scripts[-1] if len(self.scripts) > len(list(EXAMPLES.glob("*.lua"))) else self.scripts[0])
        self.orange.feel("wink", time.monotonic())
        self._mood("hi! pick a script, then F5.")
        self._status()
        self._fit(self.size.width, self.size.height)
        self.call_after_refresh(self._greet)  # once the output knows how wide it is
        if self.splash:
            self.push_screen(Splash())

    def on_resize(self, event):
        self._fit(event.size.width, event.size.height)

    def _fit(self, width, height):
        self.query_one("#side").set_class(width < 100, "narrow")
        self.screen.set_class(height < 36, "short")
        self.screen.set_class(height < 28, "tiny")
        self.screen.set_class(height >= 42, "tall")
        self.query_one("#keys", Static).update(self._keys(wide=width >= 110))

    def _greet(self):
        self.say(Text("🍊 " + GREETINGS[int(time.time()) % len(GREETINGS)], style=f"bold {ORANGE}"))
        self.say(Text("Runs use the bot's own sandbox, in a pretend server. "
                      + (f"Execute a saved script of yours and it goes on {self.link.name} too." if self.link
                         else "Nothing reaches Discord."), style=PITH))
        if self.link_problem:
            self.say(Text.assemble(("✖ ", f"bold {RED}"), (self.link_problem, "#ffb8ad")))

    # The hub ---------------------------------------------------------------------------------------

    def _add(self, path):
        path = Path(path)
        for script in self.scripts:
            if script.path.resolve() == path.resolve():
                return script
        script = Script(path)
        self.scripts.append(script)
        return script

    def _fill_hub(self):
        hub = self.query_one("#scripts", ListView)
        hub.clear()
        for script in self.scripts:
            example = script.path.parent == EXAMPLES
            hub.append(ListItem(Label(Text.assemble(
                ("● " if script.changed else ("◇ " if example else "◆ "), ORANGE if script.changed else FAINT),
                (script.name, CREAM)))))
        self.query_one("#hub").border_subtitle = "◇ example  ◆ yours"
        if self.current in self.scripts:
            hub.index = self.scripts.index(self.current)

    @on(ListView.Selected, "#scripts")
    def pick(self, event):
        index = event.list_view.index
        if index is not None and self.scripts[index] is not self.current:
            self._sync()
            self._show(self.scripts[index])

    def _show(self, script):
        self.current = script
        self.loading = True
        self.query_one("#code", TextArea).text = script.text
        self.loading = False
        self._commands()
        self._tab()
        self._stores()
        self._status()
        if script.attached_text != script.text:
            self._attach(script, then="quiet")  # so its commands are ready to pick straight away

    @on(TextArea.Changed, "#code")
    def edited(self, event):
        if self.loading or self.current is None:
            return
        was = self.current.changed
        self.current.text = event.text_area.text
        if was != self.current.changed:
            self._fill_hub()
        self._tab()
        self._status()

    def _sync(self):
        """Take the editor's text now, rather than waiting for its change event."""
        if self.current is not None:
            self.current.text = self.query_one("#code", TextArea).text

    # Attaching and executing -----------------------------------------------------------------------

    def action_attach(self):
        self._sync()
        if self.current:
            self._attach(self.current, then=None)

    def action_execute(self):
        self._sync()
        script = self.current
        if script is None:
            return
        if script.attached_text != script.text:
            self._attach(script, then="execute")
        else:
            self._execute(script)

    @work(thread=True, exclusive=True, group="sandbox")
    def _attach(self, script, then):
        if not engine.available():
            self.call_from_thread(self._oops, "Citrus needs lupa: py -m pip install -r requirements.txt")
            return
        text = script.text
        try:
            commands = engine.load_script(text, script.name)
        except engine.ScriptError as error:
            self.call_from_thread(self._oops, str(error), script)
            return
        self.call_from_thread(self._attached, script, text, commands, then)

    def _attached(self, script, text, commands, then):
        script.commands, script.attached_text = commands, text
        if script is self.current:
            self._commands()
        self._status()
        if then == "quiet":
            return
        names = ", ".join(command.name for command in commands) or "no commands"
        self.say(Text.assemble(("⚡ attached ", f"bold {LEAF}"), (script.name, CREAM), (f"  ({names})", PITH)))
        if then == "execute":
            self._execute(script)
        else:
            self.orange.feel("wink", time.monotonic())

    def _execute(self, script):
        chosen = self.query_one("#command", Select).value
        names = [command.name for command in script.commands]
        if not names:
            self._oops("This script has no commands to execute. Add one with command { ... }.")
            return
        name = chosen if chosen in names else names[0]
        try:
            words = shlex.split(self.query_one("#words", Input).value)
        except ValueError:
            words = self.query_one("#words", Input).value.split()
        command = script.commands[names.index(name)]
        shown = " ".join(["?citrus", name, *words])
        self.say(Text.assemble(("▶ ", f"bold {ORANGE}"), (shown, f"bold {CREAM}")))
        if command.permission:
            self.say(Text(f"  on Discord, only people with {command.permission} can run this", style=PITH))
        self.orange.feel("busy", time.monotonic())
        self._mood("squeezing...")
        self._run(script, name, words)

    @work(thread=True, exclusive=True, group="sandbox")
    def _run(self, script, name, words):
        started = time.perf_counter()
        try:
            result = engine.run_command(script.attached_text, script.name, name, context(words),
                                        script.store, script.user_store)
        except engine.ScriptError as error:
            self.call_from_thread(self._oops, str(error), script)
            return
        self.call_from_thread(self._ran, script, result, time.perf_counter() - started)

    def _ran(self, script, result, seconds):
        script.store, script.user_store = result.store, result.user_store
        for line in result.logs:
            self.say(Text.assemble(("  print › ", PITH), (str(line), CREAM)))
        for reply in result.replies:
            self.say(embed(reply))
        if not result.replies:
            self.say(Text("  (no reply)", style=PITH))
        self.say(Text(f"  ✓ done in {seconds * 1000:.0f} ms", style=LEAF))
        self.orange.feel("happy", time.monotonic())
        self._mood("juicy!")
        self._stores()
        self._offer(script)

    # The bot -------------------------------------------------------------------------------------

    def _offer(self, script):
        """Put a script that just ran well on the linked bot, once it's saved."""
        if self.link is None or script.path.parent == EXAMPLES or self.live.get(script) == script.attached_text:
            return
        if script.saved_text != script.attached_text:
            self.say(Text(f"  not on {self.link.name} yet: save it (^S), then execute it again", style=AMBER))
            return
        self.say(Text(f"  sending it to {self.link.name}...", style=PITH))
        self._send(script, script.attached_text)

    @work(thread=True, group="bot")
    def _send(self, script, text):
        try:
            commands = self.link.send(script.name, text)
        except LinkError as error:
            self.call_from_thread(self._oops, str(error))
            return
        self.call_from_thread(self._sent, script, text, commands)

    def _sent(self, script, text, commands):
        self.live[script] = text
        names = ", ".join("citrus " + name for name in commands)
        self.say(Text.assemble(("🍊 live on ", f"bold {LEAF}"), (self.link.name, f"bold {CREAM}"),
                               ("  type your server's prefix, then ", PITH), (names, AMBER)))
        self.orange.feel("happy", time.monotonic())
        self._mood("fresh on discord!")

    def action_take_off(self):
        script = self.current
        if self.link is None:
            self._oops("No bot is linked, so there's nothing to take off.")
        elif script is not None and script.path.parent == EXAMPLES:
            self._oops("That's an example. Pick one of your own scripts to take off the bot.")
        elif script is not None:
            self._remove(script)

    @work(thread=True, group="bot")
    def _remove(self, script):
        try:
            self.link.remove(script.name)
        except LinkError as error:
            self.call_from_thread(self._oops, str(error))
            return
        self.live.pop(script, None)
        self.call_from_thread(self.say, Text.assemble(
            ("🍊 off ", f"bold {LEAF}"), (self.link.name, f"bold {CREAM}"),
            (f"  {script.name} is still on this computer", PITH)))

    def _oops(self, words, script=None):
        self.say(Text.assemble(("✖ ", f"bold {RED}"), (words, "#ffb8ad")))
        self.orange.feel("oops", time.monotonic())
        self._mood("ouch. that one stung.")
        if script is not None and script.attached_text != script.text:
            script.attached_text = None
        self._status()

    # Files ---------------------------------------------------------------------------------------

    def action_save(self):
        self._sync()
        script = self.current
        if script is None:
            return
        if script.path.parent == EXAMPLES:  # the examples stay as shipped; a saved copy becomes yours
            target = Path("scripts") / script.name
            target.parent.mkdir(exist_ok=True)
            copy = next((s for s in self.scripts if s.path.resolve() == target.resolve()), None)
            if copy is None:
                copy = Script(target, script.text)
                copy.saved_text = ""
                self.scripts.append(copy)
            copy.text = script.text
            script.text = script.saved_text
            script = copy
            self.current = script
        try:
            script.path.write_text(script.text, encoding="utf-8", newline="\n")
        except OSError as error:
            self._oops(f"Couldn't save {script.path}: {error.strerror or error}")
            return
        script.saved_text = script.text
        self.say(Text.assemble(("💾 saved ", f"bold {LEAF}"), (str(script.path), CREAM)))
        self._fill_hub()
        self._show(script)

    def action_new(self):
        folder = Path("scripts")
        folder.mkdir(exist_ok=True)
        number = 1
        while (folder / f"fresh-{number}.lua").exists() or any(s.name == f"fresh-{number}.lua" for s in self.scripts):
            number += 1
        path = folder / f"fresh-{number}.lua"
        script = Script(path, NEW_SCRIPT.format(name=path.name))
        script.saved_text = ""  # not on disk until saved
        self.scripts.append(script)
        self._fill_hub()
        self._show(script)
        self.query_one("#code", TextArea).focus()

    def action_open(self):
        ask = self.query_one("#ask", Input)
        ask.value = ""
        ask.add_class("shown")
        ask.focus()

    @on(Input.Submitted, "#ask")
    def opened(self, event):
        event.input.remove_class("shown")
        path = Path(event.value.strip().strip('"')).expanduser()
        if not path.is_file() or path.suffix != ".lua":
            self._oops(f"There's no .lua file at {path}.")
            return
        try:
            script = self._add(path)
        except (OSError, UnicodeError) as error:
            self._oops(f"Couldn't open {path}: {error}")
            return
        self._fill_hub()
        self._show(script)

    def on_key(self, event):
        ask = self.query_one("#ask", Input)
        if event.key == "escape" and ask.has_class("shown"):
            ask.remove_class("shown")
            self.query_one("#code", TextArea).focus()
            event.stop()

    @on(Input.Submitted, "#words")
    def words_entered(self):
        self.action_execute()

    def action_clear(self):
        self.query_one("#console", RichLog).clear()

    @on(Button.Pressed)
    def pressed(self, event):
        getattr(self, f"action_{event.button.id}")()

    def action_empty(self):
        if self.current:
            self.current.store, self.current.user_store = {}, {}
            self._stores()
            self.say(Text("  stores emptied", style=PITH))

    # Showing -------------------------------------------------------------------------------------

    def say(self, renderable):
        self.query_one("#console", RichLog).write(renderable)

    def _mood(self, words):
        self.query_one("#mood", Static).update(words)

    def _tab(self):
        script = self.current
        if script:
            editor = self.query_one("#editor")
            editor.border_title = f"{script.name} ●" if script.changed else script.name
            editor.border_subtitle = shown_path(script.path)

    def _commands(self):
        commands = self.current.commands if self.current else []
        select = self.query_one("#command", Select)
        select.set_options([(c.name, c.name) for c in commands])
        if commands:
            select.value = commands[0].name

    def _stores(self):
        script = self.current
        out = Text()
        for who, store in (("server", script.store if script else {}), ("you", script.user_store if script else {})):
            for key, value in sorted(store.items()):
                out.append(f"{who} ", style=PITH)
                out.append(key, style=ORANGE)
                out.append(f" = {value!r}\n", style=CREAM)
        if not out:
            out.append("nothing saved yet", style=FAINT)
        out.rstrip()
        self.query_one("#stores", Static).update(out)
        has = bool(script and (script.store or script.user_store))
        self.query_one("#storebox").border_subtitle = "^E empties" if has else ""

    def _status(self):
        script = self.current
        if script and script.attached_text is not None and script.attached_text == script.text:
            words = Text.assemble(("● ", LEAF), ("attached", f"bold {LEAF}"))
        elif script and script.attached_text is not None:
            words = Text.assemble(("● ", ORANGE), ("edited", f"bold {ORANGE}"), (" · F5 runs the new version", PITH))
        else:
            words = Text.assemble(("○ ", PITH), ("not attached", PITH))
        self.query_one("#status", Static).update(words)


def run(paths=(), reduced_motion=False):
    Executor(paths, reduced_motion, splash=True).run()
