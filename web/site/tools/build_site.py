"""Build the actualic.net public website into web/site/dist.

The site is plain static HTML, CSS and JavaScript with no third-party
resources, so it loads under a strict Content-Security-Policy. Pages are
assembled from:

- web/site/pages/*.html   hand-written page content
- web/site/data/*.json    the command directory (exported from the bot) and
                          the production changelog
- web/site/site.json      links and contact details
- web/brand/              the shared brand kit

Run from the repository root:

    py -3.14 web/site/tools/build_site.py

Then preview with:

    py -3.14 web/site/tools/serve.py
"""

import html
import json
import re
import shutil
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

SITE = Path(__file__).resolve().parents[1]
ROOT = SITE.parents[1]
BRAND = ROOT / "web" / "brand"
DIST = SITE / "dist"

BRAND_FILES = ("tokens.css", "base.css", "logo.css", "loader.css", "logo.js")
ROOT_ICONS = (
    "favicon.ico",
    "favicon-32.png",
    "apple-touch-icon.png",
    "icon-192.png",
    "icon-512.png",
    "icon-maskable-512.png",
    "og-image.png",
)

# Lucide-style icons drawn for Actualic: 24px grid, 2px round strokes.
ICONS = {
    "activity": '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
    "alert": '<path d="M12 3 2 20h20z"/><path d="M12 10v4M12 17h.01"/>',
    "arrow-right": '<path d="M5 12h14M13 6l6 6-6 6"/>',
    "ban": '<circle cx="12" cy="12" r="9"/><path d="m5.6 5.6 12.8 12.8"/>',
    "chart": '<path d="M4 20h16M7 16v-5M12 16V7M17 16v-8"/>',
    "check": '<path d="m5 12 5 5L20 7"/>',
    "chevron-down": '<path d="m6 9 6 6 6-6"/>',
    "dashboard": '<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/>'
    '<rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/>',
    "disc": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/>',
    "external": '<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
    "flask": '<path d="M9 3h6M10 3v6L4.5 18.5A1.7 1.7 0 0 0 6 21h12a1.7 1.7 0 0 0 1.5-2.5L14 9V3"/><path d="M7 15h10"/>',
    "gamepad": '<rect x="2" y="7" width="20" height="11" rx="4"/><path d="M7 11v3M5.5 12.5h3M15 12h.01M18 11h.01"/>',
    "heart": '<path d="M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10z"/>',
    "history": '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5M12 7v5l3 2"/>',
    "id-card": '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="11" r="2"/>'
    '<path d="M6 16c.6-1.5 1.8-2 3-2s2.4.5 3 2M14 10h4M14 14h3"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>',
    "life-buoy": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4"/>'
    '<path d="m5.6 5.6 3.6 3.6M14.8 14.8l3.6 3.6M18.4 5.6l-3.6 3.6M9.2 14.8l-3.6 3.6"/>',
    "lock": '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
    "mail": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',
    "megaphone": '<path d="M3 11v2a1 1 0 0 0 1 1h3l6 4V6L7 10H4a1 1 0 0 0-1 1z"/><path d="M17 8a5 5 0 0 1 0 8"/>',
    "menu": '<path d="M4 6h16M4 12h16M4 18h16"/>',
    "message": '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/>',
    "moon": '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
    "music": '<path d="M9 18V5l11-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="17" cy="16" r="3"/>',
    "pause": '<path d="M9 5v14M15 5v14"/>',
    "play": '<path d="M7 4.5v15l12-7.5z"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "radio": '<circle cx="12" cy="12" r="2"/><path d="M8.5 8.5a5 5 0 0 0 0 7M15.5 8.5a5 5 0 0 1 0 7'
    'M5.6 5.6a9 9 0 0 0 0 12.8M18.4 5.6a9 9 0 0 1 0 12.8"/>',
    "refresh": '<path d="M20 11a8 8 0 0 0-14.3-4.9L4 8"/><path d="M4 3v5h5"/>'
    '<path d="M4 13a8 8 0 0 0 14.3 4.9L20 16"/><path d="M20 21v-5h-5"/>',
    "restore": '<rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v10a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V9"/>'
    '<path d="M12 18v-6M9.5 14.5 12 12l2.5 2.5"/>',
    "search": '<circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/>',
    "shield": '<path d="M12 3 5 6v5c0 4.5 3 8.2 7 10 4-1.8 7-5.5 7-10V6z"/><path d="m9 12 2 2 4-4"/>',
    "skip": '<path d="M6 5v14l10-7z"/><path d="M18 5v14"/>',
    "sliders": '<path d="M4 7h10M18 7h2M4 17h4M12 17h8"/><circle cx="16" cy="7" r="2"/><circle cx="10" cy="17" r="2"/>',
    "smile": '<circle cx="12" cy="12" r="9"/><path d="M8.5 14.5a4.5 4.5 0 0 0 7 0M9 9.5h.01M15 9.5h.01"/>',
    "sparkles": '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/>'
    '<path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z"/>',
    "star": '<path d="m12 3 2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1-4.4-4.3 6.1-.9z"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4'
    'M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    "terminal": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3M12 15h5"/>',
    "ticket": '<path d="M3 7h18v3a2 2 0 0 0 0 4v3H3v-3a2 2 0 0 0 0-4z"/><path d="M14 7v2M14 11v2M14 15v2"/>',
    "users": '<circle cx="9" cy="8" r="3.5"/><path d="M3 20c.8-3.4 3.2-5 6-5s5.2 1.6 6 5"/>'
    '<path d="M16 4.5a3.5 3.5 0 0 1 0 7M18 15c1.6.6 2.6 2.2 3 5"/>',
    "x": '<path d="M6 6l12 12M18 6 6 18"/>',
    "zap": '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>',
}

