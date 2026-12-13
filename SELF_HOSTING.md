# Self-hosting Actualic

Set up a separate instance of Actualic for your Discord servers.

[Requirements](#what-you-need) · [Discord setup](#1-create-the-bot-in-discord) · [Install](#2-install) · [Configure](#3-configure) · [Start](#4-start) · [Backups](#data-and-backups) · [Updates](#updating)

You can run your own copy of Actualic for your own servers, free. Keep the credit to Actualic and give your copy its own name: see [LICENSE.md](LICENSE.md).

## What you need

- A computer or server that stays on: Windows, Linux or macOS. A small VPS is enough.
- Python 3.14.
- A Discord application with a bot, made in the [Discord Developer Portal](https://discord.com/developers/applications).
- For music only: Java 17 or later and a Lavalink node ([audio setup](audio/README.md)).

## 1. Create the bot in Discord

1. In the Developer Portal, choose **New Application** and give it your own name and picture.
2. Under **Bot**, choose **Reset Token** and copy the token. Treat it like a password.
3. Still under **Bot**, turn on the three privileged gateway intents: **Presence**, **Server Members** and **Message Content**. Actualic asks for all three when it connects.
4. Under **OAuth2 > URL Generator**, tick the `bot` and `applications.commands` scopes, then the permissions for the features you'll use (Administrator is simplest while you try it out). Open the link it gives you to add the bot to your server.

## 2. Install

From the Actualic folder, on Windows:

```powershell
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -r config\requirements.txt
```

On Linux or macOS:

```bash
python3.14 -m venv .venv
.venv/bin/python -m pip install -r config/requirements.txt
```

Optional extras, installed the same way: `config/requirements-music.txt` for music and `config/requirements-image.txt` for image scanning.

## 3. Configure

Copy `config/.env.example` to `config/.env` and paste your token after `DISCORD_TOKEN=`. That's the only required setting; anything left empty switches its feature off. The file explains each one:

| Feature | Settings |
| --- | --- |
| Last.fm | `LASTFM_API_KEY`, `LASTFM_API_SECRET` and a session key file (below) |
| Music | `LAVALINK_PASSWORD`, plus a Lavalink node |
| Twitch alerts | `TWITCH_CLIENT_ID`, `TWITCH_CLIENT_SECRET` |
| Song recognition | `AUDD_API_KEY` |
| Media downloads | `ACTUALIC_COBALT_URL`, `ACTUALIC_COBALT_KEY` (a Cobalt instance you run or may use) |
| Dashboard | `ACTUALIC_DASHBOARD_SECRET` ([dashboard setup](dashboard/README.md)) |

Last.fm sign-ins and saved member content are encrypted with a key kept in its own file. Create one, outside the Actualic folder, and point `ACTUALIC_SESSION_KEY_FILE` at it:

```bash
python -c "import secrets; open('session.key', 'w').write(secrets.token_urlsafe(48))"
```

On Linux, make the file readable only by the account the bot runs as (`chmod 600`). Back it up separately: if it's lost, members have to link Last.fm again.

Keep `config/.env` and the key file private. Never share them or put them in a public repository.

## 4. Start

On Windows, `scripts\start.bat` starts the bot and `scripts\stop.bat` stops it. `scripts\console.bat` opens a menu with status, logs and backups. Anywhere else, run `python bot.py` from the Actualic folder with the virtual environment's Python.

When the bot is online, use `?setup` in your server to see which features are ready, and `?help` to browse commands. Your copy keeps its own data and settings; nothing is shared with the official Actualic bot.

### Keeping it running on Linux

A systemd service restarts the bot if it stops and starts it with the server. Adjust the user and paths, save it as `/etc/systemd/system/actualic.service`, then run `sudo systemctl enable --now actualic`:

```ini
[Unit]
Description=Actualic
After=network-online.target
Wants=network-online.target

[Service]
User=actualic
WorkingDirectory=/opt/actualic
ExecStart=/opt/actualic/.venv/bin/python bot.py
Environment=ACTUALIC_SESSION_KEY_FILE=/etc/actualic/session.key
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
```

`journalctl -u actualic -f` shows its log.

## Data and backups

Everything the bot stores is in the `runtime` folder. Back it up, together with the session key file, before updating. On Windows, the console's **Backup** option makes a checked copy.

## Updating

1. Stop the bot and back up `runtime` and the session key.
2. Replace the code with the new version. Keep your `config/.env` and the `runtime` folder.
3. Install the requirements again (step 2), as new versions can add packages.
4. Start the bot.

If something goes wrong, stop the bot and put back the old code and the backup together.

### Terminal Control Centre

Install `config/requirements-console.txt` in your bot’s Python environment. On Windows, double-click
`Open Control Centre.bat` at the top of this checkout. On Linux or macOS, run
`python -m management.control_centre` from the bot folder. Add `--demo` to explore simulated activity.

Press `t` in the Control Centre to run the full regression suite against the directory shown in its shell. To run a single module, enter `tests test_command_guidance`. The eye reflects failure for the selected bot. Warning output appears in amber.
