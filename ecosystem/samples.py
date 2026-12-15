"""Built-in example data for Studio, generated the same way every time and entirely made up."""

from datetime import date, datetime, timedelta, timezone
from random import Random

CATALOGUE = {
    "Arc Station": {"Northbound": ["Night Signal", "Relay", "Static Bloom", "Long Wave"],
                    "Carrier": ["Carrier", "Low Orbit", "Handshake"]},
    "Glass Harbour": {"Breakwater": ["Cold Tide", "Lantern Row", "Salt Lines", "Undertow"]},
    "Juniper Vale": {"Fieldnotes": ["Paper Moths", "Hollow Oak", "First Frost"],
                     "Kindling": ["Kindling", "Ember Year"]},
    "Moth Parade": {"Porchlight": ["Porchlight", "Sundown Club", "Wax Wings"]},
    "Neon Fathom": {"Pressure": ["Pressure", "Bathysphere", "Lumen", "Deep Call"]},
    "Orchid Static": {"Soft Machines": ["Soft Machines", "Polaroid Heart", "Tape Hiss"]},
    "Paper Satellites": {"Low Earth": ["Low Earth", "Tin Can Telephone", "Apogee"]},
    "Quiet Cartel": {"Velvet Hours": ["Velvet Hours", "After Midnight", "Slow Burn"]},
    "Rivermouth": {"Delta": ["Delta", "Silt", "Estuary Song"]},
    "Saffron Kites": {"Updraft": ["Updraft", "String Theory", "Monsoon"]},
    "Tidewell": {"Shoreline": ["Shoreline", "Driftwood", "Gull Choir"]},
    "Violet Engine": {"Combustion": ["Combustion", "Piston Heart", "Redline"]},
}
WEIGHTS = [34, 22, 14, 11, 9, 7, 6, 5, 4, 3, 2, 2]
HOURS = [1, 1, 0, 0, 0, 0, 1, 3, 4, 3, 2, 2, 3, 3, 2, 2, 3, 4, 6, 8, 9, 9, 7, 4]


def listening(plays=2400, year=2026, seed=7):
    """About a year of plays with an evening peak and a few favourite artists."""
    rng = Random(seed)
    artists = list(CATALOGUE)
    start = datetime(year, 1, 1, tzinfo=timezone.utc)
    rows = []
    for _ in range(plays):
        # Later artists only appear later in the year, so Discoveries has a story to tell.
        position = rng.choices(range(len(artists)), weights=WEIGHTS)[0]
        earliest = position * 18
        day = rng.randint(earliest, 347)
        hour = rng.choices(range(24), weights=HOURS)[0]
        moment = start + timedelta(days=day, hours=hour, minutes=rng.randint(0, 59))
        artist = artists[position]
        album = rng.choice(list(CATALOGUE[artist]))
        rows.append((int(moment.timestamp()), artist, album, rng.choice(CATALOGUE[artist][album])))
    return sorted(rows)


def server_plan():
    everyone = {"@everyone": ["view_channel"]}
    roles = {**everyone, "Visitors": ["view_channel", "send_messages"],
             "Members": ["view_channel", "send_messages", "connect"],
             "Hosts": ["view_channel", "send_messages", "connect"],
             "Moderators": ["view_channel", "send_messages", "connect", "manage_channels"],
             "Admins": ["administrator"]}
    members = {"Sam": ["Members"], "Rae": ["Members", "Hosts"]}
    hidden = {"@everyone": {"view_channel": False}}

    def room(name, category, kind="text", **overwrites):
        return {"name": name, "category": category, "kind": kind, "overwrites": overwrites}

    before = [
        room("arrivals", "Welcome", **{"@everyone": {"send_messages": False}}),
        room("announcements", "Welcome", **{"@everyone": {"send_messages": False},
                                             "Moderators": {"send_messages": True}}),
        room("general", "Community"),
        room("listening-party", "Community", "voice"),
        room("studio", "Crew", "voice", **hidden, Hosts={"view_channel": True}),
        room("crew-chat", "Crew", **hidden, Hosts={"view_channel": True}, Moderators={"view_channel": True}),
        room("mod-log", "Staff", **hidden, Moderators={"view_channel": True, "send_messages": False}),
        room("reports", "Staff", **hidden, Moderators={"view_channel": True}),
    ]
    after = [
        before[0], before[1],
        room("general", "Community", Visitors={"send_messages": False}),
        room("listening-party", "Community", "voice", Members={"connect": True}, Visitors={"connect": False}),
        room("showcase", "Community", Members={"send_messages": True}, **{"@everyone": {"send_messages": False}}),
        room("studio", "Crew", "voice", **hidden, Hosts={"view_channel": True}, Sam={"view_channel": True}),
        before[5], before[6],
        room("appeals", "Staff", **hidden, Moderators={"view_channel": True}, Visitors={"view_channel": True}),
    ]
    return [{"name": "Before the relaunch", "roles": roles, "members": members, "channels": before},
            {"name": "After the relaunch", "roles": roles, "members": members, "channels": after}]


