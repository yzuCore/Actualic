# Actualic command guide

Use `.ping` to see Actualic’s latency or `.serverinfo` to see server
counts and the creation date. Replace `.` with your server prefix if it differs.

## Slash commands

Nearly every command has a slash version. Discord allows 100 for a bot, so they share groups:

| Group | What's in it |
|---|---|
| `/music` | Play, queue, radio, lyrics and sound |
| `/lastfm` · `/charts` · `/whoknows` | Your Last.fm, your top music, and who listens to what |
| `/mod` · `/cases` | Bans, timeouts, messages and moderation history |
| `/community` · `/server` | Levels, tickets and posts · server details, channels and snipe |
| `/money` · `/risk` | Earning and spending · bets, robberies and heists |
| `/games` · `/pictures` · `/words` · `/friends` · `/random` | Fun |
| `/tools` | Search, avatars, screenshots and times |

Commands with parts of their own keep their name: `.giveaway start` is `/giveaway start`. `.help <command>` shows each one's slash version.

They run exactly like the typed ones, with the same permissions, limits and word filters. Staff groups only show to people who can manage messages. Change that in Server Settings, under Integrations.

## Giveaways, birthdays, confessions and social notifications

Staff commands below need Manage Server.

- `.giveaway start 1d 2 Nitro` posts a giveaway with an Enter button. Clicking it again asks before you leave. `.giveaway require <message> role @Role` adds a rule; `level 5`, `age 30` (account days), `stay 7` (days in the server) and `clear` also work. Use `end`, `reroll` and `cancel` with the giveaway's message ID or link, and `.giveaway` to list running ones.
- `.event create 2d Movie night | 10` posts an event with Going, Maybe and Can't buttons. The number after `|` limits the places, and later people join a waiting list. Everyone going is pinged when it starts. This needs Manage Events. `.event` lists what's coming up, and `.event cancel <message>` cancels one.
- `.birthday set 14 March` saves a day and month (no year); `.birthday remove` deletes it. Staff set `.birthday channel #channel` and `.birthday role @Role`, or `off`. Dates are UTC.
- `.confessions channel #channel` turns confessions on and posts a Confess button. Staff can add `reports #channel`, `threads on`, `block <number> 1|7|30|forever`, `unblock <number>` and `delete <number>`. Nobody can see who wrote a confession.
- `.social add bluesky name.bsky.social #news @Role` posts new activity. YouTube takes the channel ID (starting `UC`), Twitch the username. `.social remove <platform> <account>` and `.social` to list feeds.

## Command aliases

Many commands have shorter names. `.help <command>` lists them under **Also works**.

| Command | Also works |
|---|---|
| `.play` · `.join` · `.disconnect` | `.p` · `.connect` · `.leave`, `.dc` |
| `.volume` · `.skip` · `.clearqueue` | `.vol` · `.next` · `.cq` |
| `.avatar` · `.userinfo` · `.serverinfo` | `.av`, `.pfp` · `.whois` · `.si` |
| `.serverbanner` · `.servericon` | `.sbanner` · `.sicon` |
| `.channelinfo` · `.roleinfo` · `.timeoutlist` | `.ci` · `.ri` · `.mutelist` |
| `.purge` · `.help` | `.clear` · `.cmds`, `.commands` |
| `.quarantine` · `.quarantine release` | `.jail` · `.unjail` |
| `.voice permit` · `.voice disconnect` | `.voice allow` · `.voice kick` |

Administrators can add up to 40 more for their own server:

- `.alias add gone disconnect` makes `.gone` work like `.disconnect`. Subcommands work too: `.alias add cell quarantine status`.
- `.alias list` shows them, and `.alias remove gone` takes one away.
- An alias stands for the command's name only. The command keeps its own permissions and cooldown, so an alias never lets anyone do more than before.
- A name Actualic already uses, or one of your own automation commands, can't be replaced. If your server already had an automation command with one of the names above, yours still runs.

## Development additions

- Revoking a legacy exemption removes it from the old storage as well as the effective list. Source rollback retains the live database. Restoring an older database backup can restore historical policy and requires reviewing exemptions before starting the bot.
- The owner manages Bad Words and its shared alert destination from Discord or the dashboard. Integration switches are independent of the anti-nuke preset. An enabled integration sends alerts unless quarantine mode and integration containment are both on, in which case its events count toward the configured threshold.
- Both exemption commands use the same effective list, including legacy entries. Removing a direct exemption retires any matching legacy entry. The owner should review existing exemptions in the Protection panel because historical entries have no author recorded.
- The server owner manages modules, event logging, anti-nuke, and protection settings. Ordinary members receive no reply when opening these settings panels. `.wl add` writes a current protection exemption and `.wl remove` clears both current and legacy exemptions.
- Check `.protection integrations` for webhook coverage. Webhook alerts are opt-in. Automatic quarantine also requires integration containment, an active quarantine policy and enough verified actions to meet its threshold.
- `.fmindex status` shows the older-history import, recent sync and first verified update. Playback failures end with `ACT-MUSIC-01`.
- Use `.nick me New nickname` or `.nick me reset` for your own nickname. Actualic needs Manage Nicknames and a higher role. Server owners can edit their own nickname directly in Discord.
- Use `.milestone 1000` for your 1,000th indexed scrobble, or `.artistmilestone Artist | 250` for an artist’s 250th indexed scrobble. Use the buttons to browse neighbours. These are positions in the local index. Full lifetime ordering is unverified.
- Recovery keeps up to 100 copies per channel and 2,000 copies or 4 MiB of text per server. At capacity, newer copies replace the oldest ones, including copies with no expiry. Busy captures, edited messages and deleted messages may be excluded. Consent and author-only retrieval still apply.
- Development source archives include `source-export.json` with the release, source commit when known and UTC export time. A standalone untracked source can report an unknown commit.
- On the VPS-managed Windows development installation, **Export** uses the configured VPS Console and reads the running development service’s source. The ZIP filename includes the deployed release version. A failed VPS export reports an error. Standalone installations export their own local source.
- Use `.discoverydate Artist` (`.dd`), `.lastlistened Artist`, `.discoveries`, `.milestone`, and `.artistmilestone Artist` with the free, opt-in listening index. These show indexed history, which can be incomplete.
- Use `.q @Member reason` or `.jail @Member reason` to quarantine. It works as a switch: **using either again on a member who is already quarantined lets them out**, even if you add a reason. To let someone out on purpose, `.unjail @Member` or `.q release @Member` never quarantines anyone, so it's the safer habit. `.q status` shows who is in quarantine.
- After a release, or a ban from the quarantine notice, Actualic asks in the quarantine channel whether to **Move to archive** or **Delete** it. Administrators can press either, and nothing happens until someone does. `.q cleanup` does the same for older channels.
- `.q @Bot reason` works on bots too. A bot's own role can't be taken off it, so that role's permissions are cleared, and a release gives them back. Bots trusted with `.trustbots`, and bots above Actualic, can't be quarantined.
- `.nick @YourName New name` uses your Change Nickname permission. Actualic still needs Manage Nicknames and must be above you. Discord does not support member timeouts on bots.
- Only the server owner can assign Administrator roles through `.role @Member @Role`. Review the confirmation before granting. Actualic still checks both role hierarchies.