CATEGORY_DETAILS = {
    "Music": ("music", "music", "SoundCloud playback, queues and personal libraries in voice channels."),
    "Last.fm": ("last-fm", "radio", "Now-playing cards, charts, collages and opt-in listening leaderboards."),
    "Moderation": ("moderation", "ban", "Bans, timeouts, warnings, cases and the protection tools."),
    "Staff & safety": ("staff-safety", "users", "Staff records, applications, appeals, verification and automation."),
    "Community": ("community", "sparkles", "Levels, greetings, starboards, tickets, role panels and server settings."),
    "Server tools": ("server-tools", "sliders", "Setup checks, message copies, sticky messages and server information."),
    "Fun": ("fun", "smile", "Games, image and text effects, polls and quick lookups."),
    "Utilities": ("utilities", "terminal", "Profiles, help, reminders and everyday tools."),
}

NAV = (
    ("home", "Home", "/"),
    ("features", "Features", "/features"),
    ("commands", "Commands", "/commands"),
    ("apps", "Apps", "/apps"),
    ("faq", "FAQ", "/faq"),
    ("support", "Support", "/support"),
)


@dataclass(frozen=True)
class Page:
    slug: str
    path: str
    title: str
    description: str
    source: str | None = None
    scripts: tuple = ()
    index: bool = True


PAGES = (
    Page(
        "index",
        "/",
        "Actualic · Moderation, protection, music and community for Discord",
        "Actualic is a free Discord bot for moderation, server protection, music, Last.fm and community tools. "
        "Every feature is free.",
        source="home.html",
    ),
    Page(
        "features",
        "/features",
        "Features · Actualic",
        "Everything Actualic does: moderation and case history, anti-nuke protection, music, Last.fm, levels, "
        "tickets, chat backup, games and the dashboard.",
        source="features.html",
    ),
    Page(
        "commands",
        "/commands",
        "Commands · Actualic",
        "Search every Actualic command by name, category or keyword, with usage, examples and required permissions.",
        scripts=("/assets/commands.js",),
    ),
    Page(
        "apps",
        "/apps",
        "Apps · Actualic",
        "Control Centre, Studio, Resilience and the eye: free terminal apps for running your own copy of Actualic.",
        source="apps.html",
    ),
    Page(
        "faq",
        "/faq",
        "FAQ · Actualic",
        "Answers about adding Actualic, permissions, prefixes, slash commands, privacy, music and the dashboard.",
        source="faq.html",
    ),
    Page(
        "support",
        "/support",
        "Support · Actualic",
        "Get help with Actualic in the support server or by email, look up an error reference and request your data.",
        source="support.html",
    ),
    Page(
        "status",
        "/status",
        "Status · Actualic",
        "See whether Actualic is online, how fast it responds and how reliable it has been.",
        scripts=("/assets/status.js",),
    ),
    Page(
        "changelog",
        "/changelog",
        "Changelog · Actualic",
        "Every Actualic production release, newest first.",
    ),
    Page(
        "terms",
        "/terms",
        "Terms of Service · Actualic",
        "The terms for using Actualic.",
        source="terms.html",
    ),
    Page(
        "privacy",
        "/privacy",
        "Privacy Policy · Actualic",
        "How Actualic collects, uses and protects information, and how to exercise your rights.",
        source="privacy.html",
    ),
    Page(
        "404",
        "/404",
        "Page not found · Actualic",
        "This page doesn't exist.",
        source="404.html",
        index=False,
    ),
)


# The looks in management/control_centre/eye_preferences.py, with what each one shows.
EYE_LOOKS = (
    ("actualic", "a green human eye under the stars"),
    ("familiar", "a cat's eye in falling code"),
    ("wyrm", "a red dragon's eye among embers"),
    ("abyss", "a bare eyeball adrift in a nebula"),
    ("reactor", "a camera lens over a neon grid"),
    ("hive", "an insect's compound eye in a tunnel"),
    ("saturn", "a ringed planet with a storm for an iris"),
    ("ghost", "a see-through wire globe sending out rings"),
    ("tempest", "a human eye in a lightning storm"),
    ("voyager", "a ringed planet flying through stars"),
    ("northern", "a dragon's eye under northern lights"),
    ("classic", "the original eye"),
)


