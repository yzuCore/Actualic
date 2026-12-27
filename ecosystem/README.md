# Actualic Studio

Actualic Studio is one terminal app with eight rooms of tools for running and understanding Actualic. Rooms read live data where Studio can reach it (the bot's database, your Last.fm history, the Lavalink node and your Discord server) and say so plainly where it can't. Made-up sample data appears only with `--sample`; the Laboratory's rehearsals are always synthetic, so nothing real breaks. You can also open your own file in any room that reads one. Studio only ever reads: it never changes the bot, its database or your server.

Install the base and optional console requirements described in [self-hosting](https://github.com/yzuCore/Actualic/blob/main/SELF_HOSTING.md), then run Studio from the source checkout. On Windows you can double-click `apps\Studio.bat` or `apps\Museum.bat` instead:

~~~sh
python -m ecosystem            # the start screen
python -m ecosystem archive    # straight into a room
python -m ecosystem --sample   # sample data only, nothing live
~~~

## Rooms

| Key | Room | For | What you can do |
| --- | --- | --- | --- |
| 1 | Laboratory | operators | Run Actualic's real permission, status and storage code against synthetic data: Discord outages, a write interrupted mid-transaction, a checkpoint restore and role hierarchy checks. Everything runs in a temporary folder that is deleted afterwards. |
| 2 | Atlas | server admins | See who can view, send, connect and manage in each channel of a server plan. Pick a second snapshot to see what a change would give or take away. |
| 3 | Blueprint | contributors | Search the source by module, command or table. Follow imports, importers and tests from module to module, go back with `b`, and spot import cycles. |
| 4 | Archive | members | Explore a listening history: a weekly rhythm heatmap, plays by month, rankings, first plays, milestones and streaks. |
| 5 | Frequencies | operators | Check a saved Lavalink report: versions, sources, plugins, load and the queue. |
| 6 | Composer | server admins | Build automation rules with a form, rehearse them against a made-up event and see why each rule fires or not. Edit the JSON directly on its own tab, and export to a new file. |
| 7 | Timeline | operators | Step through daily counts of moderation, configuration, recovery and availability events. |
| 8 | Museum | everyone | Browse old versions of the bot: what each one added, when a command first appeared, and the code itself. |

## Keys

| Key | Does |
| --- | --- |
| `1`–`8`, `0` | Open a room, or the start screen |
| `↑` `↓`, `Enter` | Move through the room list and open a room |
| `Tab` | Move between controls in a room |
| `Esc` | Back to the room list |
| `f`, `Ctrl+P` | Find anything in any room: commands, modules, channels, artists, rules, days, rehearsals and old versions |
| `o` | Open a file in the current room |
| `s` | Settings: where Studio finds live data |
| `?` | Help for the current room |
| `q` | Quit |

The start screen says what each room has found. On it, `w`, `i` and `u` change the eye's colour theme, form and background; the Control Centre uses the same choice.

Each room lists its own keys along the bottom: `u` and `r` choose a Last.fm user and sync in Archive, `g` picks a server in Atlas and Composer, `r` takes a new Atlas snapshot or reconnects Frequencies, `r` reruns the Laboratory rehearsals, `[` and `]` step through Timeline's days and reorder Composer's rules, `a`, `x` and `e` add, delete and export rules in Composer, `/` searches Blueprint and the Museum, and `c` compares two versions in the Museum. Room keys also work while the room list has focus. On a terminal narrower than 100 columns the room list hides, and `Esc` returns to the start screen instead.

## Opening your own files

Press `o` in a room, or start Studio with the file:

~~~sh
python -m ecosystem atlas --input plan.json
python -m ecosystem archive --input listening.json --store archive.sqlite3
python -m ecosystem composer --input workflow.json --export edited.json
python -m ecosystem blueprint --compare development
~~~

- `--input` reads a JSON file of up to 2 MiB into the room you start in.
- `--store` keeps a private Archive database. Reimporting overlapping exports doesn't count plays twice. Use `--store` alone to reopen an archive, or press `o` in Archive and choose a `.sqlite3`, `.sqlite` or `.db` file, which opens read-only.
- `--export` sets Composer's export file. Without it, `e` asks for one. Composer never overwrites an existing file.
- `--compare` adds the files changed since a local Git revision to Blueprint.
- `--reduced-motion` keeps the eye still. Setting `ACTUALIC_REDUCED_MOTION=1` does the same, as it does for the Control Centre.

The masthead shows where the current room's data came from: a green **LIVE** badge and its source, **NOT CONNECTED** with the reason, **SAMPLE DATA** when started with `--sample`, or the name of the file you opened. The room list shows each room's current state, such as `8/8 ✓`, `2.4k` plays or `offline`.

## Museum

The Museum finds old versions near the checkout: version tags in Git, folders beside it that hold a `bot.py` (other than Git checkouts), and ZIP files beside it or one folder down. Press `o` to open a ZIP file kept anywhere else. Identical copies are shown once.

Old versions are never run, imported or unpacked. ZIP files are read in memory. Only source files are listed: databases, `.env` files, JSON data and runtime folders are counted but never shown. Tokens, passwords, webhooks and email addresses left in old code are replaced with `[hidden]`. Everything stays on your PC, and the Museum can't be exported to HTML.

## Live data

Studio reads its settings from `runtime/studio/settings.json` (press `s` to change them) and its keys from `config/.env`, or the `.env` file chosen in Settings. Values already in the environment win, as they do for the bot. Studio reads only the four keys below and never shows them.

| Room | Live source | Needs |
| --- | --- | --- |
| Timeline, Composer | The bot's SQLite database, opened read-only. Timeline counts moderation cases, audit records, incidents and appeals per day; Composer loads a server's saved automation rules. | `runtime/actualic.sqlite3`, or the path in Settings |
| Archive | Your Last.fm scrobbles, synced into a private cache at `runtime/studio/lastfm-<user>.sqlite3`. The first sync fetches the whole history (up to 100,000 plays); later syncs fetch only new plays. | `LASTFM_API_KEY` and a username (press `u`) |
| Frequencies | Lavalink's `/v4/info` and `/v4/stats`, every 5 seconds, with load charts for the last few minutes. Lavalink doesn't report queues, so the queue panel hides. | `LAVALINK_PASSWORD`, and the node address in Settings (default `http://127.0.0.1:2333`) |
| Atlas | Your server's roles, channels and overwrites through the Discord API, saved as snapshots in `runtime/studio/atlas-<server>.json` (the last 12 are kept) so you can compare them over time. Press `r` for a new snapshot. | `DISCORD_TOKEN` |

When a source can't be reached, the room stays empty, or keeps its last reading, and the masthead says why. Everything Studio saves stays under `runtime/`, which is never committed.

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

- `ecosystem/studio/app.py` is the shell: the masthead, room list, key bar, room switching and file opening.
- `ecosystem/studio/rooms/` holds one module per room, each a `Room` subclass with its key, title, accent colour, help text and keys.
- `ecosystem/studio/style.py` and `parts.py` hold the shared widgets and helpers. The colours come from `management/control_centre/palette.py`, which both apps use; text colours there must reach a contrast of 4.5:1. A room can also give one sentence for the start screen (`glance`) and things to find (`find`).
- `ecosystem/studio/sources.py` holds the live sources. Each one is read-only and can be tested with a temporary database and a fake fetch function.
- `ecosystem/samples.py` makes the deterministic, made-up sample data.
- The engines (`simulation.py`, `history.py`, `workflows.py` and `blueprint.py`) are shared with the HTML export and tested in `tests/test_ecosystem.py`. The Studio tests are in `tests/test_ecosystem_studio.py`, `tests/test_ecosystem_studio_live.py`, `tests/test_ecosystem_native.py` and `tests/test_ecosystem_terminal.py`.
