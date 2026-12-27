# Actualic command guide

Run `?help` for categories and search, or `?help verification setup` for a command's arguments and examples. Use your server's prefix in place of `?`. Command names and shortcuts from earlier releases still work.

## Listen together

- `?play Stay by Rihanna` searches by title and artist. If there are several plausible recordings, select one from the list.
- `?queue` shows the current track and the next eight. `?nowplaying` or `?np` shows progress, queue size, artwork where available, and playback controls.
- `?pause`, `?resume`, `?skip`, `?loop track`, and `?disconnect` operate from your voice channel. The old `?music` actions use the same backend and cooldown.
- Playback buttons expire after 90 seconds. They are for the requester and recheck voice membership, maintenance, and which track the card represents.
- Enable music in `?modules` first. Songs play from SoundCloud. Search with `?music play TITLE by ARTIST`, or paste a link to one SoundCloud song. Many official uploads only play in SoundCloud's own app; when that happens, Actualic says so and shows the other uploads it found. Last.fm has its own category and keeps its existing settings.

## Configure a server from Discord

| Area | Entry point and example |
|---|---|
| Community modules and prefix | `?modules`, `?prefix !` |
| Command responses | `?response warn fields case,reason` |
| Welcome and goodbye | `?greeting welcome #arrivals embed Welcome {user}!` |
| Levels | `?levelmessage {user} reached level {level}!`, `?levelreward 5 @Regular` |
| Reaction roles and tickets | `?rolepanel button @Events`, `?ticketpanel "Support Tickets" @Support Open a ticket below.` |
| Starboard and logging | `?starboard #highlights ⭐ 3`, `?eventlog #staff-log edit delete` |
| Protection and recovery | `?security setup`, `?protection`, `?protection recovery approval` |
| Staff notes and infractions | `?staff note @Member Follow-up needed`, `?staff infraction @Member Reason`, `?staff records` |
| Staff shift and activity | `?shift start`, `?shift end`, `?staff leaderboard` |
| Delegation | `?staff permissions`, `?staff scopes`, `?staff grant @Moderators staff_read staff_write` |
| Scam screening | `?scam`, `?scam channel #staff-log`, `?scam mode alert`, `?scam trust add example.com` |
| Member verification | Open `?verification` and select **Set up verification**, or run `?verification setup 7 @Verified #members`. Members use `?verify`. |
| Appeals | `?appeals channel #staff-log`, `?appeals inbox`, `?appeals review 24 approve Review complete`. Banned members DM `?appeal SERVER_ID REASON`. |
| Automation | `?automation reply rules Read the server rules.`, `?automation template welcome #arrivals`, `?automation list` |
| Staff retention and audit | `?staff retention 90`, `?staff expiry 30`, `?staff audit`, `?staff incidents` |

The staff setup panel summarises settings and lets authorised users enable or disable each module. The verification form uses Discord role and channel selectors. Existing gates must meet the verification role's permission rules. See [staff operations](../dashboard/STAFF_OPERATIONS.md) for requirements, privacy, and retention.

Review staff records, audit history, appeals and the staff leaderboard in DMs. Notes and appeal decisions still require a restricted staff channel. The older `?ops` interface remains available. Set advanced automation rule age and cooldown with `?automation options RULE_NUMBER DAYS SECONDS`. Change a rule destination with `?automation action RULE_NUMBER send #channel`. If a saved custom command shares a name with a new built-in, use `?automation run NAME`. The dashboard uses the same staff settings and can also edit the full rule list.

## Development smoke checks

Use a development server to confirm component rendering on mobile, playback buttons in voice, role and channel selection in the verification form, and private replies for staff records. Existing long-lived ticket and role panels keep their original restart behaviour.

## Last.fm and ticket usability

- Run `?fmcolour` to check your colour mode. Use `?fmsettings color auto` to choose the cover's colour. The footer shows your play count for the artist. `?fmindex status` shows how many plays the index has published.
- Reopen a ticket with `?ticket reopen`. An administrator can run `?ticket access` for a private list, then restore reviewed access with `?ticket access @Member1 @Member2`.

## Finding commands and entering names

Open `?help` for categories, or run `?help moderation` to search. Command name matching ignores case at the top level. For member and role names with spaces, use double quotes or paste a mention or ID. If Actualic offers a match selector, it returns an ID privately. Run the original command again with that ID.
`?mute @Member "1 hour 30 minutes" Repeated spam` and `?mute @Member 1h30m Repeated spam` use the same timeout duration.

## Last.fm and quarantine

- **Album and artist cards** use your profile colour or trusted artwork. Use Tracks, Albums, Cover, or Listeners where available. Server charts count published plays from opted-in members.
- **Listening reports** use UTC and label any sample-based statistics or duration estimates. Release dates, labels, and durations appear only when Last.fm provides usable values.
- **Collages** accept art or labelled after the size, for example `?fmcollage album month 3 art`.
- **Listening index** requires authorisation on the bot instance you are using. Run `?fmlogin`, approve Actualic on Last.fm, click Finish linking, then use `?fmindex on`.
- **Quarantine** accepts a mention or exact name. Use `?q status` for the private release controls, `?q release @Member` to release by mention, or `?q retention 90` to retain dated completed releases for 90 days. Retention starts off; undated legacy snapshots are kept.
- **Feed health** is available with `?ops feed` or `?scam feed`.

## Development tools

Use your configured server prefix. `?doctor` delivers setup checks by DM.
`?incidents`, `?incidentreview` and `?modreconcile` are administrator-only. `?staff configlog`
shows audited staff settings. `?library` manages private voice playlists,
favourites and optional history. `?wrapped week|month|year` sends an opt-in
recap. See FINAL_MAJOR_RELEASE.md for examples and requirements.