class BuildError(Exception):
    pass


def esc(value):
    return html.escape(str(value), quote=True)


def icon(name, extra=""):
    if name not in ICONS:
        raise BuildError(f"Unknown icon: {name}")
    classes = f"ac-icon {extra}".strip()
    return f'<svg class="{classes}" viewBox="0 0 24 24" aria-hidden="true">{ICONS[name]}</svg>'


def logo(classes="", label="Actualic"):
    parts = ['<span class="ac-logo__icon"></span>']
    for index in range(1, 8):
        parts.append(
            f'<span class="ac-logo__clip ac-logo__clip--{index}">'
            f'<span class="ac-logo__glyph ac-logo__glyph--{index}"></span></span>'
        )
    extra = f" {classes}" if classes else ""
    return f'<span class="ac-logo{extra}" role="img" aria-label="{esc(label)}">{"".join(parts)}</span>'


def eye_looks():
    """Tabs that show each look moving, or still for people who ask for less motion."""
    tabs, panels = [], []
    for number, (name, shows) in enumerate(EYE_LOOKS):
        first = number == 0
        tabs.append(
            f'<button class="looks__tab" type="button" role="tab" id="look-{name}-tab" aria-controls="look-{name}" '
            f'aria-selected="{str(first).lower()}"{"" if first else " tabindex=" + chr(34) + "-1" + chr(34)} data-tab>'
            f"{name.capitalize()}</button>"
        )
        panels.append(
            f'<div class="looks__panel" role="tabpanel" id="look-{name}" aria-labelledby="look-{name}-tab"'
            f'{"" if first else " hidden"}><picture><source media="(prefers-reduced-motion: reduce)" '
            f'srcset="/assets/eye-{name}-still.webp"><img src="/assets/eye-{name}.webp" alt="{name.capitalize()}: {esc(shows)}" '
            'width="640" height="445" loading="lazy" decoding="async"></picture></div>'
        )
    return (
        '<div class="looks" data-reveal data-tabs><div class="looks__tabs" role="tablist" aria-label="Looks">'
        f'{"".join(tabs)}</div><div class="looks__stage">{"".join(panels)}</div></div>'
    )


def command_anchor(name):
    return "cmd-" + re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def command_index(commands):
    index = {}

    def walk(entries):
        for entry in entries:
            index[entry["name"]] = entry
            walk(entry.get("subcommands", ()))

    walk(commands["commands"])
    return index


def release_date(version):
    year, month, day = (int(part) for part in version.split(".")[:3])
    return date(year, month, day)


def long_date(value):
    return f"{value.day} {value.strftime('%B %Y')}"


# Templates -------------------------------------------------------------------

TOKEN = re.compile(r"\{\{\s*([a-z_-]+)(?::([^}]*))?\s*\}\}")


def render_tokens(text, context):
    """Expand {{ name }}, {{ icon:x }}, {{ logo:classes }} and {{ cmd:name }} in trusted page content."""

    def replace(match):
        kind, argument = match.group(1), (match.group(2) or "").strip()
        if kind == "icon":
            name, _, extra = argument.partition(" ")
            return icon(name, extra)
        if kind == "logo":
            return logo(argument)
        if kind == "cmd":
            if argument not in context["commands_by_name"]:
                raise BuildError(f"Page links to an unknown command: {argument}")
            return (
                f'<a class="cmd-link" href="/commands#{command_anchor(argument)}">'
                f"<code>?{esc(argument)}</code></a>"
            )
        if argument:
            raise BuildError(f"Unexpected argument for {kind}")
        if kind not in context["values"]:
            raise BuildError(f"Unknown template value: {kind}")
        return context["values"][kind]

    return TOKEN.sub(replace, text)


