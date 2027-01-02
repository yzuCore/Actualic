# Actualic development dashboard

The dashboard runs inside the bot, on 127.0.0.1 port 8765. [dashboard.actualic.net](https://dashboard.actualic.net) is the production bot's, for servers with the normal Actualic in them. Server owners can manage servers they own while the bot is connected.

To run the development bot's own dashboard on your computer:

1. In the Discord Developer Portal, open the development application. Under OAuth2, register the exact redirect URI `http://127.0.0.1:8765/callback` and save.
2. In the development project's `config/.env`, set `ACTUALIC_DASHBOARD_SECRET` to that application's OAuth2 client secret. Keep the existing bot token in its own setting. The dashboard gets its client ID from the connected application.
3. Start the development bot normally. Open `http://127.0.0.1:8765/` and choose **Sign in with Discord**. Select your server. A server must share this development bot and list your Discord account as its owner.
4. Pick a page from the menu, or search for a setting. A switch saves as soon as you flip it. Anything with more to fill in has **Save** and **Undo**. Settings that post something, or need confirming in Discord, ask which channel to use. Changes apply to the running bot straight away.
5. Sign out to revoke this browser session. Sessions expire after one hour and are cleared when the bot restarts. Removing the dashboard secret and restarting disables the web listener.

To host your own copy, put a TLS reverse proxy on the same machine, set `ACTUALIC_DASHBOARD_ORIGIN` to the exact HTTPS origin, preserve its Host header, and register that origin plus `/callback` in Discord. Keep port 8765 private. Exclude the OAuth callback query from proxy logs. Browser sessions and rate limits are local to one bot process. Test owner transfers, refused writes, channel permissions and interactive panels with the development bot before exposing the service.

## Look and front-end files

The dashboard uses the shared brand kit in `web/brand/`: colours, type, the light theme and the animated logo. `server.py` serves an explicit allowlist (`ASSETS`): the dashboard's own files at the root, and the brand files it needs under `/brand/`. Nothing else in `web/` is reachable. A new brand file must be added to `ASSETS` and to `management/source-manifest.txt`.

Every response carries the existing Content-Security-Policy plus `X-Frame-Options`, `X-Content-Type-Options`, `Cross-Origin-Opener-Policy`, `Permissions-Policy` and `Referrer-Policy`. HSTS is sent only for HTTPS and edge-key traffic, never on plain loopback. Scripts never parse markup (`innerHTML` and similar are banned by `tests/test_dashboard.py`), and pages contain no inline code.

`theme.js` applies the visitor's saved theme before the page draws. It uses the same `ac-theme` storage key as actualic.net, but the two sites are separate origins, so each remembers its own choice. Navigation icons in `app.js` are the same line icons as the public site, stored as data. Every page needs an icon and a place in the menu, and tests check both.

- `app.js`: signing in, the menu, search, the overview, loading and error messages.
- `fields.js`: draws each setting and saves it.
- `staff.js`: the Staff and safety page.
- `tools.js`: Studio, Timeline, Insights, Music and its full player, Mixtapes, Personas, Passport and Sandbox.

## Adding a setting

`settings.py` describes every setting as a `Card`: its page, name, one-line explanation, fields, current values and the Discord command that changes it. The page draws whatever is listed there, so a new setting needs no JavaScript.

Saving runs the real command as the signed-in owner, so permissions, limits and checks are the same as in Discord. The server then reads the setting back and only answers "Saved." if it held. Add the new card to `tests/dashboard_checks.py`, which saves every setting through the real bot and fails if one is missing.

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

## Setup inside Discord

`.autosetup` can also open as a page inside Discord (an Activity). It has an address of its own: the dashboard isn't reachable from it, and only Discord may show it in a frame. Without the settings below, the button doesn't appear.

1. In the Discord Developer Portal, turn on Activities for the bot's application and map `/` to the page's address. Add any HTTPS redirect address under OAuth2, as Discord asks for one.
2. Send that address to the dashboard's port through a proxy that adds `X-Actualic-Edge-Key`, and forwards only the paths in `ASSETS` and `/setup/` from `dashboard/setup_web.py`. `web/setup-worker` does this with Cloudflare.
3. Set `ACTUALIC_SETUP_ORIGIN` and `ACTUALIC_SETUP_EDGE_KEY`, then restart the bot.

Only the server owner gets in. That's checked when the page opens, on every request and again before each change. The bot applies the preview it showed, whatever the page sends back. A visit lasts 30 minutes, is kept only in memory, and uses no cookies.

## Studio preview

Use the development dashboard's **Actualic Studio** panel to save one reusable template per message type. Welcome and goodbye use the existing module toggles. Test delivery requires a non-public destination and a usable bot permission set. Announcements can only be published after confirmation. External preview images are limited to Discord's CDN. Timeline filters the newest 100 available records. Delegated staff see only the moderation, incident and configuration categories granted by their existing scopes.

## Live dashboard

Use the search to jump to Studio, Timeline, Insights, Music, Mixtapes, Personas, Passport or Sandbox. Personas previews each look's avatar and banner without applying it; applying one and the seasonal switch use the same checks and cooldown as `.persona`. Studio drafts stay in the tab while you browse or switch servers. Reloading or closing the tab discards that unsaved work. Unsaved settings are kept while you move between pages, and you're warned before leaving with any left. Recent moderation records and Timeline have independent search controls. Timeline refreshes while open and rechecks staff access on every load.

The Music page reads the selected server's playback. Changing anything needs the same as in Discord: being in Actualic's voice channel, and a DJ role when the server has one.

`/#song=<server ID>` opens the full player for one server, and music cards link to it as **View on website**. Any member who can see the voice channel can open it. They get the player pages and nothing else, their membership and roles are read again before every change, and what they can't change is greyed out. Passport editing changes your own profile. Hide custom details to keep your bio, artwork preferences and optional Last.fm statistics private.

The beta bot's dashboard has no public address. Reach it with the SSH dashboard launcher and the callback above. Pulse has its own public address and shares only uptime, latency and published notices.
