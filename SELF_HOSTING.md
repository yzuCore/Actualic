# Self-hosting Actualic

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
4. Under **OAuth2 > URL Generator**, tick `bot` and `applications.commands`. For a first run in a test server, give the bot View Channel, Send Messages, Embed Links and Read Message History. Add moderation and channel permissions when you enable the features that need them. Open the generated link and choose your server.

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

Optional extras, installed the same way: `config/requirements-music.txt` for music, `config/requirements-image.txt` for image scanning and `config/requirements-console.txt` for the animated terminal tools.

## 3. Run the setup wizard

From the same folder on Windows:

```powershell
.venv\Scripts\python -m management.cli setup
```

On Linux or macOS:

```bash
.venv/bin/python -m management.cli setup
```

Paste your Discord token at the hidden prompt. Press Enter to skip any optional integration. The wizard offers Last.fm, the loopback dashboard and an existing Lavalink node. It creates the private configuration and encryption key without replacing an existing one. You can add integrations later in `config/.env`. The example file lists the available settings.

| Feature | Settings |
| --- | --- |
| Last.fm | `LASTFM_API_KEY`, `LASTFM_API_SECRET` and a session key file (below) |
| Music | `LAVALINK_PASSWORD`, plus a Lavalink node |
| Twitch alerts | `TWITCH_CLIENT_ID`, `TWITCH_CLIENT_SECRET` |
| Song recognition | `AUDD_API_KEY` |
| Media downloads | `ACTUALIC_COBALT_URL`, `ACTUALIC_COBALT_KEY` (a Cobalt instance you run or may use) |
| Website screenshots | `ACTUALIC_CLOUDFLARE_ACCOUNT`, `ACTUALIC_CLOUDFLARE_BROWSER_TOKEN` (a token with only the Browser Run - Edit permission) |
| File checks (`.virustotal`) | `ACTUALIC_VIRUSTOTAL_KEY`, the free key from your VirusTotal account. It allows 500 checks a day and isn't for commercial use |
| Talking to Actualic (`.ask`) | `ACTUALIC_CLOUDFLARE_ACCOUNT` and `ACTUALIC_CLOUDFLARE_AI_TOKEN` (a token with only Workers AI permissions; the free allowance is per day). Or `ACTUALIC_AI_URL`, the local address of a llama.cpp server, which also takes over when Cloudflare's allowance runs out. Put its personality in `personality.txt` in the folder given to `--path` |
| Dashboard | `ACTUALIC_DASHBOARD_SECRET` ([dashboard setup](dashboard/README.md)) |

The wizard creates `config/session.key` for Last.fm sign-ins and protected member content. Keep it and `config/.env` private. Back up the key separately. If you move the installation, update `ACTUALIC_SESSION_KEY_FILE` to the key’s new absolute path. Keep it readable only by the bot account. Losing it can make encrypted data unreadable.

## 4. Start

From the checkout, activate your virtual environment and use `python -m management.cli start`, `python -m management.cli status`, `python -m management.cli stop` or `python -m management.cli doctor`. The commands manage the local bot on Windows, Linux and macOS. You can still use the Windows launchers in `scripts` or run `python bot.py` in the foreground.

When the bot is online, use `.setup` in your server to see which features are ready, and `.help` to browse commands. Your copy keeps its own data and settings; nothing is shared with the official Actualic bot.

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

### Run local checks

In the Control Centre, press `t` to run the full regression suite against the source
folder shown in its shell. For a smaller run, open the shell and enter
`tests test_command_guidance`. The eye shows the test state for the selected bot.

Press `w` to cycle eye themes. In the control shell, use `eye themes` to see the choices, `eye theme sentinel` to pick one, `eye theme random` for a different theme or `eye theme reset` for Original. Press `y` in demo mode for the theme showcase, or `m` to toggle reduced motion. Press `i` to change the eye's form (human, cat, dragon, camera lens, planet and more) and `u` to change the scene behind it. The **auto** scene follows the bot: stars when it's online, a storm when it has an error, falling code during tests. In the shell, `eye looks` lists ready-made combinations, `eye look wyrm` picks one and `eye random` surprises you. Your choices are stored under your local user configuration.

### Find a command incident

When a command fails unexpectedly, copy its reference from Discord. Use `logs incidents <reference>` in the Control Centre shell, or cycle the live filter with `f` to **Incidents**. `errors` groups repeated failures by code, operation and exception type.

Incident codes use `ACT-<area>-<stage>`. Areas are `MUSIC` for playback and library, `LISTEN` for Last.fm, `STAFF` for staff tools, `SEC` for protection, `REC` for recovery, `MOD` for moderation, `TICKET` for tickets, `VOICE` for voice rooms, `OPS` for operator tools and `CMD` for other commands. Stages are `01` for a service failure, `02` for a Discord request, `03` for an unexpected execution failure and `04` for a write that could not be confirmed. Input and permission errors keep their existing codes.

The rotating console log records the reference, operation, surface, stage, severity, exception type and outcome. If the outcome is **unconfirmed**, check whether the operation took effect before retrying. Command arguments, Discord IDs, credentials, error message bodies and tracebacks stay out of these diagnostic events.

Local Control Centres can search these records directly. A VPS console can display incidents once its remote log helper forwards the structured records. Older helpers continue to return their existing health summaries.

## Data and backups

Everything the bot stores is in the `runtime` folder. Back it up, together with the session key file, before updating. On Windows, the console's **Backup** option makes a checked copy.

## Updating

1. Stop the bot and back up `runtime` and the session key.
2. Replace the code with the new version. Keep your `config/.env` and the `runtime` folder.
3. Install the requirements again (step 2), as new versions can add packages.
4. Start the bot.

If something goes wrong, stop the bot and put back the old code and the backup together.

Operator installs can copy `config/targets.example.toml` to `config/targets.toml` to choose local development and production release folders or an existing VPS console launcher. The TOML file stays local, and omitted keys use the existing configuration. Self-hosters running one bot can use the local commands above.