def head(page, config, origin):
    url = origin + ("/" if page.path == "/" else page.path)
    lines = [
        "<!doctype html>",
        '<html lang="en-GB">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{esc(page.title)}</title>",
        f'<meta name="description" content="{esc(page.description)}">',
    ]
    if page.index:
        lines.append(f'<link rel="canonical" href="{esc(url)}">')
    else:
        lines.append('<meta name="robots" content="noindex">')
    lines += [
        f'<meta name="theme-color" content="{esc(config["theme_colour"])}">',
        '<meta name="color-scheme" content="dark light">',
        '<meta property="og:type" content="website">',
        '<meta property="og:site_name" content="Actualic">',
        f'<meta property="og:title" content="{esc(page.title)}">',
        f'<meta property="og:description" content="{esc(page.description)}">',
    ]
    if page.index:
        lines.append(f'<meta property="og:url" content="{esc(url)}">')
    lines += [
        f'<meta property="og:image" content="{esc(origin)}/og-image.png">',
        '<meta property="og:image:width" content="1200">',
        '<meta property="og:image:height" content="630">',
        '<meta property="og:image:alt" content="The Actualic wordmark on a dark background">',
        '<meta property="og:locale" content="en_GB">',
        '<meta name="twitter:card" content="summary_large_image">',
        '<link rel="icon" href="/favicon.ico" sizes="any">',
        '<link rel="icon" href="/favicon-32.png" type="image/png">',
        '<link rel="apple-touch-icon" href="/apple-touch-icon.png">',
        '<link rel="manifest" href="/site.webmanifest">',
    ]
    for name in ("tokens", "base", "logo", "loader"):
        lines.append(f'<link rel="stylesheet" href="/brand/{name}.css">')
    lines += [
        '<link rel="stylesheet" href="/assets/site.css">',
        '<script src="/assets/theme.js"></script>',
        '<script src="/brand/logo.js" defer></script>',
        '<script src="/assets/site.js" defer></script>',
    ]
    lines += [f'<script src="{esc(src)}" defer></script>' for src in page.scripts]
    lines.append("</head>")
    return "\n".join(lines)


def theme_toggle(extra=""):
    classes = " ".join(filter(None, ("icon-button theme-toggle", extra)))
    return (
        f'<button class="{classes}" type="button" aria-pressed="false" data-theme-toggle>'
        f'{icon("sun", "theme-toggle__sun")}{icon("moon", "theme-toggle__moon")}'
        '<span class="ac-visually-hidden">Light theme</span></button>'
    )


def header(page, config):
    links = []
    for slug, label, href in NAV:
        current = ' aria-current="page"' if page.slug == slug or (slug == "home" and page.slug == "index") else ""
        links.append(f'<li><a class="nav__link" href="{href}"{current}>{label}</a></li>')
    dashboard = config["dashboard"]
    badge = f' <span class="pill">{esc(dashboard["badge"])}</span>' if dashboard.get("badge") else ""
    links.append(f'<li><a class="nav__link" href="{esc(dashboard["url"])}">Dashboard{badge}</a></li>')
    return f"""<a class="skip-link" href="#main">Skip to content</a>
<header class="nav" data-nav>
  <div class="nav__inner container">
    <a class="nav__brand" href="/" aria-label="Actualic home">{logo("nav__logo")}</a>
    <button class="icon-button nav__toggle" type="button" aria-expanded="false" aria-controls="site-menu" data-menu-toggle>
      {icon("menu", "nav__open-icon")}{icon("x", "nav__close-icon")}<span class="ac-visually-hidden">Menu</span>
    </button>
    <nav class="nav__menu" id="site-menu" aria-label="Main" data-menu>
      <ul class="nav__links">
        {"".join(links)}
      </ul>
      <div class="nav__actions">
        {theme_toggle()}
        <a class="button button--primary" href="{esc(config["invite_url"])}">Add to Discord</a>
      </div>
    </nav>
  </div>
</header>"""


def footer(config, legal):
    legal_links = "".join(f'<li><a href="/{slug}">{label}</a></li>' for slug, label in legal)
    legal_column = (
        f'<div class="footer__column"><h2 class="footer__heading">Legal</h2><ul>{legal_links}</ul></div>'
        if legal
        else ""
    )
    return f"""<footer class="footer">
  <div class="footer__inner container">
    <div class="footer__brand">
      <a href="/" aria-label="Actualic home">{logo("footer__logo")}</a>
      <p>Moderation, protection, music and community tools for Discord. Every feature is free.</p>
      <a class="button button--primary" href="{esc(config["invite_url"])}">Add to Discord</a>
    </div>
    <nav class="footer__columns" aria-label="Footer">
      <div class="footer__column">
        <h2 class="footer__heading">Product</h2>
        <ul>
          <li><a href="/features">Features</a></li>
          <li><a href="/commands">Commands</a></li>
          <li><a href="/apps">Apps</a></li>
          <li><a href="/changelog">Changelog</a></li>
          <li><a href="/status">Status</a></li>
          <li><a href="{esc(config["dashboard"]["url"])}">Dashboard</a></li>
        </ul>
      </div>
      <div class="footer__column">
        <h2 class="footer__heading">Help</h2>
        <ul>
          <li><a href="/faq">FAQ</a></li>
          <li><a href="/support">Support</a></li>
          <li><a href="{esc(config["support_server"])}">Support server</a></li>
          <li><a href="{esc(config["source_code"])}">GitHub</a></li>
          <li><a href="mailto:{esc(config["email"])}">{esc(config["email"])}</a></li>
        </ul>
      </div>
      {legal_column}
    </nav>
    <div class="footer__base">
      <div>
        <p>© {config["year"]} Actualic. Not affiliated with or endorsed by Discord Inc.</p>
        <p class="footer__credit">made by jellooo</p>
      </div>
      {theme_toggle("footer__theme")}
    </div>
  </div>
</footer>"""


