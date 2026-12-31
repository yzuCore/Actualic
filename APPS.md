# Actualic's apps

Terminal apps for people who run Actualic. They need Python 3.14, and these two installs from the Actualic folder:

```powershell
py -3.14 -m pip install -r config\requirements.txt
py -3.14 -m pip install -r config\requirements-console.txt
```

| App | Start it (Windows) | Start it (anywhere) |
| --- | --- | --- |
| [Control Centre](#control-centre) | `apps\Control Centre.bat` | `python -m management.control_centre` |
| Control Centre on demo data | `apps\Control Centre (demo).bat` | `python -m management.control_centre --demo` |
| [The eye](#the-eye) | `apps\Eye.bat` | `python -m management.control_centre --eye` |
| [Studio](#studio) | `apps\Studio.bat` | `python -m ecosystem` |
| [One Studio app](#studio) | `apps\Atlas.bat`, `apps\Museum.bat` and so on | `python -m ecosystem atlas` |

Every picture here uses made-up data. To look around without a bot, use the demo, or `python -m ecosystem --sample`.

## Control Centre

![The Control Centre](.github/media/control-centre.png)

Start, stop, restart, back up, update and test a bot, with its log beside it. Anything risky asks you to type a word first. Press `:` for a shell, `f` to filter the log and `?` for every key.

In the shell, `claude` and `codex` open Claude Code or Codex in the bot's folder, and `claude why does .fm skip albums` asks a question that can only read the code. You need them installed and signed in.

`--accounts` adds people who have to sign in, each with a role. `--reduced-motion` keeps the screen still.

## The eye

![The eye following the pointer, then testing and showing an error](.github/media/eye.gif)

The eye follows your pointer and shows how the bot is doing. Press `h` to fill the screen with it, `l` for the next look, and `w`, `i` or `u` to change its colours, form or background.

![Nine of the eye's looks: Actualic, Classic, Familiar, Wyrm, Abyss, Reactor, Hive, Saturn and Ghost](.github/media/eye-looks.png)

## Studio

![The Studio launcher, playing the chosen app's film](.github/media/studio.png)

Eight separate apps and a launcher. Each has its own window, layout, themes, settings and ASCII start-up film.

| App | What it's for |
| --- | --- |
| Laboratory | Rehearse outages and interrupted writes on synthetic data |
| Atlas | See who can view, send and manage in each channel, on a sea chart |
| Blueprint | Follow the source's imports from module to module |
| Archive | Explore a Last.fm listening history on a record player |
| Frequencies | Watch the music node live |
| Composer | Build and rehearse automatic replies |
| Timeline | See server activity by day, week or month |
| Museum | Walk through old versions of the bot |

<table>
  <tr>
    <td width="50%"><img src=".github/media/studio-composer.png" alt="Composer, with rules wired from trigger to reply"></td>
    <td width="50%"><img src=".github/media/studio-timeline.png" alt="Timeline, a river of activity that widens on busy days"></td>
  </tr>
  <tr><td align="center"><b>Composer</b></td><td align="center"><b>Timeline</b></td></tr>
</table>

Studio only reads. The [Studio guide](ecosystem/README.md) covers settings, live data, your own files and every key. The older Studio, with all eight in one window, is still there as `python -m ecosystem classic`.

## Resilience

![Resilience starting up](.github/media/resilience-boot.gif)

Resilience watches the bots and their server from outside. It spots crashes, freezes, lost connections, slow databases and filling disks, opens an incident and saves the ten minutes before it.

![An incident in Resilience, with its timeline and black box](.github/media/resilience-incident.png)

It's a separate project, so it isn't in this download. [Get it from its own repository](https://github.com/yzuCore/Actualic-Resilience), which explains how to start it.
