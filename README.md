<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/repository/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/repository/banner-light.svg">
  <img src="assets/repository/banner-light.svg" width="1200" alt="Actualic — a free Discord bot for moderation, music and community">
</picture>

[![Discord bot](assets/repository/badge-discord.svg)](https://actualic.net/)
[![Python 3.14](assets/repository/badge-python.svg)](SELF_HOSTING.md#what-you-need)
[![Self-hostable](assets/repository/badge-self-host.svg)](SELF_HOSTING.md)

Actualic helps you moderate and protect your server, listen together, and run your community. It includes a web dashboard, configurable command responses and tools for recovering from accidental or unwanted server changes.

[Website](https://actualic.net/) · [Dashboard](https://dashboard.actualic.net/) · [Command guide](COMMAND_GUIDE.md) · [Self-hosting](SELF_HOSTING.md) · [Releases](https://github.com/yzuCore/Actualic/releases)

## Getting started

Actualic’s default prefix is `?`. Once the bot is in your server, start here.

| Command | What it does |
| --- | --- |
| `?help` | Browse and search commands. |
| `?setup` | Check which features are ready to use. |
| `?modules` | Enable or disable server features. |
| `?prefix !` | Change the server's command prefix. |
| `?doctor` | Check server setup, service health and backups privately. |

Use `?help <command>` for arguments and examples. If you change the prefix, use the new prefix in place of `?`.

## Features

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/repository/features-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/repository/features-light.svg">
  <img src="assets/repository/features-light.svg" width="1200" alt="Protection and recovery, music and Last.fm, and community and dashboard features">
</picture>

- **Moderation** — bans, timeouts, warnings, case history and custom moderation responses.
- **Security** — anti-nuke protection, spam and raid detection, quarantine, integration alerts, scam screening and word filters.
- **Recovery** — channel recovery and opt-in saving of personal messages for eligible channel restorations.
- **Staff tools** — delegated permissions, notes, infractions, appeals and configuration history.
- **Community** — welcome messages, levels, role panels, tickets, starboard, giveaways, birthdays, confessions, social notifications, activity statistics, custom automation and temporary voice rooms.
- **Music** — SoundCloud playback, queues, playlists, favourites and filters. Playback is experimental.
- **Last.fm** — listening cards, artwork colours, reports, collages, server charts and an opt-in listening index.
- **Games** — quizzes, riddles, word games and multiplayer games such as Connect Four.
- **Dashboard** — manage server settings and supported features outside Discord.

## Privacy

Message recovery and the Last.fm listening index require individual opt-in where applicable. Enabling a server feature does not automatically opt its members in to automatic message saving.

Recovered messages are delivered privately to their original authors after the required access and restoration checks. Staff records and other sensitive information are kept out of public configuration panels.

Use `?mydata` or `/mydata` to view your data and privacy controls, or `?forgetprofile DELETE` to request profile deletion. Backups have their own retention policy.

## Documentation

| Guide | What it covers |
| --- | --- |
| [Command guide](COMMAND_GUIDE.md) | Commands, configuration examples, permission requirements and limits. For every command on your instance, use `?help` in Discord. |
| [Self-hosting](SELF_HOSTING.md) | Create a Discord bot, install Actualic, configure it, start it and manage backups and updates. |
| [Audio setup](audio/README.md) | Set up Lavalink for SoundCloud playback. |
| [Dashboard setup](dashboard/README.md) | Set up the dashboard and Discord sign-in. |
| [Maintainer guide](CONTRIBUTING.md) | Branch roles, local checks and release verification. |
| [Source manifest](management/source-manifest.txt) | Files included in a sanitised source export. |

This private repository contains source and tests. Actualic Sessions has its own development lifecycle.

## Offline apps

Run [Actualic Studio](ecosystem/README.md) on your own machine: seven offline tools in one terminal app, from outage rehearsals to a listening-history explorer. Start it with `python -m ecosystem`.

## Where things are

| Folder | What's in it |
| --- | --- |
| `bot.py` | Starts the bot and loads every feature |
| `core/` | Shared helpers: embeds, emojis, permissions, command input and modules |
| `moderation/`, `security/`, `community/`, `lastfm/`, `utilities/` | The features, by area |
| `database/` | Storage, backups and migrations |
| `dashboard/` | The web dashboard that runs inside the bot |
| `audio/` | Music: the Lavalink plugin and its setup |
| `web/` | actualic.net (`site`), the shared brand kit (`brand`) and the verification worker |
| `management/` | The local console, the `actualic` command line, the control centre and release tools |
| `config/` | Requirements, release notes and the example settings; your `config/.env` lives here |
| `scripts/` | Windows launchers: start, stop, console, control centre and the command line |
| `tests/` | The test suite: `py -3.14 -m unittest discover -s tests -t .` |

## Credits and licence

Actualic was made by Actualic, and credit for it goes to Actualic. You can self-host and change it for free, as long as you keep that credit, give your copy its own name and don't sell it. See [LICENSE.md](LICENSE.md) for the full terms and the licences of parts made by others.