def page_hero(eyebrow, title, lede, extra=""):
    return f"""<section class="page-hero">
  <div class="page-hero__glow" aria-hidden="true"></div>
  <div class="container page-hero__inner">
    <p class="eyebrow">{eyebrow}</p>
    <h1>{title}</h1>
    <p class="lede">{lede}</p>
    {extra}
  </div>
</section>"""


# Generated pages -------------------------------------------------------------


def command_item(entry, *, sub=False):
    words = [entry["name"], *entry["aliases"], entry["description"]]
    for child in entry.get("subcommands", ()):
        words += [child["name"], *child["aliases"], child["description"]]
    search = " ".join(words).casefold()
    badges = []
    if entry["slash"]:
        badges.append('<span class="badge badge--slash">Slash</span>')
    if entry["owner_only"]:
        badges.append('<span class="badge badge--owner">Server owner</span>')
    if entry["context"] == "dm":
        badges.append('<span class="badge">In DMs</span>')
    meta = []
    if entry.get("usage"):
        meta.append(
            f'<div><dt>Usage</dt><dd><code data-prefix-text>{esc(entry["usage"])}</code></dd></div>'
        )
    if entry.get("example"):
        meta.append(
            f'<div><dt>Example</dt><dd><code data-prefix-text>{esc(entry["example"])}</code></dd></div>'
        )
    if entry["aliases"]:
        aliases = " ".join(f'<code data-prefix-text>?{esc(alias)}</code>' for alias in entry["aliases"])
        meta.append(f"<div><dt>Also works</dt><dd>{aliases}</dd></div>")
    if entry["permissions"]:
        meta.append(f'<div><dt>Requires</dt><dd>{esc(", ".join(entry["permissions"]))}</dd></div>')
    children = entry.get("subcommands", ())
    subs = ""
    if children:
        items = "".join(command_item(child, sub=True) for child in children)
        noun = "subcommand" if len(children) == 1 else "subcommands"
        subs = (
            f'<details class="cmd__subs" data-command-subs><summary>{icon("chevron-down", "cmd__chevron")}'
            f"{len(children)} {noun}</summary><ul class=\"cmd-list cmd-list--sub\">{items}</ul></details>"
        )
    details = f'<dl class="cmd__meta">{"".join(meta)}</dl>' if meta else ""
    tag = "h4" if sub else "h3"
    classes = "cmd cmd--sub" if sub else "cmd"
    data = "" if sub else f' data-command data-search="{esc(search)}"'
    return (
        f'<li class="{classes}" id="{command_anchor(entry["name"])}"{data}>'
        f'<div class="cmd__head"><{tag} class="cmd__name"><code data-prefix-text>?{esc(entry["name"])}</code></{tag}>'
        f'{"".join(badges)}</div>'
        f'<p class="cmd__desc" data-prefix-text>{esc(entry["description"])}</p>'
        f"{details}"
        f"{subs}</li>"
    )