Run `.help` for categories and search, or `.help verification setup` for a command's arguments and examples. Use your server's prefix in place of `.`. Command names and shortcuts from earlier releases still work.

## Saved messages, chat backup and member roles

Three features sound alike. **Channel recovery** puts a deleted channel back. **Chat backup** (`.chatbackup`) reposts its recent messages. **Saved messages** (`.recovermessages`) are copies only you can get back, by direct message. All message copies are encrypted, so a copy of Actualic without an encryption key saves none.

- Open `.recovermessages` to check availability, recording readiness, recent captures and your private retrieval options. In **My saved messages**, enable auto-save for your future text or turn it off and erase your saved copies. **Test recovery** uses an isolated synthetic copy and makes no Discord changes.
- Use `.recovermessages server forever` or **Default retention** → `forever` to keep new eligible copies without a time limit. The default covers new channels too. Channel and category overrides, server and channel quotas, individual consent, and deletion safeguards still apply. Existing expiry dates stay in force. After a bot disconnect, unconfirmed no-expiry copies are removed after seven days because Discord may have missed a deletion. Confirmed copies remain subject to the existing restoration history and access checks.
- Chat backup is off until the server owner turns it on with `.chatbackup server on`. Nothing is posted when it starts, but `.chatbackup` shows anyone whether it's on. `.chatbackup server off` stops it and deletes the copies, and members can use `.chatbackup optout`. Age-restricted channels, tickets and quarantine rooms are never included.
- `.chatbackup on #channel` (server owner) keeps the channel's newest 500 text messages for up to 30 days. When deletion recovery restores the channel, automatically or with `.protection restore`, Actualic reposts the history there through a webhook, with each author's name, avatar and original time and no pings, and says so in the alert channel. If the channel was recreated another way, an administrator runs `.chatbackup restore OLD_CHANNEL_ID`; Actualic finds a recreated channel with the same name, or you can name one. Members can use `.chatbackup optout`. `.chatbackup` shows what's backed up.
- `.chatbackup` offers the server owner a button that covers every channel and turns on automatic restore. If several channels were deleted, its menu can restore them all, one at a time.
- `.chatbackup embeds on` (server owner) keeps bots' messages and embeds too, and restored ones say a bot sent them. Staff, log, ticket and call channels are left out, and so are buttons, uploaded pictures and webhook posts. `off` deletes the saved ones.
- `.chatbackup preview OLD_CHANNEL_ID [#destination]` sends administrators a private restore plan with the destination, remaining message count and next command. It checks access without reposting or opening a webhook.
- `.imute @Member 2h Spamming GIFs` stops a member posting images and GIFs for a while, or until `.iunmute @Member` if you leave the time out. Actualic makes a role called `imute` and blocks attachments and link previews for it in every channel, so giving someone the role by hand works too. Where another role still lets them post images, Actualic deletes them. `.imagescan action imute 1h` does this to people whose images are flagged.
- `.temprole @Member @Events 7d` gives a role and takes it away when the time is up. Running it again changes the time.
- `.stickyroles on` gives people their roles back when they leave and rejoin within 90 days. It needs Manage Server and Manage Roles, and is off until you turn it on. Roles with powerful permissions, roles above Actualic's and roles that carry fake permissions aren't given back. With verification on, people get their roles back after they verify. A `.temprole` that hasn't ended comes back with its time. `.stickyroles off` deletes what was saved.
- `.purge 40` deletes the 40 messages before yours. `.purge 40 skip 20` keeps the newest 20 and deletes the 40 before those. Reply to a message with `.purge 40` to keep it and everything after it. Add a member, `bots`, `links` or `images` to delete only those, from the last 1,000 messages: `.purge 40 bots`, `.purge 10 @Member images`.
- `.slowmode 10s` makes people wait between messages, up to 6 hours. Add a channel to change another one, and use `.slowmode off` to stop it. It needs Manage Channels.
- `.delete #channel` deletes a channel or category for good, after asking. Leave the channel out to delete the one you're in. It needs Manage Channels, and anti-nuke counts it as a deletion by you. Only the server owner can use it on a channel set to always come back.
- `.massdelete #one #two #three` deletes up to 50 channels, after asking. `.category delete Events` deletes a category and everything in it, while `.delete Events` keeps the channels.
- `.category create`, `.category rename` and `.channel rename` do what they say. `.servername Lantern Bay` renames the server, and `.setservericon` with a picture attached changes its picture.
- `.category perms` and `.channel perms` change what a role or member can do there: `.channel perms #general @Members deny send messages`. `reset` goes back to the usual. Separate several permissions with commas.
- `.role create #9d3ffd Event team` makes a role with no permissions. `.role rename`, `.role delete` and `.role perms @Helper allow manage messages` change one, and `.role strip @Helper` takes every permission away.
- All of these need the matching Discord permission, such as Manage Channels, Manage Roles or Manage Server. You can't change a role above yours, or hand out a permission you don't have. **Anti-nuke counts every single change as yours**, so five deleted channels are five deletions. Actualic warns you first if it would quarantine you, and stops partway if it does. The server owner and people on the exempt list aren't counted.
- `.role @Member "Game Nights"` adds the role or shows a **Remove** confirmation if they already have it. The older add/remove subcommands still work. Powerful or integration-managed roles must be handled directly in Discord.

## User Install and protection presets

