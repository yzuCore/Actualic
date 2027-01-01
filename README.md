<p align="center">
  <a href="https://actualic.net"><img src=".github/media/banner.png" alt="Actualic: moderation, protection, music and community tools. Free." width="100%"></a>
</p>

<p align="center">
  <a href="https://discord.com/oauth2/authorize?client_id=1547018483940982844"><img src="https://img.shields.io/badge/Add_to_Discord-7a27ec?style=for-the-badge&logo=discord&logoColor=white" alt="Add to Discord"></a>
  <a href="https://actualic.net"><img src="https://img.shields.io/badge/Website-1b1626?style=for-the-badge" alt="Website"></a>
  <a href="https://dashboard.actualic.net"><img src="https://img.shields.io/badge/Dashboard-1b1626?style=for-the-badge" alt="Dashboard"></a>
  <a href="https://discord.gg/MzY8UuR2RN"><img src="https://img.shields.io/badge/Support_server-1b1626?style=for-the-badge" alt="Support server"></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Lines_of_code-136%2C883-9d3ffd?style=flat-square&logo=python&logoColor=white&labelColor=1b1626" alt="Lines of code">
  <img src="https://img.shields.io/badge/Commands-571-9d3ffd?style=flat-square&logo=gnometerminal&logoColor=white&labelColor=1b1626" alt="Commands">
  <img src="https://img.shields.io/badge/Servers-7-9d3ffd?style=flat-square&logo=discord&logoColor=white&labelColor=1b1626" alt="Servers">
</p>

Actualic is a free Discord bot that runs a server with you: it moderates, stops raids, puts back what gets deleted, plays music and keeps a community busy. Every feature is free, and you can run your own copy.