def render_commands(context):
    data = context["commands"]
    groups = []
    chips = [
        f'<button class="chip" type="button" aria-pressed="true" data-category-filter="all">All '
        f'<span class="chip__count">{len(data["commands"])}</span></button>'
    ]
    for category in data["categories"]:
        entries = [entry for entry in data["commands"] if entry["category"] == category]
        if not entries:
            continue
        slug, icon_name, blurb = CATEGORY_DETAILS[category]
        chips.append(
            f'<button class="chip" type="button" aria-pressed="false" data-category-filter="{slug}">'
            f'{esc(category)} <span class="chip__count">{len(entries)}</span></button>'
        )
        items = "".join(command_item(entry) for entry in entries)
        groups.append(
            f'<section class="cmd-group" id="{slug}" data-command-group="{slug}" aria-labelledby="{slug}-title">'
            f'<div class="cmd-group__head">{icon(icon_name, "cmd-group__icon")}<div>'
            f'<h2 id="{slug}-title">{esc(category)} <span class="cmd-group__count">{len(entries)}</span></h2>'
            f"<p>{esc(blurb)}</p></div></div>"
            f'<ul class="cmd-list">{items}</ul></section>'
        )
    apps = []
    for item in data["app_commands"]:
        name = f"/{item['name']}" if item["type"] == "slash" else item["name"]
        where = {"slash": "Slash command", "message": "Message menu · Apps", "user": "User menu · Apps"}[item["type"]]
        description = item["description"] or (
            "Shows a private quote card for the selected message."
            if item["name"] == "Quote message"
            else "Saves the selected message for channel recovery, with the same checks as the reply command."
        )
        apps.append(
            f'<li class="app-cmd"><code>{esc(name)}</code><span class="app-cmd__where">{where}</span>'
            f"<p>{esc(description)}</p></li>"
        )
    lede = (
        f"All {len(data['commands'])} commands and {data['total'] - len(data['commands'])} subcommands, "
        "taken from the bot itself. "
        "Examples use <code>?</code>, the default prefix. Type your server's prefix below to rewrite them."
    )
    tools = f"""<div class="commands__tools" data-command-tools>
  <label class="field field--search">
    <span class="field__label">Search commands</span>
    <span class="field__control">{icon("search")}<input type="search" id="command-search" name="q" placeholder="Try ban, queue or timeout" autocomplete="off" spellcheck="false" data-command-search></span>
  </label>
  <label class="field field--prefix">
    <span class="field__label">Your prefix</span>
    <span class="field__control"><input type="text" id="command-prefix" value="?" maxlength="5" autocomplete="off" spellcheck="false" data-command-prefix></span>
  </label>
</div>
<div class="chips" role="group" aria-label="Filter by category" data-command-filters>{"".join(chips)}</div>
<p class="commands__status" role="status" data-command-status></p>"""
    return (
        page_hero("Command directory", "Commands", lede)
        + f"""
<div class="container commands" data-commands>
  {tools}
  <div class="commands__list">{"".join(groups)}</div>
  <p class="commands__empty" hidden data-command-empty>No commands match. Try a shorter word, or <a href="/support">ask in support</a>.</p>
  <section class="cmd-group cmd-group--apps" id="apps" aria-labelledby="apps-title">
    <div class="cmd-group__head">{icon("zap", "cmd-group__icon")}<div>
      <h2 id="apps-title">Slash commands and apps <span class="cmd-group__count">{len(apps)}</span></h2>
      <p>These also work from Discord's command picker. Message actions are under <strong>Apps</strong> when you open a message's menu.</p>
    </div></div>
    <ul class="app-list">{"".join(apps)}</ul>
  </section>
</div>"""
    )


def render_changelog(context):
    releases = context["changelog"]["releases"]
    items = []
    for index, release in enumerate(releases):
        released = release_date(release["version"])
        latest = '<span class="pill pill--accent">Latest</span>' if index == 0 else ""
        anchor = "v" + release["version"].replace(".", "-")
        items.append(
            f'<li class="release" id="{anchor}" data-reveal>'
            f'<div class="release__meta"><a class="release__version" href="#{anchor}">{esc(release["version"])}</a>'
            f'<time datetime="{released.isoformat()}">{long_date(released)}</time>{latest}</div>'
            f'<div class="release__body"><h2>{esc(release["title"])}</h2><p>{esc(release["description"])}</p></div></li>'
        )
    return page_hero(
        "Changelog",
        "What's new",
        "Every production release of Actualic, newest first. Dates come from each release's version number.",
    ) + f'<div class="container container--prose"><ol class="releases">{"".join(items)}</ol></div>'


def render_status(context):
    config = context["config"]
    feed = config.get("status_feed") or ""
    support = esc(config["support_server"])
    heading = "Checking production status…" if feed else "Live status isn't connected yet"
    detail = ("Recent Discord connectivity and uptime checks." if feed else
              f'This site has no live status feed yet. Check the <a href="{support}">support server</a> for updates.')
    facts = "".join(
        f'<div><dt>{name}</dt><dd data-status-fact="{key}">–</dd></div>' for key, name in STATUS_FACTS
    )
    services = "".join(
        f'<li data-status-service="{key}" data-state="unknown"><div><h3>{esc(name)}</h3><p>{esc(about)}</p></div>'
        '<p class="status-services__state"><strong data-status-service-state>Not checked</strong>'
        "<span data-status-service-uptime></span></p></li>"
        for key, name, about in STATUS_SERVICES
    )
    return page_hero(
        "Status",
        "Service status",
        "How the main Actualic bot and its services are doing, checked every five minutes.",
    ) + f"""<div class="container status" data-status data-feed="{esc(feed)}">
  <div>
    <div class="status-card" data-state="unknown" data-status-card>
      <span class="status-card__dot" aria-hidden="true"></span>
      <div>
        <h2 class="status-card__title" data-status-title>{heading}</h2>
        <p class="status-card__detail" data-status-detail>{detail}</p>
      </div>
    </div>
    <p class="status__updated" data-status-updated hidden></p>
  </div>
  <section class="status__section" data-status-notices-section hidden aria-labelledby="notices-title">
    <h2 id="notices-title">Notices</h2>
    <ul class="status-notices" data-status-notices></ul>
  </section>
  <dl class="status-facts" data-status-facts hidden>{facts}</dl>
  <section class="status__section" data-status-services hidden aria-labelledby="services-title">
    <h2 id="services-title">Services</h2>
    <ul class="status-services">{services}</ul>
  </section>
  <section class="status__section" data-status-days hidden aria-labelledby="days-title">
    <h2 id="days-title">Last 30 days</h2>
    <div class="status-panel">
      <ul class="status-legend">
        <li data-state="up">All checks online</li><li data-state="some">Some checks failed</li>
        <li data-state="down">All checks failed</li><li data-state="unknown">No checks</li>
      </ul>
      <div data-status-days-chart></div>
    </div>
  </section>
  <section class="status__section" data-status-history hidden aria-labelledby="history-title">
    <h2 id="history-title">Recent checks</h2>
    <div class="status-windows" data-status-windows></div>
  </section>
  <section class="status__section" data-status-speed hidden aria-labelledby="speed-title">
    <h2 id="speed-title">Response time, last 24 hours</h2>
    <div class="status-panel" data-status-speed-chart></div>
  </section>
  <section class="status__section" data-status-interruptions hidden aria-labelledby="interruptions-title">
    <h2 id="interruptions-title">Past interruptions</h2>
    <ul class="status-notices status-notices--past" data-status-interruptions-list></ul>
  </section>
  <section class="status__section" aria-labelledby="about-title">
    <h2 id="about-title">About these checks</h2>
    <div class="status__note">
      <p>Actualic is checked every five minutes, so a restart that takes a few seconds may not show. Checks that couldn't be made are left out of the percentages.</p>
      <p>A problem in one server, such as missing permissions, won't show here. Run <code>?doctor</code> in your server for a private check, or <a href="{support}">ask in the support server</a>.</p>
    </div>
  </section>
</div>"""


