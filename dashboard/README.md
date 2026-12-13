# Actualic development dashboard

Find the dashboard setup, storage notes and feature previews in one place.

[Appearance](#look-and-front-end-files) · [Storage](#storage-and-recovery) · [Studio](#studio-preview) · [Live dashboard](#live-dashboard)

The dashboard runs inside the development bot, on 127.0.0.1 port 8765. Use the Discord application that owns the development bot. Account owners can manage servers they own while the bot is connected.

1. In the Discord Developer Portal, open the development application. Under OAuth2, register the exact redirect URI `http://127.0.0.1:8765/callback` and save.
2. In the development project's `config/.env`, set `ACTUALIC_DASHBOARD_SECRET` to that application's OAuth2 client secret. Keep the existing bot token in its own setting. The dashboard gets its client ID from the connected application.
3. Start the development bot normally. Open `http://127.0.0.1:8765/` and choose **Sign in with Discord**. Select your server. A server must share this development bot and list your Discord account as its owner.
4. Choose a settings page, a configuration action and its fields. The destination channel receives confirmations and any Discord-native interactive setup or role panels. Choose a private staff channel for security configuration. Module changes apply to the running bot.
5. Sign out to revoke this browser session. Sessions expire after one hour and are cleared when the bot restarts. Removing the dashboard secret and restarting disables the web listener.

For a future hosting trial, put a TLS reverse proxy on the same machine, set `ACTUALIC_DASHBOARD_ORIGIN` to the exact HTTPS origin, preserve its Host header, and register that origin plus `/callback` in Discord. Keep port 8765 private. Exclude the OAuth callback query from proxy logs. Browser sessions and rate limits are local to one bot process. Test owner transfers, refused writes, channel permissions and interactive panels with the development bot before exposing the service.

## Look and front-end files

The dashboard uses the shared brand kit in `web/brand/`: colours, type, the light theme and the animated logo. `server.py` serves an explicit allowlist (`ASSETS`): the dashboard's own files at the root, and the brand files it needs under `/brand/`. Nothing else in `web/` is reachable. A new brand file must be added to `ASSETS` and to `management/source-manifest.txt`.

Every response carries the existing Content-Security-Policy plus `X-Frame-Options`, `X-Content-Type-Options`, `Cross-Origin-Opener-Policy`, `Permissions-Policy` and `Referrer-Policy`. HSTS is sent only for HTTPS and edge-key traffic, never on plain loopback. Scripts never parse markup (`innerHTML` and similar are banned by `tests/test_dashboard.py`), and pages contain no inline code.

`theme.js` applies the visitor's saved theme before the page draws. It uses the same `ac-theme` storage key as actualic.net, but the two sites are separate origins, so each remembers its own choice. Navigation icons in `app.js` are the same line icons as the public site, stored as data. Every page in `ACTIONS` needs an icon, and a test checks this.

The top bar, sign-in screen and footer link to actualic.net, its Terms of Service and Privacy Policy, and the support server.

## Storage and recovery

Before starting this build with existing data, take a management-console database backup. The first moderation-case operation moves guild-scoped case records into an indexed table in one transaction. Existing case numbers and legacy unscoped records are preserved. To roll back, stop the bot, retain a separate copy of its current runtime directory, and restore the pre-update source and matching backup together. A database from before migration will lack subsequent changes.

New guilds have snipe capture disabled. Administrators can opt in with `/enable_snipe`, set expiry and exclusions with `snipepolicy`, and clear capture with `/disable_snipe`. Use `activityretention 30` to expire XP after 30 days of inactivity; 0 preserves it indefinitely. Cleanup runs every six hours. Leaving a guild removes community configuration and XP. `forgetprofile DELETE` erases the caller's saved Last.fm link, encrypted session, preferences and XP. Moderation evidence and previous backups have separate lifetimes.

For a source archive choose **export** in the local console. The reviewed manifest excludes runtime data, private configuration, archives, logs, keys and third-party binaries. Supply a fresh private configuration and install Lavalink separately when setting up another instance.

Windows Last.fm sessions continue to use DPAPI. On Linux, install the requirements and generate a Fernet key once under the bot service account, outside the project. For example, in a **new** private directory owned by that account:

```sh
(umask 077; python -c "from cryptography.fernet import Fernet; open('session.key','xb').write(Fernet.generate_key())")
```

Set `ACTUALIC_SESSION_KEY_FILE` to the absolute path. Back it up separately. Changing the key or moving from Windows requires users to authorise Last.fm again. Managed Lavalink diagnostic files in runtime contain only timestamp, level and logger name. Three previous files are retained.

## Studio preview

Use the development dashboard's **Actualic Studio** panel to save one reusable template per message type. Welcome and goodbye use the existing module toggles. Test delivery requires a non-public destination and a usable bot permission set. Announcements can only be published after confirmation. External preview images are limited to Discord's CDN. Timeline filters the newest 100 available records. Delegated staff see only the moderation, incident and configuration categories granted by their existing scopes.

## Live dashboard

Use the settings search to jump to Studio, Timeline, Insights, Music, Mixtapes, Personas, Passport or Sandbox. Personas previews each look's avatar and banner without applying it; applying one and the seasonal switch use the same checks and cooldown as `?persona`. Studio drafts stay in the tab while you browse or switch servers. Reloading or closing the tab discards that unsaved work. Recent moderation records and Timeline have independent search controls. Timeline refreshes while open and rechecks staff access on every load.

The Music page reads the selected server's SoundCloud playback. The server owner needs access to Actualic's current voice channel and the normal DJ permissions to use pause, skip or queue controls. Passport editing changes your own profile. Hide custom details to keep your bio, artwork preferences and optional Last.fm statistics private.

For the hosted development bot, use the existing SSH dashboard launcher and the same Discord callback. Pulse has its own public address and shares only uptime, latency and published notices.