**[Get started](#get-started)** · **[Features](#features)** · **[Dashboard](#dashboard)** · **[Apps](#apps)** · **[Self-hosting](#run-your-own-copy)** · **[Guides](#guides)** · **[Releases](https://github.com/yzuCore/Actualic/releases)**

## Get started

[Add Actualic](https://discord.com/oauth2/authorize?client_id=1547018483940982844) to your server, then type these. The prefix is `.` until you change it.

| Command | What it does |
| --- | --- |
| `.setup` | Sets up the main features and shows what's ready |
| `.help` | Browse and search every command |
| `.modules` | Turn features on or off |
| `.prefix !` | Change the prefix |
| `.doctor` | Check permissions, health and backups, privately |

`.help <command>` gives a command's arguments and examples.

## Features

| | |
| --- | --- |
| **Moderation** | Bans, timeouts, warnings, case history, notes, appeals and your own response messages |
| **Protection** | Anti-nuke, raid and spam detection, quarantine, scam screening, word filters and integration alerts |
| **Verification** | Keeps new members out of your channels until they verify on verify.actualic.net |
| **Recovery** | Puts back deleted channels, and reposts their messages from chat backup |
| **Community** | Welcomes, levels, role panels, tickets, starboard, giveaways, birthdays, confessions and temporary voice rooms |
| **Last.fm** | Listening cards in the colours of the artwork, reports, collages and server charts |
| **Music** | Songs in voice with queues, playlists, filters, lyrics that follow along, and a radio picked from your Last.fm |
| **Economy** | Pretend money with jobs, crimes, heists, a shop and milestones |
| **Games** | Quizzes, riddles, word games and multiplayer games such as Connect Four |

There are more than 500 commands and subcommands. Type them, or use their slash versions, such as `/music play`. See [every command](COMMANDS.md), [search them on the website](https://actualic.net/commands) or read the [command guide](COMMAND_GUIDE.md).

## Dashboard

Change settings in a browser instead of typing commands. It's in beta, at [dashboard.actualic.net](https://dashboard.actualic.net).

<p align="center"><img src=".github/media/dashboard.png" alt="The dashboard's overview page, with module status and a chart of server activity" width="100%"></p>

## Apps

Actualic comes with terminal apps for the people who run it. The [apps guide](APPS.md) has more pictures and how to start each one.

### Control Centre

Start, stop, update and watch a bot from one screen. The eye shows its state: green is healthy, red is an error, and it closes when the bot is offline.

<p align="center"><img src=".github/media/control-centre.png" alt="The Control Centre, with a large animated eye, two bots' status and a live log" width="100%"></p>

### Studio

Eight separate terminal apps, each with its own look: rehearse outages, map who can see which channel, explore a listening history, watch the music node, build automatic replies and browse old versions of the bot. Studio only reads, so it can't change your server.

<table>
  <tr>
    <td width="50%"><img src=".github/media/studio-archive.png" alt="Archive, with a record player and a crate of albums"></td>
    <td width="50%"><img src=".github/media/studio-atlas.png" alt="Atlas, a sea chart showing who can see each channel"></td>
  </tr>
  <tr>
    <td align="center"><b>Archive</b>: your listening history</td>
    <td align="center"><b>Atlas</b>: who can see what</td>
  </tr>
</table>

### Resilience

<p align="center"><img src=".github/media/resilience-boot.gif" alt="Resilience starting up: the logo is forged from steel, breaks apart and becomes the machine eye" width="100%"></p>

Watches the bots from outside, works out what went wrong, and keeps the ten minutes before it. It's a separate program, so the bots carry on if it stops. It has its own repository: **[get Resilience](https://github.com/yzuCore/Actualic-Resilience)**.

<p align="center"><img src=".github/media/resilience.png" alt="Resilience's overview, with the machine eye and the health of the server, bots and music node" width="100%"></p>

<sub>Every picture here uses made-up data.</sub>

## Run your own copy

You need Python 3.14 and a Discord application. On Windows:

```powershell
git clone https://github.com/yzuCore/Actualic.git
cd Actualic
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -r config\requirements.txt
.venv\Scripts\python -m management.cli setup
.venv\Scripts\python -m management.cli start
```

The setup wizard asks for your bot's token and creates its settings. [Self-hosting](SELF_HOSTING.md) covers Linux and macOS, creating the Discord application, music, backups and updates.

## Privacy

- Saved messages and the Last.fm listening index are off until each member turns them on.
- Chat backup is off until the server owner turns it on. Members can opt out with `.privacy`.
- `.mydata` shows what Actualic keeps about you. `.forgetprofile DELETE` asks for your profile to be deleted.
- Recovered messages go privately to the person who wrote them.

The full [privacy policy](https://actualic.net/privacy) is on the website.

## Guides

| I want to… | Read |
| --- | --- |
| use the bot | [Command guide](COMMAND_GUIDE.md) and [every command](COMMANDS.md) |
| run my own copy | [Self-hosting](SELF_HOSTING.md) |
| set up music | [Audio setup](audio/README.md) |
| set up the dashboard | [Dashboard setup](dashboard/README.md) |
| use the terminal apps | [Apps](APPS.md) and [Studio](ecosystem/README.md) |
| watch my bot for problems | [Resilience](https://github.com/yzuCore/Actualic-Resilience) |
| change the code | [Contributing](CONTRIBUTING.md) and [the tests](tests/README.md) |
| report a security problem | [Security](.github/SECURITY.md) |

<details>
<summary><b>Where things are in the code</b></summary>

| Folder | What's in it |
| --- | --- |
| `bot.py` | Starts the bot and loads every feature |
| `core/` | Shared helpers: embeds, emojis, permissions, command input and modules |
| `moderation/`, `security/`, `community/`, `lastfm/`, `utilities/` | The features, by area |
| `database/` | Storage, backups and migrations |
| `dashboard/` | The web dashboard that runs inside the bot |
| `audio/` | Music: the Lavalink plugin and its setup |
| `web/` | actualic.net (`site`), the shared brand kit (`brand`) and the verification worker |
| `ecosystem/` | Actualic Studio |
| `management/` | The local console, the `actualic` command line, the control centre and release tools |
| `config/` | Requirements, release notes and the example settings; your `config/.env` lives here |
| `apps/`, `scripts/` | Windows launchers |
| `tests/` | The test suite: `py -3.14 -m unittest discover -s tests -t .` |


</details>

## Help and feedback

Ask in the [support server](https://discord.gg/MzY8UuR2RN), [open an issue](https://github.com/yzuCore/Actualic/issues/new/choose) or email [actualic@proton.me](mailto:actualic@proton.me).

## Credits and licence

Actualic was made by Actualic, and credit for it goes to Actualic. You can self-host and change it for free, as long as you keep that credit, give your copy its own name and don't sell it. See [LICENSE.md](LICENSE.md) for the full terms and the licences of parts made by others.

Link checks are by [linkTrace](https://github.com/yzuCore/linkTrace), Actualic's own scam link checker. It uses the list of confirmed phishing pages from [PhishTank](https://phishtank.org).

Image scanning is by [Federal](https://github.com/yzuCore/Federal), Actualic's own picture checker. It uses models by [OwenElliott](https://huggingface.co/OwenElliott/image-safety-classifier-l) (MIT) and [AdamCodd](https://huggingface.co/AdamCodd/vit-base-nsfw-detector) (Apache 2.0).