STATUS_FACTS = (("latency", "Response time"), ("running", "Running for"), ("uptime", "Online, last 30 days"), ("release", "Version"))
STATUS_SERVICES = (
    ("bot", "Discord bot", "Commands, music and moderation"),
    ("dashboard", "Dashboard", "dashboard.actualic.net, in beta"),
    ("verification", "Website verification", "verify.actualic.net"),
    ("discord", "Discord", "From Discord's own status page"),
)


GENERATED = {"commands": render_commands, "changelog": render_changelog, "status": render_status}


def render_page(page, context):
    if page.slug in GENERATED:
        body = GENERATED[page.slug](context)
    else:
        body = render_tokens((SITE / "pages" / page.source).read_text(encoding="utf-8"), context)
    config = context["config"]
    return "\n".join(
        [
            head(page, config, config["origin"]),
            f'<body class="page page--{page.slug}">',
            header(page, config),
            f'<main id="main" tabindex="-1">\n{body}\n</main>',
            footer(config, context["legal"]),
            "</body>",
            "</html>",
            "",
        ]
    )


# Site files ------------------------------------------------------------------


def headers_file(config):
    connect = "'self'"
    feed = config.get("status_feed")
    if feed and feed.startswith("https://"):
        origin = "/".join(feed.split("/")[:3])
        connect += f" {origin}"
    policy = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
        f"connect-src {connect}; manifest-src 'self'; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'"
    )
    return (
        "/*\n"
        f"  Content-Security-Policy: {policy}\n"
        "  X-Content-Type-Options: nosniff\n"
        "  Referrer-Policy: strict-origin-when-cross-origin\n"
        "  Permissions-Policy: camera=(), microphone=(), geolocation=(), payment=(), usb=()\n"
        "  Cross-Origin-Opener-Policy: same-origin\n"
        "  X-Frame-Options: DENY\n"
    )


def sitemap(pages, origin):
    urls = "".join(
        f"  <url><loc>{esc(origin + ('/' if page.path == '/' else page.path))}</loc></url>\n"
        for page in pages
        if page.index
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{urls}</urlset>\n"
    )


