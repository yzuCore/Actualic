# Actualic

Actualic is a free, multipurpose Discord bot for moderation, server security, music, Last.fm and community management. It includes a web dashboard, configurable command responses and tools for recovering from accidental or unwanted server changes.

**Default prefix:** `?`

[Website](https://actualic.net/) · [Dashboard](https://dashboard.actualic.net/) · [Command guide](COMMAND_GUIDE.md) · [Releases](https://github.com/yzuCore/Actualic/releases) · [Self-hosting](SELF_HOSTING.md) · [Maintainer guide](CONTRIBUTING.md)

## Getting started

Once Actualic is in your server, these commands are a good place to start.

| Command | What it does |
| --- | --- |
| `?help` | Browse and search commands. |
| `?setup` | Check which features are ready to use. |
| `?modules` | Enable or disable server features. |
| `?prefix !` | Change the server's command prefix. |
| `?doctor` | Check server setup, service health and backups privately. |

Use `?help <command>` for arguments and examples. If you change the prefix, use the new prefix in place of `?`.

## Features

- **Moderation** — bans, timeouts, warnings, case history and custom moderation responses.
- **Security** — anti-nuke protection, spam and raid detection, quarantine, integration alerts, scam screening and word filters.
- **Recovery** — channel recovery, chat backup that reposts a deleted channel's messages, and opt-in saved messages that only their author can get back.
- **Staff tools** — delegated permissions, notes, infractions, appeals and configuration history.
- **Community** — welcome messages, levels, role panels, tickets, starboard, giveaways, birthdays, confessions, social notifications, activity statistics, custom automation and temporary voice rooms.
- **Music** — SoundCloud playback, queues, playlists, favourites and filters. Playback is experimental.
- **Last.fm** — listening cards, artwork colours, reports, collages, server charts and an opt-in listening index.
- **Games** — quizzes, riddles, word games and multiplayer games such as Connect Four.
- **Dashboard** — manage server settings and supported features outside Discord.

## Privacy

Saved messages and the Last.fm listening index need each member to opt in. Chat backup is on by default after a notice; owners can turn it off and members can opt out with `?privacy`. Enabling a server feature does not automatically opt its members in to automatic message saving.

Recovered messages are delivered privately to their original authors after the required access and restoration checks. Staff records and other sensitive information are kept out of public configuration panels.

Use `?mydata` or `/mydata` to view your data and privacy controls, or `?forgetprofile DELETE` to request profile deletion. Backups have their own retention policy.

## Documentation

The [command guide](COMMAND_GUIDE.md) covers common commands, configuration examples, permission requirements and feature limits. For the full command list available on your instance, use `?help` in Discord.

## Self-hosting

To run your own copy, follow [self-hosting](SELF_HOSTING.md): creating the Discord bot, installing, settings, starting it, backups and updates. Music and the dashboard have their own guides: [audio setup](audio/README.md) and [dashboard setup](dashboard/README.md).

The repository is private and contains source and tests. See the [maintainer guide](CONTRIBUTING.md) for branch roles, local checks and release verification.

The [source manifest](management/source-manifest.txt) lists the files included in a sanitised source export. Actualic Sessions has its own development lifecycle.

## Offline apps

Run [Actualic Studio](ecosystem/README.md) on your own machine: eight tools in one terminal app, from outage rehearsals to a listening-history explorer. Start it with `python -m ecosystem`.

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