- `/fm` works with a server or user installation. Use `/fmlogin` for private Last.fm authorisation. Prefix commands still work wherever Actualic receives messages. Discord controls whether a user-installed reply is visible to others, and Actualic skips reactions when it cannot post them through its bot account.
- FM artwork uses the largest validated image for the same album that fits the download and pixel limits. Thumbnail, large image and off still control where it appears. Discord controls the exact rendered thumbnail size.
- Send `.security` and use its menu to turn each protection on or off, or to turn everything off. Only the server owner can.
- For a guided start, use `.security setup`. Pick a private alert channel and use **Test alert** to try a local preview. For a sample event log and channel permission check, use **Logging** in `.setup`.
- Try `.antinuke alerts light` for five qualifying actions in 30 seconds or `.antinuke alerts medium` for three in 20 seconds. `harsh` triggers on the first action, and it's the recommended one. Use `.antinuke quarantine medium` to review and confirm automatic containment. Legitimate changes can also trigger containment, especially on Harsh. If a bot does it, Actualic first clears the permissions of that bot's own role, and releasing the bot gives them back. Pick the bots you trust with `.trustbots`, or use `.wl add @bot`.
- **Set up everything** on `.antinuke` turns on every protection at once: quarantine, new bots and webhooks, invites that give roles, raids, spam and automatic restores. You see what it does first, and it finishes with what to do next. It keeps a preset or threshold you chose.
- Presets count verified kicks and bans, role and channel deletions or renames, significant server identity edits, webhook changes, non-exempt bot additions, privileged role grants and significant channel permission overwrites. Voice activity and other server settings can be watched separately. Use `.protection threshold` to return to custom thresholds and legacy event coverage.
- Containment ignores the server owner, Actualic and configured exemptions. `.nuke` counts as a channel deletion by the member who ran it, and its confirmation says so when anti-nuke is on. Changing the enforcement policy starts a fresh burst. An alert is updated with related audit entries and watcher findings. The Incidents module controls whether a matching staff record is stored. Updates keep the original retention deadline. A failed Discord delivery can still be recorded in staff history.
- The local management console exports the local checkout. Use **Export** in the VPS console for a fresh, versioned source archive of either deployed bot.

## Listen together

- `.play Stay by Rihanna` searches by title and artist. If there are several plausible recordings, select one from the list.
- `.queue` shows the current track and the next eight. `.nowplaying` or `.np` shows progress, queue size, artwork where available, and playback controls.
- `.pause`, `.resume`, `.skip`, `.loop track`, and `.disconnect` operate from your voice channel. The old `.music` actions use the same backend and cooldown.
- Playback buttons expire after 90 seconds. They are for the requester and recheck voice membership, maintenance, and which track the card represents.
- Enable music in `.modules` first. Songs play from YouTube first and SoundCloud second. Search with `.music play TITLE by ARTIST`, or paste a link to one song. Many official uploads only play in SoundCloud's own app; when that happens, Actualic says so and shows the other uploads it found. Last.fm has its own category and keeps its existing settings.
- `.radio` keeps playing songs picked from your Last.fm. `.lyrics` follows the words of the song on your Last.fm, and the **Lyrics** button on the music card follows the one playing here.

## Configure a server from Discord