def manifest(config):
    data = {
        "name": "Actualic",
        "short_name": "Actualic",
        "description": "Moderation, protection, music and community tools for Discord.",
        "start_url": "/",
        "display": "browser",
        "background_color": "#0e0d13",
        "theme_color": config["theme_colour"],
        "icons": [
            {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"},
            {"src": "/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    return json.dumps(data, indent=2) + "\n"


def values(config, commands):
    dashboard = config["dashboard"]
    badge = f' <span class="pill">{esc(dashboard["badge"])}</span>' if dashboard.get("badge") else ""
    slash = [item for item in commands["app_commands"] if item["type"] == "slash"]
    return {
        "invite_url": esc(config["invite_url"]),
        "dashboard_url": esc(dashboard["url"]),
        "dashboard_badge": badge,
        "dashboard_note": esc(dashboard.get("note", "")),
        "support_url": esc(config["support_server"]),
        "email": esc(config["email"]),
        "legal_updated": long_date(date.fromisoformat(config["legal_updated"])),
        "command_count": str(commands["total"]),
        "slash_count": str(len(slash)),
        "slash_list": ", ".join(f"<code>/{esc(item['name'])}</code>" for item in slash),
        "theme_toggle": theme_toggle(),
        "eye_looks": eye_looks(),
    }


# Checks ----------------------------------------------------------------------

ATTRIBUTE = re.compile(r'\s(href|src)="([^"]*)"')


def check_output(dist):
    """Fail the build on broken internal links, inline code or third-party resources."""
    problems = []
    pages = {path.name: path.read_text(encoding="utf-8") for path in dist.glob("*.html")}
    ids = {name: set(re.findall(r'\sid="([^"]+)"', text)) for name, text in pages.items()}
    for name, text in pages.items():
        if re.search(r"<style\b|\sstyle=|\son[a-z]+=|javascript:", text, re.I):
            problems.append(f"{name}: inline style, handler or javascript: URL")
        for match in re.finditer(r"(?is)<script\b([^>]*)>(.*?)</script>", text):
            if "src=" not in match.group(1) or match.group(2).strip():
                problems.append(f"{name}: inline script")
        for match in re.finditer(r'<link\b(?![^>]*rel="canonical")[^>]*href="(https?:)?//', text):
            problems.append(f"{name}: external stylesheet or icon {match.group(0)}")
        for match in re.finditer(r'<(?:script|img|source|iframe)\b[^>]*src="(https?:)?//', text):
            problems.append(f"{name}: external resource {match.group(0)}")
        for attribute, value in ATTRIBUTE.findall(text):
            if not value.startswith("/") or value.startswith("//"):
                continue
            path, _, fragment = value.partition("#")
            path = path.split("?")[0]
            target = "index.html" if path == "/" else path.lstrip("/")
            if not (dist / target).is_file():
                target += ".html"
                if not (dist / target).is_file():
                    problems.append(f"{name}: broken link {value}")
                    continue
            if fragment and target.endswith(".html") and fragment not in ids.get(target, set()):
                problems.append(f"{name}: missing anchor {value}")
        for match in re.finditer(r'href="#([^"]+)"', text):
            if match.group(1) not in ids[name]:
                problems.append(f"{name}: missing anchor #{match.group(1)}")
    if problems:
        raise BuildError("\n".join(problems))
    return sorted(pages)


def build(dist=DIST, *, config=None):
    config = config or load_json(SITE / "site.json")
    commands = load_json(SITE / "data" / "commands.json")
    changelog = load_json(SITE / "data" / "changelog.json")
    pages = [page for page in PAGES if page.source is None or (SITE / "pages" / page.source).is_file()]
    legal = [(page.slug, page.title.split(" · ")[0]) for page in pages if page.slug in {"terms", "privacy"}]
    context = {
        "config": config,
        "commands": commands,
        "commands_by_name": command_index(commands),
        "changelog": changelog,
        "legal": legal,
        "values": values(config, commands),
    }

    dist = Path(dist).resolve()
    if dist.exists():
        if dist.name != "dist" and not (dist / ".actualic-site").is_file():
            raise BuildError(f"Refusing to clear {dist}: not a site build folder.")
        shutil.rmtree(dist)
    (dist / "brand" / "assets").mkdir(parents=True)
    (dist / "assets").mkdir()
    (dist / ".actualic-site").write_text("Built by web/site/tools/build_site.py\n", encoding="utf-8")

    for name in BRAND_FILES:
        shutil.copyfile(BRAND / name, dist / "brand" / name)
    for path in sorted((BRAND / "assets").iterdir()):
        if path.suffix in {".png", ".ico"}:
            shutil.copyfile(path, dist / "brand" / "assets" / path.name)
    for name in ROOT_ICONS:
        shutil.copyfile(BRAND / "assets" / name, dist / name)
    for path in sorted((SITE / "static").iterdir()):
        shutil.copyfile(path, dist / "assets" / path.name)

    rendered = []
    for page in pages:
        name = "index.html" if page.slug == "index" else f"{page.slug}.html"
        (dist / name).write_text(render_page(page, context), encoding="utf-8", newline="\n")
        rendered.append(name)

    for page in sorted((SITE / "unlisted").glob("*.html")):
        if page.name in rendered:
            raise BuildError(f"Unlisted page conflicts with a public page: {page.name}")
        shutil.copyfile(page, dist / page.name)

    (dist / "_headers").write_text(headers_file(config), encoding="utf-8", newline="\n")
    (dist / "sitemap.xml").write_text(sitemap(pages, config["origin"]), encoding="utf-8", newline="\n")
    (dist / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\n\nSitemap: {config['origin']}/sitemap.xml\n", encoding="utf-8", newline="\n"
    )
    (dist / "site.webmanifest").write_text(manifest(config), encoding="utf-8", newline="\n")
    check_output(dist)
    return sorted(rendered)


def main():
    try:
        pages = build()
    except BuildError as error:
        print(f"Build failed:\n{error}", file=sys.stderr)
        raise SystemExit(1) from None
    print(f"Built {len(pages)} pages into {DIST.relative_to(ROOT)}: {', '.join(pages)}")


if __name__ == "__main__":
    main()
