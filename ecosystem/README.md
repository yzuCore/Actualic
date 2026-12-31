# Actualic Studio

Actualic Studio is eight separate terminal apps for running and understanding Actualic, and a small launcher that opens them. Each has its own window, layout, colours, settings and ASCII start-up film, and you can have several open at once. They read live data where they can reach it (the bot's database, your Last.fm history, the Lavalink node and your Discord server) and say so plainly where they can't. Made-up data appears only with `--sample`; the Laboratory's rehearsals are always synthetic, so nothing real breaks. Studio only ever reads: it never changes the bot, its database or your server.

Install the base and optional console requirements described in [self-hosting](https://github.com/yzuCore/Actualic/blob/main/SELF_HOSTING.md), then start an app from the source checkout. On Windows you can double-click its file in `apps\` instead, such as `apps\Atlas.bat`:

~~~sh
python -m ecosystem                    # the launcher
python -m ecosystem atlas              # one app by itself
python -m ecosystem atlas --sample     # made-up data, nothing live
python -m ecosystem classic            # the older Studio, with all eight as rooms in one window
~~~

## The apps

| App | What it looks like | What you can do |
| --- | --- | --- |
| Laboratory | Eight test chambers, a role bench and a printer | Run Actualic's real permission, status and storage code against synthetic failures, soak them many times, slide roles up and down to see what the bot would allow, and save the printout. Everything runs in a temporary folder that is deleted afterwards. |
| Atlas | A sea chart, with categories as islands and channels as towns | Sail as any role or member to see what's hidden from them, compare snapshots over time, read it as a table, and run an audit that points out risky permissions. |
| Blueprint | A drawing sheet with the module in the middle | Follow imports from module to module, read the source, list the most used files, find import loops and see what changed since a Git revision. |
| Archive | A record player and a crate of sleeves | Flip through your albums, artists or tracks, and see a year wall, charts, your listening clock, first plays, milestones and streaks. Space replays your whole history. |
| Frequencies | A rack of scopes and level meters | Watch the music node live, freeze it, read any moment, set alarm lines for CPU, memory and dropped frames, and save the readings. |
| Composer | A patch bay with wires from trigger to reply | Write automatic replies, rehearse them against a made-up message, see why each one runs or doesn't, copy the bot's rules, undo anything and save the JSON. |
| Timeline | A river that widens on busy days | See the bot's days by day, week or month, play through them, jump between spikes, compare two periods and save a CSV. |
| Museum | A gallery you walk through | Look at old versions of the bot, read their code, see what changed in a file, compare any two, and find when a command first appeared. |

## Keys

Each app lists its main keys along the bottom, and `?` shows the rest. Everything can be clicked too. These work everywhere:

| Key | Does |
| --- | --- |
| `?` | Help for this app |
| `s` | Settings |
| `t`, `T` | Next or last theme |
| `f`, `Ctrl+P`, `/` | Find anything in this app |
| `o` | Open a file |
| `b` | Play the start-up film again |
| `q` | Quit |

In the launcher, `1` to `8` open an app. `w` chooses between a new window and the current one, `m` opens an app with made-up data, and `h` fills the screen with the eye.

## Settings

Press `s` in any app. Changes show behind the panel as you make them, and each app keeps its own in `runtime/studio/apps.json`. `a` copies one app's look to all of them, and `r` puts it back.

- **Theme**: the app's own, eleven shared ones (phosphor, amber, ice, ember, neon, forest, Actualic purple, deep black, mono, paper and high contrast) or four colours you choose. Words are adjusted if they'd be hard to read.
- **Look and feel**: accent colour, borders, scanlines, clock, motion, smoothness and sound. The start-up film can play every time, faster, once a day or never.
- **This app**: four or more of its own, such as fog in Atlas, turntable speed in Archive or alarm lines in Frequencies.
- **Live data**: where that app finds what it shows. The launcher has them all.

`--reduced-motion` or `ACTUALIC_REDUCED_MOTION=1` turns off the films and all movement, as it does for the Control Centre.

## Opening your own files

Press `o` in an app, or start it with the file:

~~~sh
python -m ecosystem atlas --input plan.json
python -m ecosystem archive --input listening.json --store archive.sqlite3
python -m ecosystem composer --input workflow.json --export edited.json
python -m ecosystem blueprint --compare development
~~~

- `--input` reads a JSON file of up to 2 MiB.
- `--store` keeps a private Archive database. Reimporting overlapping exports doesn't count plays twice. Use `--store` alone to reopen an archive, or press `o` in Archive and choose a `.sqlite3`, `.sqlite` or `.db` file, which opens read-only.
- `--export` sets the name Composer suggests when you press `w` to save. No app ever overwrites an existing file.
- `--compare` adds the files changed since a local Git revision to Blueprint.

Each app says where its data came from: **LIVE** and the source, **NOT CONNECTED** with the reason, **SAMPLE DATA** when started with `--sample`, or **FILE** and its name.

## Museum

The Museum finds old versions near the checkout: version tags in Git, folders beside it that hold a `bot.py` (other than Git checkouts), and ZIP files beside it or one folder down. Press `o` to open a ZIP file kept anywhere else. Identical copies are shown once.

Old versions are never run, imported or unpacked. ZIP files are read in memory. Only source files are listed: databases, `.env` files, JSON data and runtime folders are counted but never shown. Tokens, passwords, webhooks and email addresses left in old code are replaced with `[hidden]`. Everything stays on your PC, and the Museum can't be exported to HTML.

## Live data

Studio reads its settings from `runtime/studio/settings.json` (press `s` to change them) and its keys from `config/.env`, or the `.env` file chosen in Settings. Values already in the environment win, as they do for the bot. Studio reads only the four keys below and never shows them.

| App | Live source | Needs |
| --- | --- | --- |
| Timeline, Composer | The bot's SQLite database, opened read-only. Timeline counts moderation cases, audit records, incidents and appeals per day; Composer loads a server's saved automation rules. | `runtime/actualic.sqlite3`, or the path in Settings |
| Archive | Your Last.fm scrobbles, synced into a private cache at `runtime/studio/lastfm-<user>.sqlite3`. The first sync fetches the whole history (up to 100,000 plays); later syncs fetch only new plays. | `LASTFM_API_KEY` and a username (press `u`) |
| Frequencies | Lavalink's `/v4/info` and `/v4/stats`, every 5 seconds, with load charts for the last few minutes. Lavalink doesn't report queues, so the queue panel hides. | `LAVALINK_PASSWORD`, and the node address in Settings (default `http://127.0.0.1:2333`) |
| Atlas | Your server's roles, channels and overwrites through the Discord API, saved as snapshots in `runtime/studio/atlas-<server>.json` (the last 12 are kept) so you can compare them over time. Press `r` for a new snapshot. | `DISCORD_TOKEN` |

When a source can't be reached, the app stays empty, or keeps its last reading, and says why. Everything Studio saves stays under `runtime/`, which is never committed.

### A bot on a server

On an operator's PC, where `config/vps-console.local.json` is set up, Timeline, Composer and Frequencies read the bot on the server over the same SSH connection as the Control Centre. Studio sends `ecosystem/studio/reader.py`, which runs once as the bot's own user and returns daily counts, automation rules and the music node's readings. It opens the database read-only, and the node's password never leaves the server. Choose `production`, `beta` or `this pc` in Settings; production is the default.

A copy installed with `pkg` uses the settings, history and connection of the checkout it's installed in.

### File formats

- **Atlas** reads a list of labelled snapshots. A channel needs a name, a category and a kind of **text** or **voice**. Supported flags are **view_channel**, **send_messages**, **connect** and **manage_channels**, plus **administrator** on a base role. An optional **members** object maps names to lists of roles, and overwrites can target those names alongside roles. Atlas applies the default role and explicit overwrites. Live snapshots come from the Discord API instead, as described above.
- **Archive** reads a saved Last.fm recent-tracks JSON response, up to 20,000 entries. Times are shown in UTC. A partial export gives a partial history. Last.fm credentials stay outside the app.
- **Frequencies** reads an object with **info**, **stats** and **queue**. The first two use Lavalink's response shapes. Queue entries use **title**, **author** and **durationMs**. It uses Actualic's pinned-version check and keeps only the fields it shows.
- **Composer** reads **rules**, **trigger**, **content** and **accountDays**, and checks rules with the same validator the bot uses: up to 12 rules, cooldowns from 10 to 3,600 seconds, and a channel for send, alert and join rules.
- **Timeline** reads an array such as **[{"date":"2026-12-13","kind":"recovery","count":2}]**. It keeps dates, event types and counts and discards other fields, so individual incidents stay out of the app.

~~~json
[
  {
    "name": "Room plan",
    "roles": {"@everyone": ["view_channel"], "Hosts": ["send_messages"]},
    "channels": [
      {"name": "arrivals", "category": "Public", "kind": "text",
       "overwrites": {"@everyone": {"view_channel": false}, "Hosts": {"view_channel": true}}}
    ]
  }
]
~~~

Blueprint reads the source without running it, so commands registered at runtime may be missing. A Blueprint of a private checkout shows its paths, symbol names and table names, so treat anything you copy from it with the same care as the code.

## HTML export

The earlier standalone browser pages are still available with `--out`. They are kept working as they are, but new features go into Studio.

~~~sh
python -m ecosystem all --out ./actualic-apps
python -m ecosystem blueprint --compare development --out ./actualic-apps
python -m ecosystem atlas --input ./server-plan.json --out ./actualic-apps
~~~

Atlas, Frequencies and Composer embed the input you choose in the generated page, so handle those pages with the same care as the input. Archive and Timeline read their files in the browser without embedding them.

## For contributors

- `ecosystem/apps/` holds the separate apps, one module each. `kit.py` has what they share (the start-up film, settings, help, search and live data), `sheet.py` is the page each one draws itself on, `films.py` the start-up films, `themes.py` the colours and `open.py` starts one with its data. They're tested in `tests/test_ecosystem_apps.py`.
- `ecosystem/studio/app.py` is the older Studio's shell: the masthead, room list, key bar, room switching and file opening.
- `ecosystem/studio/rooms/` holds one module per room, each a `Room` subclass with its key, title, accent colour, help text and keys.
- `ecosystem/studio/style.py` and `parts.py` hold the shared widgets and helpers. The colours come from `management/control_centre/palette.py`, which both apps use; text colours there must reach a contrast of 4.5:1. A room can also give one sentence for the start screen (`glance`) and things to find (`find`).
- `ecosystem/studio/sources.py` holds the live sources. Each one is read-only and can be tested with a temporary database and a fake fetch function.
- `ecosystem/samples.py` makes the deterministic, made-up sample data.
- The engines (`simulation.py`, `history.py`, `workflows.py` and `blueprint.py`) are shared with the HTML export and tested in `tests/test_ecosystem.py`. The Studio tests are in `tests/test_ecosystem_studio.py`, `tests/test_ecosystem_studio_live.py`, `tests/test_ecosystem_native.py` and `tests/test_ecosystem_terminal.py`.