| Area | Entry point and example |
|---|---|
| Quick setup | `.autosetup` (server owner; pick a kind of server, check the changes, then apply. It fills in only what's missing: a private alerts channel, anti-nuke and raid alerts, word filter, scam-link alerts and music, plus welcomes, levels, starboard, suggestions, voice rooms, tickets and a server log if you choose them. The log can have a channel for each kind, two, one, or only the ones you pick. Anti-nuke starts on Harsh unless you've set your own limits. Afterwards it can post a guide for members. Automatic quarantine is a separate confirmation. **Literally Everything** turns on every feature, a honeypot, image checks and protection that acts on people by itself, then lists what's left for you to do). Mention Actualic or run `.about` for its prefix and links |
| Community modules and prefix | `.modules`, `.prefix` (press **Change prefix** and type the new one, which changes only that bot), `.prefix !` |
| Command responses | `.response warn fields case,reason`, `.response ban title {member} is gone`, `.response ban dm You were banned from {server}: {reason}`. It shows a preview with a button. `{user}`, `{server}`, `{channel}`, `{member_count}` and `{date}` fill themselves in |
| Who can use what | `.access command play @DJ #music`, `.access module Games #bots`, `.access list`, `.access reset play` (administrators). Someone without access is told which roles or channels they need |
| Welcome and goodbye | `.greeting welcome #arrivals embed Welcome {user}!` (`{user}` mentions the member in a welcome, and is their name in a goodbye) |
| Levels | `.levelmessage {user} reached level {level}!`, `.levelchannel #level-ups` (or `off`), `.levelreward 5 @Regular`, `.levelrewards` (XP roles and what to fix), `.levelbackfill 5` (preview, then confirm) |
| Personas | `.persona` (pick a look), `.persona custom` (your own name, name font and colours, picture, banner and bio), `.persona cute`, `.persona preview y2k`, `.persona default`, `.persona seasonal on` (Christmas, Halloween, New Year and April Fools on their dates, then back) (server owner; changes Actualic's name, avatar, banner and bio in this server only) |
| Reaction roles and tickets | `.rolepanel button @Events`, `.ticketpanel "Support Tickets" @Support Open a ticket below.` |
| Starboard and logging | `.starboard #highlights ⭐ 3`, `.eventlog #staff-log edit delete` |
| Protection and recovery | `.security setup`, `.protection`, `.protection recovery approval` |
| Automatic punishments | `.scam punish timeout 1d` (alert, timeout, kick, ban or quarantine; owner or admin), `.honeypot action kick` (softban, ban, kick, timeout, quarantine or alert). Both default to the existing behaviour |
| Staff notes and infractions | `.staff note @Member Follow-up needed`, `.staff infraction @Member Reason`, `.staff records` |
| Staff activity | `.staff leaderboard` |
| Delegation | `.staff permissions`, `.staff scopes`, `.staff grant @Moderators staff_read staff_write` |
| Scam screening | `.scam`, `.scam channel #staff-log`, `.scam mode alert`, `.scam trust add example.com` |
| Member verification | The server owner runs `.verification server` and presses **Set it up**. New members get an Unverified role and see one channel until they use `.verify`. To open only a few channels instead, use `.verification setup 7 @Verified #members`. |
| Appeals | `.appeals channel #staff-log`, `.appeals inbox`, `.appeals review 24 approve Review complete`. Banned members DM `.appeal SERVER_ID REASON`. |
| Automation | `.automation reply rules Read the server rules.`, `.automation template welcome #arrivals`, `.automation list` |
| Staff retention and audit | `.staff retention 90`, `.staff expiry 30`, `.staff audit`, `.staff incidents` |

The staff setup panel summarises settings and lets authorised users enable or disable each module. The verification form uses Discord role and channel selectors. Existing gates must meet the verification role's permission rules. See [staff operations](dashboard/STAFF_OPERATIONS.md) for requirements, privacy, and retention.

Review staff records, audit history, appeals and the staff leaderboard in DMs. Notes and appeal decisions still require a restricted staff channel. The older `.ops` interface remains available. Set advanced automation rule age and cooldown with `.automation options RULE_NUMBER DAYS SECONDS`. Change a rule destination with `.automation action RULE_NUMBER send #channel`. If a saved custom command shares a name with a new built-in, use `.automation run NAME`. The dashboard uses the same staff settings and can also edit the full rule list.

Use `.staff records NUMBER` to reopen a specific strike, suspension, termination or other staff record by DM. New infractions stay in case history by default. `.staff expiry 1–365` sets an expiry for future infractions, and `.staff expiry 0` keeps them until deleted. Existing records keep their original expiry.

## Development smoke checks

Use a development server to confirm component rendering on mobile, playback buttons in voice, role and channel selection in the verification form, and private replies for staff records. Existing long-lived ticket and role panels keep their original restart behaviour.

## Last.fm and ticket usability

- Run `.fmcolour` to check your colour mode. Use `.fmsettings color auto` to choose the cover's colour. The footer shows your play count for the artist. `.fmindex status` shows how many plays the index has published.
- Reopen a ticket with `.ticket reopen`. An administrator can run `.ticket access` for a private list, then restore reviewed access with `.ticket access @Member1 @Member2`.

## Finding commands and entering names

Open `.help` for categories, or run `.help moderation` to search. Command name matching ignores case at the top level. For member and role names with spaces, use double quotes or paste a mention or ID. If Actualic offers a match selector, it returns an ID privately. Run the original command again with that ID.
`.mute @Member "1 hour 30 minutes" Repeated spam` and `.mute @Member 1h30m Repeated spam` use the same timeout duration.

## Last.fm and quarantine

- **Album and artist cards** use your profile colour or trusted artwork. Use Tracks, Albums, Cover, or Listeners where available. Server charts count published plays from opted-in members.
- **Listening reports** use UTC and label any sample-based statistics or duration estimates. Release dates, labels, and durations appear only when Last.fm provides usable values.
- **Your profile:** `.fmprofile` puts your totals, top artists, most played songs and loved songs on one card. `.fmprofile bio [text]` adds a line about you, and `.fmprofile bio off` removes it.
- **Looking back:** `.onthisday` shows what you played on this date in each of the last ten years. `.receipt week|month|quarter|6months|year|lifetime` prints your top ten songs as a receipt.
- **Collages** accept art or labelled after the size, for example `.fmcollage album month 3 art`.
- **Listening index** requires authorisation on the bot instance you are using. Run `.fmlogin`, approve Actualic on Last.fm, click Finish linking, then use `.fmindex on`.
- **Quarantine** accepts a mention or exact name. Use `.q status` for the private release controls, `.q release @Member` to release by mention, or `.q retention 90` to retain dated completed releases for 90 days. Retention starts off; undated legacy snapshots are kept.
- **Feed health** is available with `.ops feed` or `.scam feed`.

## Development tools

Use your configured server prefix. `.doctor` delivers setup checks by DM.
`.incidents`, `.incidentreview` and `.modreconcile` are administrator-only. `.staff configlog`
shows audited staff settings. `.library` manages private voice playlists,
favourites and optional history. `.wrapped week|month|year|all` sends an opt-in
recap by DM, with artwork, charts and a page selector. See FINAL_MAJOR_RELEASE.md for examples and requirements.

### Maintenance command inventory

| Command | Input and behaviour |
|---|---|
| `.panel` | Bot owner only. Opens in your DMs, and deletes your message if you asked in a server: servers with icons and invite links, health, updates, announcements, new server notes, read-only questions and Citrus scripts. |
| `.maintenance` | Bot owner's maintenance switch. Security scanning continues during maintenance. |
| `.lock` / `.unlock` | Recheck live permissions and reuse saved recovery information after a failed request. |
| `.unban Someone` | Accepts an exact banned username, mention or ID. Name lookup is bounded to 500 bans. |
| `.cases @member`, `.casehistory @member/3`, `.casereason @member/3 updated reason` | Accept a mention, exact member name or ID. Quote the complete reference when the name contains spaces. |
| `.rank` / `.leaderboard` | Rank ties consistently. Failed cosmetic rewards retry on later eligible activity. |
| `.play Stand by Me` | Accepts a literal song title or an explicit title and artist. |
| `.library` | Playlist saves reject name collisions and incomplete queues. Opt-in history lists tracks you queued that started playing. |

Use your server’s prefix in place of `.` if it has been customised.

### Doctor and moderation replies

Run `.doctor` with Manage Server. The DM opens with an overall status, backup age and the last successful database integrity check seen by Doctor. Use **Refresh** to update the report and **Detailed diagnostics** for per-check explanations. Service probes are shared across reports and can be up to a minute old. The controls expire after five minutes.

Run `.permissiondoctor` (also `.permdoctor` or `.permscan`) with Administrator for a private scan of risky permissions. It checks @everyone, Administrator roles, bots with Administrator, unused powerful roles, roles above Actualic, anti-nuke exemptions, risky channel overrides and Discord's safety settings. Each finding says how to fix it. Nothing is changed. Server owners can also run it from the dashboard's Permission doctor page.

Default moderation receipts include the action, member, case number and duration when applicable. To show more, enable Custom Responses in Modules and run `.response mute fields all` or choose individual fields. The styles are `text`, `embed`, `title`, `footer`, `image`, `colour`, `fields`, `emoji`, `reaction`, and `dm` for the message the member gets (`dm off` sends none). Use `.response mute reset` to restore the compact default. Use the server’s configured prefix in place of `.`.

### Reliability and integration alerts

- `.newyear` returns immediately. The latest countdown per channel is edited at midnight UTC, including after a restart. Transient errors retry for up to one day.
- `.cases @member` shows eight recent cases. Follow the older-page command in the footer.
- `.protection integrations` shows integration alert settings. Use `.protection integrations webhooks on` or `.protection integrations bots on` after configuring a private alert channel. The existing staff exemptions apply. These switches send alerts only and are off by default.
- `.panel` shows when it was last checked. Use **Refresh** to update it after another console or panel changes something. Its Query page only reads (`servers where members > 50 sort members`), and its Citrus page runs Lua in the Citrus sandbox. Both see plain copies of the bot's numbers, never saved data or tokens.

### SoundCloud, saved messages and profile privacy

- `.play TITLE by ARTIST` searches SoundCloud. Legacy non-SoundCloud recordings remain saved but are skipped when loading a mixed playlist. Last.fm service links still open externally.
- `.eq` opens the equaliser: 15 bands from 25 Hz to 16 kHz, 32 presets, and buttons to turn each part up or down. `.eq rock` uses a preset, `.eq bass 4` or `.eq 100 -3` sets part of it from -12 to 12, `.eq save <name>` keeps it for the server (up to 10) and `.eq delete <name>` removes it. `.eq presets` lists them all. The website's player has the same presets and sliders. It lasts until Actualic leaves the voice channel.
- `.musicfilter bass` uses a preset too. `.musicfilter flat` goes back to normal. The normal music voice-channel and DJ permissions apply.
- With channel recovery enabled, an administrator can use `.recovermessages configure #channel DAYS` for 1–7 days or 0 to disable and purge. The limit is 20 channels per server and 100 selected messages per channel. Members reply to their own text with `.recovermessages save`; Actualic keeps up to 1,500 characters and no attachments. A valid completed channel restoration and current read permissions are required to DM an author their copies. Edits and individual or bulk deletes observed by the bot invalidate copies. Only channel deletions observed during the same uninterrupted gateway connection qualify. Older unconfirmed copies expire without being disclosed. `.recovermessages forget` clears the caller’s copies for the current server.
- `.mydata`, `.privacy` or `/mydata` sends a private summary of what's stored about you. Used in a server, its menu also lets you keep your messages out of chat backup, turn saved messages on or off, and delete your listening history. Turning saved messages on never undoes a chat backup opt-out. `.forgetprofile DELETE` includes both kinds of message copies, and keeps chat backup opt-outs. Backups have separate retention.
- `.protection integrations contain on` adds enabled bot-add and webhook events to the existing anti-nuke burst policy. Configure the private alert channel, integration alerts and anti-nuke quarantine first. Existing exemptions apply. Actualic quarantines the responsible actor after the configured threshold. It leaves the new integration in place for staff review.
- `.protection integrations guard on` contains new bots and webhooks straight away when a member who isn't exempt adds them: the bot is quarantined (its own role's permissions are cleared and come back on release) and the webhook is deleted. While anti-nuke is set to quarantine, the member who added it is quarantined too. Off by default; needs Administrator and an alert channel. Exempt trusted bots that create their own webhooks.

### Activity, recovery and playback controls

- `.setup` shows feature readiness and recommends manual approval for recovery. `.protection status` opens the protection overview.
- `.recovermessages status` sends your recoverable copies and their locations privately. Administrators also see channel policies and storage totals. **Save for channel recovery** is available in the message context menu. It uses the same author, channel, retention, and deletion checks as the reply command. Saved text is kept in full within Discord's message limit. Older snapshots that were already truncated cannot be reconstructed.
- Saved messages carry retention settings forward to an eligible replacement channel. Old policies retire after seven days. `.recovermessages read OLD_CHANNEL_ID` returns all eligible copies within the per-channel limit.
- `.serveractivity` shows 7-, 30-, and 90-day activity totals. Counts cover qualifying XP awards since tracking started. The dashboard uses the same data. No message content is used for activity analytics.
- `/mydata` sends private export and privacy controls. The export contains profile metadata and your music library and history. Last.fm authorisation credentials are excluded. Recovered message content uses the channel-authorisation workflow.
- `.library` offers a private playlist chooser. Rename with `.library rename "old name" new name` and remove a track with `.library remove 3 playlist name`.
- Now-playing controls are shared with eligible listeners in the bot’s voice channel. DJ policy still applies. Larger queues have pages. `.cases @member 999999 mute` filters results by action or severity and preserves the filter on older pages.
- `.security raid contain 8 30` requires explicit administrator setup. When a burst crosses the threshold, Actualic can quarantine only the triggering account if it is less than one day old and passes existing exemptions and hierarchy checks. The response is limited to one containment per server per minute or configured window, whichever is longer.

### Inherited recovery and interactive games

Recovery uses the channel override first, then category, then server default. Set `.recovermessages server 3`, `.recovermessages category "Category name" 3` or `.recovermessages configure #channel 3`. Set a channel or category to 0 to exclude it or -1 to inherit. An explicit channel exclusion clears existing copies for that channel. Scope settings control future capture. Shortening scope retention can also shorten earlier copies. Each server can retain up to 2,000 unexpired copies or 4 MiB of text, whichever comes first. The per-channel limit remains 100. Automatic saving skips command messages, requires each member to opt in with `.recovermessages auto on`, and is best-effort under load. `auto off` revokes consent and erases that member’s copies in the server. `.recovermessages read` inside a restored channel automatically finds the source. `.recovermessages status` can DM a private channel picker for eligible copies.

Games include `wouldyourather`, `riddle`, `quiz`, `musicguess`, `scramble`, `higherlower`, `hangman`, `rps @member`, `tictactoe @member` and `connectfour @member`. Multiplayer requires the invited member to accept. Eight Ball and trivia keep their existing commands.

The music games use your own Last.fm. `.jumble` mixes up the letters of an artist you've played: type the name in chat within 25 seconds. `.pixel` hides one of your album covers, and each hint makes it sharper. Both start with three hints and have up to eight more. Anyone in the channel can answer, small typing mistakes are fine, and whoever started it can give up or play again. `.fmhigherlower` asks whether you've played an artist more or less than the last one. `.gamestats` shows wins, streaks and fastest answers, and who leads the server.

`.gameboy` opens a handheld console with Snake, Blocks, 2048, Star Raid and Mines. Each press is one turn, so nothing moves until you do. `.calculator` opens a calculator with buttons, and `.calculator (12 + 8) * 3` starts with a sum. Both belong to whoever opened them and stop after 10 minutes without a press.

Ordinary guild message text, including custom-prefix commands and opt-in automatic recovery, requires Discord Message Content access. Keep the intent enabled in the Developer Portal and obtain review when Discord requires it. Slash commands and text from the selected message in a message context menu are exceptions. Manual recovery still revalidates eligibility and message existence. See https://docs.discord.com/developers/events/gateway#message-content-intent.

### Recovery panel and word filter

`.recovermessages` opens a private panel. It shows personal saving and retrieval to everyone, with availability, default retention and channel/category overrides for administrators. Eligible channels now inherit three days of availability when there is no explicit server policy. Existing exclusions, the structural channel-recovery prerequisite and personal automatic-saving consent still apply. Use the channel/category picker to set 0 for an exclusion or -1 to inherit. Turning off personal auto-save clears that member’s saved copies in this server. Existing subcommands still work.

`.badwords` DMs administrators a private panel. Select Normal or Priority, manage phrases with the add/edit/remove/search controls, then choose matching, exemptions, exclusions and an action. The priority tier is evaluated first. Alert-only is the default, and the entire filter starts disabled. Tests never enforce actions. Alerts share the private protection log channel, and recent violations display metadata without matched text. The dashboard Moderation section can switch the filter on/off and change its log destination. Warn records a low-severity case; timeout uses the existing moderation journal and Discord role checks. Cached message edits are checked too.

### Quarantine and recovery time settings

Use `.q status` to open the private case list. Choose a member, then use **Case details** or **Confirm release**. Both rely on administrator access. New channels use short names such as `q-alex-1234`. Existing channel names remain intact.

`.recovermessages availability indefinite` keeps server-wide availability on until an administrator pauses it. Retention is separate. Set a duration such as `30s`, `5m`, `2h` or `7d` through the panel, dashboard or existing policy commands. Saved messages still expire within seven days. Existing exclusions and per-author opt-in apply, and channel restoration must be enabled for recovery. Pausing availability stops new saves and leaves existing expiry dates in place.

Timeout durations accept weeks within Discord’s 28-day limit. Use `.q retention 2w` or `.q retention indefinite` for completed quarantine history. Unsuffixed retention values still mean days. Anti-nuke and spam windows accept explicit seconds within their existing bounds.

### Configuration panels and word lists

`.badwords` posts a compact overview in the command channel. **Settings** keeps Normal/Priority actions, exemptions and exclusions together and opens privately in that same server. The panel belongs to the administrator who opened it. **Import words** accepts pasted text or one UTF-8 `.txt` file up to 32 KiB. Enter `priority: cool / normal: hello` or put each entry on its own line. Escape a literal slash as \/. The preview lists duplicates, invalid entry numbers, and the words that will be imported. **Confirm append** keeps existing entries, while **Confirm replace** replaces both word lists and requires a valid import. Other filter settings are preserved. **Export** downloads the list privately.

`.recovermessages` and its status subcommand post server controls in the command channel. **My saved messages** opens a private view for preferences and retrieval. Recovered message content is still sent only to its author by DM. Private channel overrides are omitted from the public summary.

### Recovery retention and word-list files

A server or category retention change only shortens copies saved under that policy. Channel overrides remain independent. Copies saved before policy tracking retain their existing expiry because their original policy cannot be verified. Auto-save is per server. Turning it off also erases your saved copies from that server.

In word-list files, use `\/` for a literal slash and `\` for a literal backslash. Export escapes both characters so a list can be imported again. The timeout action accepts a duration such as `timeout 5m`.

### Nicknames and emergency protection

- `.nick @member New nickname` changes a nickname. `.nick @member reset` clears it. The full command is `.nickname`. Manage Nicknames, role hierarchy and the delegated nickname scope apply.
- `.panic [reason]` (or `.lockdown`) hides every channel except from administrators and your staff roles, and makes a read-only **#lockdown** channel saying why and who started it. It shows what will change first. Select **Activate panic** to confirm or **Cancel** to close it. The active panel offers **Deactivate panic**. `.panic status` checks progress. `.panic off` restores settings and retries incomplete restoration.
- `.panic set hide off` leaves channels visible, and `.panic set lock on` then makes the public ones read-only instead. `.panic set hide on`, `.panic set invites on`, `.panic set raid on`, `.panic set slow 30s`, and `.panic set duration 15m` configure the preview. Use `off` for manual expiration. Automatic expiry accepts 1s–23h. Slowmode accepts 1s–120s or off.
- `.panic exempt add #channel` and `.panic exempt remove #channel` manage exclusions. Hiding skips the protection alert channel. Locking also skips private channels, the control channel and existing explicit nonstaff posting grants. It honours staff roles configured in Protection. Locking changes up to 25 text channels; hiding has no limit. Anyone already in a voice channel stays connected.
- Panic requires an administrator and Actualic's Administrator permission. Invite pauses have a native Discord expiry. Raid protection uses alert mode for an otherwise disabled raid configuration and requires a private alert destination. The dashboard displays panic status.

### Development preview

- `.remind 2h take the pizza out` reminds you in the same channel, or in your DMs if you can't see it any more. `.remind` lists yours and `.remind remove 1` removes one. The words are deleted once the reminder is sent.
- `.poll 30m | Lunch? | Pasta | Pizza` creates a persistent poll. Duration is optional and ranges from 1 minute to 7 days. The creator can close it early.
- `.permissions [member] [channel]` explains effective text-channel permissions. Use it with no arguments to inspect yourself in the current channel.
- `.stats` draws the server's activity over 7 or 30 days, against the time before. `.stats member @Alex`, `.stats channel #general`, `.stats compare @Alex @Sam` and `.stats leaderboard` do the same for people and channels. XP needs Levels; message, join and voice counts need `.insights on`. Channels you can't see aren't shown.
- `.serverwrapped` shows monthly Levels statistics. The owner can opt in to aggregate public-channel and approximate voice statistics with `.insights on`. `.insights off` clears them.
- `.passport [member]` shows the userinfo profile. `.passportmusic Artist | Album` opts in to showing favourites, and `.passportmusic off` hides them. Operators can manage custom badges in the VPS console.
- A server manager opens a server mixtape using `.mixtape open`. Members in Actualic’s voice channel can use `.mixtape add` to save the current SoundCloud track. View the list with `.mixtape` and queue it with `.mixtape play`, subject to the usual DJ permissions.
- `.fairqueue on` makes people take turns in the queue, so one person can't fill it. Everyone's own songs keep their order. It needs Manage Server.
- `.sleeptimer 30m` fades the music out and leaves. `.sleeptimer` shows when, and `.sleeptimer off` stops it. It follows the DJ role.
- `.intro Song by Artist at 1:05` plays 8 seconds of that song when you join voice. Staff turn intros on with `.intro server on`. An intro never interrupts music, plays at most once every 5 minutes for each person, and Actualic leaves afterwards. `.intro off` removes yours.
- The dashboard includes a read-only player, Studio previews and test delivery, Timeline, Insights, Passport and Sandbox. Studio welcome and goodbye messages use the existing module toggles. Timeline shows only records the signed-in member may read.
- Use `.fmshare on` to accept `.fmcompare @member` requests. Use `.mixtape suggest` for artists shared by at least two current voice members who published a favourite on Passport. `.mixtape recap` shares the saved track list.

## Start in a new server

1. Use Discord's server-install flow for Actualic, then run `.setup` with **Manage Server**. Replace `.` in these examples if the server uses a different prefix.
2. Begin with View Channel, Send Messages, Embed Links and Read Message History where you want commands. Enable the **bot** and **applications.commands** scopes. Give Connect and Speak only in voice channels where you want music.
3. Grant moderation permissions only for the tools you intend to use. Timeouts require Moderate Members, bans require Ban Members, and managed roles require Manage Roles. Place the bot's role above the roles it needs to manage. Channel and category overrides can change access.
4. Pick a private staff log channel before enabling security. Start with alerts-only. Actualic currently requires Administrator for panic; leave that feature off if you want to keep a least-privilege bot role.
5. Run `.doctor` for a private report and `.permissions` to inspect effective channel permissions. Test with an ordinary member as well as an administrator.

See [Privacy & support](https://actualic.net/privacy) for data controls and reporting. Setup, recovery and enforcement settings vary by server.

## Entertainment and protection update

- `.randomwiki` opens a random English Wikipedia entry. If the API is unavailable, the card links to Wikipedia's random page.
- `.bible John 3:16-18` looks up up to seven consecutive verses in the World English Bible. `.quran 2:255` looks up one ayah in Pickthall's English translation. Both include attribution.
- `.memory` opens a six-pair game. `.hangman`, `.quiz`, `.riddle`, `.scramble`, `.wouldyourather` and `.musicguess` use larger offline pools and have replay controls. Try `.coinflip`, `.fact`, and `.dog` for shorter games and lookups.
- `.afk [reason]` marks you away in the current server. It clears on your next regular message, after 24 hours, or on restart. The reason is visible to members who mention you.
- Development protection tools: `.protection watch escalation on` and `.protection watch longwindow on` alert privately. Sustained monitoring counts 12 qualifying actions in one hour per actor since startup and attributes verified Actualic cases to the requesting moderator. `.protection quarantinecheck @member` reads current server channel access. It excludes threads and makes no changes.
- Development owners can use `.protection approval on` to require a second moderator for recorded bans and kicks, and `.protection protected add @member` to reserve recorded ban, kick, timeout and quarantine decisions for the owner. Both apply to Actualic actions. Direct Discord moderation is controlled by Discord itself. Approval requests expire after 90 seconds or a restart.

## Economy

Pretend money, separate in every server. It never involves real money. `.modules economy off` turns it off.

- `.economy` shows what you have and what's ready, with buttons. `.claim` takes every reward that's waiting (`.daily`, `.weekly`, `.monthly`).
- Earn: `.work` (`.job` lists better jobs, which open up as you work), `.fish` and `.dig` once you've bought the tool. `.market` prices change every day.
- Risk: `.crime` offers three bad ideas with their odds. `.rob @Alex` takes from their wallet, never the bank. `.heist` is for two to eight people. `.gamble 500` and `.slots 200` take up to 10,000 a go and lose a little on average.
- Spend: `.shop` has five sections (tools, boosts and boxes, staying safe, pets and showing off). Better tools make fishing, digging, work and crime pay more. Use `.buy`, `.sell all`, `.use coffee`, `.inventory`. `.pay @Alex 500` sends up to 25,000 a day.
- See: `.balance`, `.wealth`, `.milestones` and `.rich`. Games and level-ups pay a little to people who already have an account.
- `.economy peace on` stops anyone robbing you, and you can't rob them.
- Administrators: `.economy currency 🍪`, `.economy robbing off`, `.economy gambling off`, `.economy role @Sparkly 5000` (cosmetic roles only), `.economy give`, `take` and `reset`.
- Server owner: `.economy set @Alex 5000 bank`, `.economy item @Alex coffee 3`, `.economy payall 1000`, `.economy cooldown work 10m` (for everyone, or `default`), `.economy wait @Alex crime 2h`, and `.economy ready @Alex` or `.economy ready everyone work` to remove cooldowns.

## File checks

- Attach a file, or reply to one, with `.virustotal`. It shows which antiviruses flagged it and a trust score that listens most to the big names. Many small engines against none of the big ones is a **Tricky one**.
- Only the file's fingerprint is sent. If VirusTotal hasn't seen the file, whoever posted it or a moderator can choose to upload it, which lets other people there see it.
- **Report to Actualic** blocks a file straight away only if five big names flagged it. Otherwise the person who runs the bot decides (`.virustotal reports`, `.virustotal unblock <sha256>`).
- `.virustotal block delete` or `quarantine` (server owner, off by default) removes blocked files when they're posted. Administrators and exempt members are left alone, and staff are told.
- `.ask <question>` (off by default, `.modules ask on`) chats with an AI that has Actualic's personality. Starting a message with a mention of Actualic does the same, and replying to your own answer carries on. It gets things wrong, can't run commands, and forgets chats after 30 minutes.
- `.call` (off by default, `.modules calls on`) rings another server and passes messages between the two channels. `.call next` finds someone else, `.hangup` ends it and `.call report` tells your staff. Nothing said is saved, and neither side is told which server the other is. Admins pick the one channel it works in with `.call channel #phone`, and have `.call block <word or link>`, `.call unblock`, `.call links on`, `.call avoid` and `.call settings`.

## Message effects, staff activity and Who Knows

- Use `.uwuify`, `.brainrot`, `.mock`, `.quote`, or `.achievement` with supplied text or a reply. Quoted messages carry an attribution and jump link. Transforms suppress mentions and leave the original intact.
- Use `.deepfry`, `.pixelate`, `.invert` or `.caption your text` on a GIF, PNG, JPEG or WebP. Attach it, or reply to a message with one: an attachment, a forwarded message, a linked picture or a GIF from Discord's GIF picker. `.uncaption` crops a plain caption bar off the top or bottom. GIFs keep moving. The limits are 8 MiB and 300 frames, and large GIFs are made smaller. `.blur` takes a strength from 1 to 10, `.gif` turns a picture into a GIF you can favourite, and `.removebackground` cuts the background out. Reply to a message with `.quote` to make a quote picture. `.quotesettings colour light right` changes how yours look, and `.quotesettings reset` goes back to the usual style. **Apps → Quote message** makes one only you can see.
- More picture commands: `.magik`, `.fisheye`, `.swirl`, `.billboard`, `.motherboard` (or `.circuitboard`), `.spin`, `.rainbow`, `.neon`, `.speechbubble` (or `.bubble`), `.grayscale` and `.blur`. They take a picture the same way, or a member, such as `.magik @Alex` for their avatar. `.motivate Teamwork | We all break it together` makes a poster. `.billboard` is a moving GIF of a drive through a city. Long GIFs use fewer frames. Everything is drawn by the bot and no picture is sent to another service. `.magik` needs `numpy`, which is in `config/requirements-image.txt`.
- Staff activity continues through `.staff leaderboard`. Old shift records remain governed by their original expiry and no longer appear in staff records or statistics.
- Who Knows puts names and indexed play counts first. The footer identifies scope, opt-in coverage and incomplete imports.

## Citrus scripts (self-hosted bots)

- Citrus lets the owner of a self-hosted Actualic add commands written in Lua. It's off unless `ACTUALIC_CITRUS_SCRIPTS` names a folder of `.lua` files, and it needs `config/requirements-citrus.txt`. [citrus/GUIDE.md](citrus/GUIDE.md) covers writing scripts.
- `.citrus` lists the script commands, and `.citrus NAME` runs one, such as `.citrus toss`. New and changed scripts load by themselves within a few seconds. The bot's owner also sees scripts that failed to load. `.citrus reload` (owner only) loads the folder straight away.
- Scripts run in a sandbox with no files, network or Python, under time and memory limits. What they save is kept per server and per person, and `.forgetprofile` deletes the personal part.

## Development applications and monitoring

- An administrator can use `/applications configure` or `.applications configure Why join? | What would you improve?` to open a form with up to five questions. Configure the form from the Applications page on the development dashboard. Enter `off` to close it.
- `/applications apply` opens a private form. `/applications status` checks the latest result. Administrators can use `/applications inbox` and `/applications review` to review applications privately, accept or deny them, and store a reviewer note. Answers expire within 30 days and are removed on profile deletion. Review decisions are human-only.
- `.protection watch server_changes on` opts in to private alerts for material guild settings changes and repeated voice moves or disconnects. The alert identifies the actor using Discord audit evidence. No voice transport or network traffic is monitored.
- `.scam feed` explains the host opt-in, per-server scanning state, and feed freshness.
## Error replies

If a command is typed wrongly, or a permission is missing, the reply says what happened, what to do and shows an example. There's no code to look up.

If something breaks, the reply ends with a reference, such as `ACT-MUSIC-02`, and a longer number. Include both when you report it. Leave out personal data.

| Ending | Meaning |
| --- | --- |
| -01 | Something Actualic relies on, such as Last.fm or music playback, didn't answer. |
| -02 | Discord didn't finish the request. |
| -03 | Actualic couldn't finish the command. |
| -04 | Actualic couldn't save the change. |

The middle says which part of Actualic it came from:

| Middle | Part | Commands |
| --- | --- | --- |
| MUSIC | Music | `play`, `music`, `disconnect`, `queue`, `library`, `join`, `skip`, `pause`, `resume`, `volume`, `filter` |
| LISTEN | Last.fm | `fm`, `wk`, `wkt`, `wka`, `gwk`, `gwkt`, `gwka`, `artist`, `album`, `milestone` |
| STAFF | Staff tools | `staff`, `applications`, `modmail` |
| SEC | Protection | `security`, `protection`, `antinuke`, `automod`, `badwords`, `scam`, `wl`, `modules`, `permissiondoctor`, `permscan` |
| REC | Recovery and chat backup | `recovermessages`, `recoverchannel`, `chatbackup` |
| SETUP | Automatic setup | `autosetup`, `setup` |
| MOD | Moderation | `ban`, `unban`, `kick`, `mute`, `unmute`, `warn`, `quarantine`, `case`, `cases`, `role`, `nickname`, `purge` |
| TICKET | Tickets | `ticket`, `ticketpanel`, `tickets` |
| VOICE | Voice rooms | `voice`, `voiceroom` |
| OPS | The bot owner's tools | `panel`, `doctor`, `maintenance` |
| CMD | Anything else | Every other command, and most buttons |

The longer number belongs to that one failure. It isn't anyone's ID, so it's safe to share. To find it, open the control centre, press `L`, then `2`, then `/`, and paste the number.

## Protection, roles and Fortnite

- Open `.security setup` or select **Guided setup** on `.antinuke`. Choose a private staff channel and preview alerts, reviewed deletion recovery, and role exemptions. Existing enforcement stays enabled.
- Administrators can use `.modules` and `.eventlog`. The prefix and response modules remain server-owner controls. Run `.eventlog #staff-log` for all supported events, or list the events to replace that selection. Logs that `.autosetup` put in channels of their own stay there while you choose the same main channel. Choosing a different one brings them all together in it.
- `.role add @Member @Events` and `.role remove @Member "Game Nights"` accept mentions, quoted exact names and IDs. Delegated staff need Manage Roles and the `mod_roles` grant when moderation delegation is enabled. Use Discord for powerful roles.
- `.staff strike`, `.staff suspension` and `.staff termination` record the outcome in private staff history. Staff carry out any Discord role changes separately.
- `.fortnite map`, `.fortnite drop`, `.fortnite shop`, `.fortnite skin Peely` and `.fortnite news` use community Fortnite-API data. `.fortnite stats Epic Name` queries public lifetime Battle Royale stats when the operator provides `ACTUALIC_FORTNITE_API_KEY`.

## Permission fixes, music and server tools

- `.permissiondoctor` now has a **Fix problems** button. It lists what Actualic will change and what it can't, with the reason, and you choose which changes to make. After you confirm, it rechecks your permissions and shows what changed. It can remove powerful permissions from @everyone and from roles nobody has, clear risky channel overrides, raise the verification level, turn on the image filter and, for the server owner, remove anti-nuke exemptions from powerful roles. The dashboard's Permission doctor page has the same review.
- `.discover [week|month|year|all]` (also `.fmdiscover`) suggests artists you haven't played yet, based on Last.fm's similar artists for your top artists.
- `.milestonealerts on` opts you in to announcements such as 1,000 plays of an artist or 10,000 scrobbles in that server. Someone with Manage Server picks the channel with `.milestonealerts channel #channel`. Milestones passed before you opt in aren't announced.
- `.emoji add name link`, `.emoji copy :emoji: :emoji:`, `.emoji bulk link link …` (up to 20), `.emoji rename` and `.emoji remove` need Manage Expressions. Links can be Discord images or emoji.gg images: on emoji.gg, right-click the emoji image and copy its link.
- Members verify at verify.actualic.net (development only for now). Set it up with `.verification server`, or `.verification` and **Set up verification**. Then **Verify message** changes the wording, colour, picture and button. `.verification embed` opens the same editor with a preview, and `.verification panel #verify` posts the message straight away. Servers that already had verification keep their role, channels and minimum age. Members press the button, or use `.verify`, for a private link that works once for 10 minutes. They pass a Cloudflare Turnstile check and sign in with Discord (Actualic only sees who they are). Accounts that match the server's review rules wait for a moderator instead of getting the role. Choose them with `.verification review young spammer rejoin default_avatar raid`, or `none`. Moderators approve or deny from the card in the staff channel or the dashboard's **Verification reviews** tab. Actualic doesn't store IP addresses or track devices. `.verification method command` goes back to checking account age only.
- `.verification server` (server owner) locks the whole server behind verification. Pick an Unverified role, a Verified role and a verify channel, or leave them empty and Actualic makes them. It shows how many channels will change before anything happens. Unverified is then denied every channel and category except the verify channel, and Verified can see every channel @everyone can. Private and staff channels are never opened. New members get Unverified when they join, new channels are hidden from it too, and anyone who joined while Actualic was offline is caught up. Members already in the server keep their access.
- `.verify` checks account age first, then shows the Verify button for verify.actualic.net. When they finish there, Unverified comes off and Verified goes on. Where the website isn't connected, account age is the only check, and the button works the same way.
- `.verification undo` puts every channel permission back and turns verification off. Anything you changed yourself since is left alone. `.verification unverified @Unverified` uses the role without changing any channels, and `off` stops it. All three are owner-only.
- Verification can give more roles than the verified role, such as Member: `.verification extra @Member` (up to five, nothing powerful or staff). `.verification lobby #verify` hides the verify channel from people once they're verified. Posting the website panel does this for the server owner automatically. Both are owner-only.
- `.autorole add @role` gives a role to people when they join (Manage Server and Manage Roles, up to five roles). Roles with powerful permissions are refused. Members waiting on Discord's membership screening get the role once they've agreed to the rules, bots are skipped, and nothing is given while panic mode is on.