def node_report():
    queue = [("Night Signal", "Arc Station", 155_000), ("Cold Tide", "Glass Harbour", 212_000),
             ("Paper Moths", "Juniper Vale", 188_000), ("Pressure", "Neon Fathom", 241_000),
             ("Porchlight", "Moth Parade", 199_000), ("Soft Machines", "Orchid Static", 263_000),
             ("Low Earth", "Paper Satellites", 174_000), ("Velvet Hours", "Quiet Cartel", 302_000),
             ("Delta", "Rivermouth", 226_000), ("Updraft", "Saffron Kites", 181_000),
             ("Shoreline", "Tidewell", 207_000), ("Combustion", "Violet Engine", 158_000)]
    return {
        "info": {"version": {"semver": "4.2.2"}, "lavaplayer": "2.2.6",
                 "sourceManagers": ["soundcloud", "bandcamp", "http"],
                 "plugins": [{"name": "dizzybot-sources", "version": "1.1.1"}]},
        "stats": {"players": 14, "playingPlayers": 9, "uptime": 3 * 86_400_000 + 4 * 3_600_000},
        "queue": [{"title": title, "author": author, "durationMs": length} for title, author, length in queue],
    }


def node_history(points=90, seed=5):
    """Five-second readings from the sample node: players playing, CPU, memory and dropped frames."""
    rng = Random(seed)
    readings, playing = [], 6
    for i in range(points):
        playing = max(2, min(14, playing + rng.choice((-1, 0, 0, 0, 1))))
        cpu = 4 + playing * 1.6 + rng.random() * 3
        readings.append({"playing": playing, "players": 14, "cpu": round(cpu, 1),
                         "memory": 310 + playing * 9 + rng.randint(-6, 6) + (i % 30) * 2,
                         "deficit": rng.choice((0, 0, 0, 0, 0, 0, 3, 12)) if playing > 9 else 0})
    return readings


def workflow():
    return {
        "rules": [
            {"template": "rules"},
            {"template": "welcome", "channel": "100"},
            {"trigger": "keyword", "match": "lfm", "action": "reply", "text": "Link Last.fm with ?setfm.",
             "min_days": 0, "cooldown": 60},
            {"trigger": "keyword", "match": "free nitro", "action": "alert", "text": "Possible scam message.",
             "channel": "200", "min_days": 0, "cooldown": 10},
        ],
        "trigger": "command", "content": "rules", "accountDays": 45,
    }


def events(days=30, end=date(2026, 12, 14), seed=3):
    rng = Random(seed)
    rows = []
    for offset in range(days):
        day = (end - timedelta(days=days - 1 - offset)).isoformat()
        weekend = (end - timedelta(days=days - 1 - offset)).weekday() >= 5
        for kind, low, high in (("moderation", 2, 9), ("configuration", 0, 4), ("recovery", 0, 2),
                                ("availability", 0, 1)):
            count = rng.randint(low, high) + (3 if weekend and kind == "moderation" else 0)
            if offset == days - 9 and kind == "availability":
                count = 4
            if offset == days - 9 and kind == "recovery":
                count = 6
            if count:
                rows.append({"date": day, "kind": kind, "count": count})
    return rows


def museum():
    """Three made-up old versions, read by the same code as real ones."""
    from io import BytesIO
    import zipfile

    from ecosystem.museum import ZipShelf, collect

    def command(name, *rest):
        return f'@bot.command(name="{name}")\nasync def {name}(ctx):\n    await ctx.send("{name}")\n' + "\n".join(rest)

    def packed(day, files):
        stream = BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            for name, text in files.items():
                archive.writestr(zipfile.ZipInfo(name, (*day, 12, 0, 0)), text)
        return ZipShelf(stream.getvalue)

    first = command("ping") + "\n" + command("fm")
    places = [
        ("first-bot.zip", packed((2025, 2, 4), {"corgi.py": first}), None),
        ("summer.zip", packed((2026, 6, 20), {
            "bot.py": first + "\n" + command("ban"), "lastfm.py": command("wk"), ".env": "EXAMPLE=1"}), "2026.06.20.1"),
        ("winter.zip", packed((2026, 12, 14), {
            "bot.py": command("ping") + "\n" + command("ban"), "lastfm/listening.py": command("fm") + "\n" + command("wk"),
            "community/giveaways.py": command("giveaway"), "runtime/actualic.sqlite3": "sample"}), "2026.12.14.1"),
    ]
    return collect(places)[0]
