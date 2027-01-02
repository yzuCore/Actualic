# Every command

All 606 commands and subcommands. The prefix is `.` until a server changes it, and most also work with `/`.

`<this>` is needed and `[this]` is optional. The last column is the Discord permission you need. Blank means anyone can use it, unless a server has limited it with `.access`.

You can also search them [on the website](https://actualic.net/commands), or read the [command guide](COMMAND_GUIDE.md) for how things work together.

- [Music](#music)
- [Last.fm](#lastfm)
- [Moderation](#moderation)
- [Staff & safety](#staff--safety)
- [Community](#community)
- [Server tools](#server-tools)
- [Economy](#economy)
- [Fun](#fun)
- [Utilities](#utilities)
- [Right-click menus](#right-click-menus)

## Music

| Command | What it does | Needs |
| --- | --- | --- |
| `.applemusic` | Send an Apple Music link to the song you're playing. |  |
| `.clearqueue` | Empty the queue. The song playing now carries on.<br>Also `.cq` |  |
| `.disconnect` | Stop the music and make Actualic leave voice.<br>Also `.dc`, `.leave`, `.leavevoice` |  |
| `.eq [query]` | Shape the sound with 15 bands and lots of presets. eq bass 4 turns the bass up, and eq save &lt;name&gt; keeps your sound.<br>Also `.equaliser`, `.equalizer` |  |
| `.fairqueue [on\|off]` | Take turns in the queue, so one person can't fill it. Staff turn it on or off. |  |
| `.intro [song at 1:05\|off]` | Choose a song that plays for 8 seconds when you join voice: .intro Song by Artist at 1:05. Staff turn it on with .intro server on. |  |
| `.join` | Bring Actualic into your voice channel.<br>Also `.connect`, `.joinvoice` |  |
| `.library` | See your saved playlists, favourite songs and what you've played. |  |
| `.library delete <name>` | Delete one of your playlists, or use favourites to clear your favourites. |  |
| `.library favourite` | Add the song playing now to your favourites. Only you can see them. |  |
| `.library history [mode=status]` | See what you've played. Turn history on, or off to delete it. |  |
| `.library play <name>` | Add one of your playlists or your favourites to the queue. |  |
| `.library remove <position> <name>` | Remove one song from your playlist, by its number. |  |
| `.library rename <name> <new_name>` | Rename one of your playlists. Put names with spaces in quotes. |  |
| `.library save <name>` | Save the current song and queue as a playlist. |  |
| `.listening` | See how long you've listened, your top artist and genre, and when you listen most. Uses stats.fm.<br>Also `.listeningtime` |  |
| `.loop [query]` | Loop the current song (track), the whole queue (queue), or nothing (off). |  |
| `.lyrics [text]` | Follow the words of what you're playing. Connect stats.fm to keep time. Add a few words to find that line, or name a song. |  |
| `.mixtape [action=show] [position=0]` | A shared playlist for the server. Use open, add, play, close, remove or reset. |  |
| `.movequeue [query]` | Move a song in the queue: .movequeue 3 1 moves song 3 to the front. |  |
| `.music [action] [song title by artist]` | Play music in voice. Shortcuts like .play and .queue do the same. |  |
| `.musicdj [role]` | Choose a DJ role for music controls. Leave the role out to remove the limit. | Server owner |
| `.musicfilter [query]` | Use a sound preset, such as bass or rock. flat is normal. |  |
| `.nowplaying [query]` | See the song playing now, with buttons to pause, skip and loop. Add lyrics to follow the words.<br>Also `.np` |  |
| `.pause` | Pause the music. Use .resume to carry on. |  |
| `.play <song title> [by artist]` | Play a song: title by artist, or a link to it. It joins the queue if one is playing.<br>Also `.p` |  |
| `.playalbum <album> [by artist] [shuffle]` | Play a whole album in order. Add shuffle at the end to mix it up.<br>Also `.pa` |  |
| `.playartist <artist> [most popular\|least popular\|shuffle]` | Play an artist's 50 biggest songs, most popular first. Add least popular or shuffle to change that.<br>Also `.discography` |  |
| `.queue [query]` | See which songs are next, or search the queue: .queue song name.<br>Also `.qmusic` |  |
| `.radio [choice] [name]` | Music picked from your Last.fm that never runs out. Use favourites, new, group, lyrics, save, never or off. |  |
| `.remove [query]` | Take a song out of the queue, by its number. |  |
| `.resume` | Carry on playing after a pause. |  |
| `.seek [query]` | Jump to a time in the song, such as 1:30. |  |
| `.shuffle` | Play the queue in a random order, or go back to normal. |  |
| `.skip` | Skip to the next song.<br>Also `.next` |  |
| `.sleeptimer [time\|off]` | Fade the music out and leave after a while: .sleeptimer 30m. Use off to stop it. |  |
| `.spotify` | Send a Spotify link to the song you're playing. |  |
| `.statsfm` | Connect stats.fm, so lyrics keep time and .listening works.<br>Also `.stats.fm` |  |
| `.volume [query]` | Set the volume, from 0 to 100.<br>Also `.vol` |  |
| `.voteskip [setting] [value]` | Vote to skip this song. Staff can set the votes needed: .voteskip quorum 25-100 (percent).<br>Also `.vs` |  |

## Last.fm

| Command | What it does | Needs |
| --- | --- | --- |
| `.artist [artist]` | See an artist's top albums and tracks, and how often you've played them.<br>Also `.fmartist` |  |
| `.artistmilestone [artist]` | See your total plays of an artist, and when you first and last listened. |  |
| `.crowns [member]` | See the crowns a member holds in this server.<br>Also `.crown` |  |
| `.crowns history [search]` | Recent crown changes in this server, optionally for one artist, album or track. |  |
| `.crowns minimum <plays>` | Set how many plays a new crown needs (5 to 10,000).<br>Also `.crowns threshold` | Manage Server |
| `.crowns off` | Turn crowns off. Existing crowns are kept for when they're turned back on. | Manage Server |
| `.crowns on` | Turn crowns on in this server. | Manage Server |
| `.crowns top` | The members holding the most crowns in this server.<br>Also `.crowns lb`, `.crowns leaderboard` |  |
| `.discover [period]` | Find artists you haven't played yet: .discover [week\|month\|year\|all]<br>Also `.fmdiscover` |  |
| `.discoveries` | See artists you've recently played for the first time. |  |
| `.discoverydate [artist]` | See when you first played an artist.<br>Also `.dd` |  |
| `.fm` | Show the song you're listening to, and how often you've played it. |  |
| `.fmalbum [artist \| album]` | Look up an album: .fmalbum artist \| album. Leave it blank for the last one you played.<br>Also `.album` |  |
| `.fmcollage [album\|artist] [period] [2\|3] [labelled\|art]` | Make a picture grid of your top albums or artists. Example: .fmcollage album month 3 art |  |
| `.fmcolour` | Check whether your Last.fm cards use the artwork's colour or your own. |  |
| `.fmcompare <Last.fm username> [period]` | Compare your music taste with a Last.fm username, or a member who allows it. |  |
| `.fmindex <on\|off\|sync\|status>` | Let Actualic save your listening history for charts and milestones: .fmindex on\|off\|sync\|status |  |
| `.fmlogin` | Connect your Last.fm account privately, so you can love and unlove tracks. |  |
| `.fmlogout` | Disconnect Last.fm sign-in. Your username and settings stay. |  |
| `.fmprofile [bio text]` | See your Last.fm profile: totals, top artists and songs, and loved songs. Add a bio with .fmprofile bio [text]<br>Also `.fmp`, `.lastfmprofile` |  |
| `.fmreport [period=week]` | See how much you've listened: day, week, month, year or lifetime. |  |
| `.fmroast` | Get roasted for what you listened to last week. |  |
| `.fmsettings [option] [value]` | Change how your Last.fm cards look: .fmsettings [option] [value]<br>Also `.fmmode` |  |
| `.fmshare [mode=status]` | Choose whether others can compare their taste with yours by mentioning you: on, off or status. |  |
| `.globalartist [artist]` | See an artist's total plays from everyone on Last.fm: .globalartist [artist] |  |
| `.gwk [query]` | See who's played an artist most across every server. Counts members who turned on .fmindex. |  |
| `.gwka [query]` | See who's played an album most across every server. Counts members who turned on .fmindex. Example: .gwka artist \| album |  |
| `.gwkt [query]` | See who's played a track most across every server. Counts members who turned on .fmindex. Example: .gwkt artist \| track |  |
| `.lastlistened [artist]` | See when you last played an artist. |  |
| `.love [query]` | Love a track on Last.fm: .love [artist \| track]. Leave it blank for your latest.<br>Also `.heart` |  |
| `.loved [username]` | Your 10 latest loved tracks: .loved [Last.fm username] |  |
| `.milestone [number]` | See listening milestones you've reached. |  |
| `.milestonealerts` | Choose whether this server hears about it when you reach a listening milestone.<br>Also `.fmmilestones` |  |
| `.milestonealerts channel [channel]` | Choose where milestones are announced, or leave it out to turn announcements off. | Manage Server |
| `.milestonealerts off` | Stop announcing your milestones in this server. |  |
| `.milestonealerts on` | Announce your milestones in this server. |  |
| `.onthisday` | See what you were listening to on this date in earlier years.<br>Also `.fmonthisday`, `.otd` |  |
| `.outofsync` | Refresh your latest track if the one shown looks wrong or old.<br>Also `.fmrefresh` |  |
| `.receipt [period]` | Print your top songs as a receipt: week, month, quarter, 6months, year or lifetime.<br>Also `.fmreceipt` |  |
| `.recent [username]` | See the last 10 tracks you played: .recent [Last.fm username] |  |
| `.setfm <lastfm_username>` | Link your Last.fm account through Last.fm. |  |
| `.shazam [link]` | Identify a song from a link, attachment or replied-to message. |  |
| `.tastebattle <member>` | Put your top artists against someone else's and let the server vote: .tastebattle @member |  |
| `.topalbums [period=7day] [username]` | See your most played albums: .topalbums [7day/1month/3month/6month/12month/overall] [username]<br>Also `.talbums` |  |
| `.topartists [period=7day] [username]` | See your most played artists: .topartists [7day/1month/3month/6month/12month/overall] [username]<br>Also `.ta` |  |
| `.toptracks [period=7day] [username]` | See your most played tracks: .toptracks [7day/1month/3month/6month/12month/overall] [username]<br>Also `.tt` |  |
| `.track [query]` | Look up a track: .track [artist \| track] |  |
| `.unlove [query]` | Unlove a track on Last.fm: .unlove [artist \| track] |  |
| `.verifyfm` | Prove a Last.fm account is yours by approving Actualic on Last.fm. |  |
| `.weeklyartists [query]` | See your top artists this week: .weeklyartists [artist] [\| Last.fm username] |  |
| `.whosong [choice]` | Guess whose song it is, or use join and leave to choose whether yours can come up: .whosong [join\|leave]<br>Also `.whosesong` |  |
| `.wk [query]` | See who's played an artist most in this server. Counts members who turned on .fmindex. |  |
| `.wka [query]` | See who's played an album most here. Counts members who turned on .fmindex. Example: .wka artist \| album |  |
| `.wkt [query]` | See who's played a track most here. Counts members who turned on .fmindex. Example: .wkt artist \| track |  |
| `.wrapped [period=week]` | Get a private recap of your listening: week, month, year or all time. |  |

## Moderation

| Command | What it does | Needs |
| --- | --- | --- |
| `.antinuke [status\|off\|alerts\|quarantine]` | Stop someone wrecking the server. Press Set up everything to turn on every protection, or choose off, alerts, quarantine, light, medium or harsh. | Server owner |
| `.archivenuke` | Swap this channel for an empty copy and keep the old one where only admins see it. Asks first. | Administrator |
| `.automod [status\|off\|alerts\|delete\|timeout] [length]` | Choose what happens to repeated messages and mass mentions: off, alerts, delete, or timeout with a length such as 10m. | Server owner |
| `.autorole` | Give roles to members as soon as they join.<br>Also `.joinrole` |  |
| `.autorole add <role>` | Give a role to everyone who joins from now on. |  |
| `.autorole remove <role>` | Stop giving a role to new members. |  |
| `.badwords` | Block words you choose, and test the filter privately. | Server owner |
| `.badwords logging <channel>` | Choose the staff channel for word filter alerts. Other protection alerts use it too. | Server owner |
| `.badwords mode <state>` | Turn the word filter on or off. | Server owner |
| `.ban <member mention, ID or exact name> [reason]` | Ban a member from the server. | Ban Members |
| `.casefind <phrase>` | Search the reasons on this server's moderation cases. | Manage Messages |
| `.casehistory <reference>` | Administrators: get a case's edits by DM. Use MEMBER_ID/CASE_NUMBER. | Administrator |
| `.casereason <reference> <reason>` | Change a case's reason. Use MEMBER_ID/CASE_NUMBER. The old reason stays in the history. | Administrator |
| `.cases <user> [before] [action]` | See a member's warnings, mutes, kicks and bans. .warns @member shows only warnings.<br>Also `.warns` | Manage Messages |
| `.delete [channel]` | Delete a channel or category for good: .delete #channel, or this one if you leave it out. Asks first, and counts towards anti-nuke.<br>Also `.deletechannel` | Manage Channels |
| `.doctor` | Check that Actualic is set up properly here. You get the report by DM. | Manage Server |
| `.emoji` | Add, copy, rename and remove server emojis.<br>Also `.emote` |  |
| `.emoji add <name> [source]` | Add one emoji from a link, a custom emoji or an attached image. |  |
| `.emoji bulk [sources...]` | Add up to 20 emojis at once from custom emojis and image links. |  |
| `.emoji copy <emojis>` | Copy custom emojis from other servers by sending them in the command.<br>Also `.emoji steal` |  |
| `.emoji remove <emoji>` | Delete one of this server's emojis.<br>Also `.emoji delete` |  |
| `.emoji rename <emoji> <name>` | Rename one of this server's emojis. |  |
| `.honeypot [setup\|status\|off]` | Set a trap channel that catches spam bots. Use status, off, or .honeypot action &lt;softban\|ban\|kick\|timeout\|quarantine\|alert&gt;. | Administrator |
| `.imagescan` | Set up image checks: review channel, checked channels and threshold. | Server owner |
| `.imagescan action <action> [duration]` | What happens to a flagged image: alert, or delete it and mute, mutewarn, imute or quarantine. | Server owner |
| `.imagescan add <channel>` | Check images in a channel. With the whole server covered, this stops skipping it. | Server owner |
| `.imagescan off` | Turn image checks off. Channel choices are kept. | Server owner |
| `.imagescan on [review]` | Turn image checks on. Optionally name the private review channel. | Server owner |
| `.imagescan remove <channel>` | Stop checking images in a channel. | Server owner |
| `.imagescan reset` | Forget what staff decided about earlier images, and restart the counts. Settings stay. | Server owner |
| `.imagescan server [mode=on]` | Check every channel. Use off to go back to the ones you chose. | Server owner |
| `.imagescan test [channel]` | Beta bot only: a channel where every image is checked and sent for review. Use off to stop. | Server owner |
| `.imagescan threshold <percent> [category=nsfw]` | How sure the scanner must be before staff are told (70–99%). Add graphic to set gore separately. | Server owner |
| `.imute <member> [duration] [reason]` | Stop a member posting images and GIFs. They can still talk.<br>Also `.imagemute` | Timeout Members |
| `.incidentreview <incident_id> [decision=view] [text]` | Read one security incident by DM. Add notes and close it in a private staff channel. | Administrator |
| `.incidents [scope=all] [page=1]` | Get a private list of recent moderation and security events. | Administrator |
| `.iunmute <member> [reason=No reason provided.]` | Let a member post images and GIFs again.<br>Also `.imageunmute`, `.unimute` | Timeout Members |
| `.kick <member> [reason]` | Remove a member from the server and try to DM them why. They can rejoin. | Kick Members |
| `.massdelete <channels>` | Delete several channels for good: .massdelete #one #two #three. Asks first. Each one counts towards anti-nuke.<br>Also `.massdeletechannels` | Manage Channels |
| `.modreconcile <operation> <audit_entry>` | Finish recording a moderation action that was interrupted. Needs its reference and audit log ID. | Administrator |
| `.modstats [moderator]` | See how many moderation actions you, or another moderator, have taken here. | Timeout Members |
| `.ms [moderator]` | See how many moderation actions someone has taken here. Same as .modstats. | Timeout Members |
| `.mute <member> <duration> [reason]` | Stop a member talking for a while, such as 10m or 1h30m, and let them know.<br>Also `.timeout` | Timeout Members |
| `.mw <member> <severity>` | Warn and mute in one go: low 15m, med 25m, high 60m. Severe bans them. | Manage Messages |
| `.nickname <member> <new nickname\|reset>` | Change your nickname with .nick me NAME, or choose a member. Use reset to clear it.<br>Also `.nick` |  |
| `.nuke` | Delete this channel and make an empty copy. Its messages are lost for good. Asks first. | Administrator |
| `.panic [reason]` | Hide every channel in an emergency and post why. Shows what will change first.<br>Also `.lockdown` | Administrator |
| `.panic exempt <add\|remove> <channel>` | Leave a channel out of the lockdown, or put it back in. | Server owner |
| `.panic off` | End the lockdown and put everything back. Run it again if something didn't restore. | Administrator |
| `.panic set <hide\|lock\|invites\|raid\|slow\|duration> <value>` | Choose what a lockdown does: hide, lock, invites or raid alerts on/off, slowmode 0–120s, or how long it lasts. | Server owner |
| `.panic status` | See whether a lockdown is on and what's still to be put back. | Administrator |
| `.permissiondoctor` | Check roles and channels for risky permissions. You get the report by DM.<br>Also `.permdoctor`, `.permscan` | Administrator |
| `.protection` | Settings for anti-nuke, spam, alerts and who they skip. | Server owner |
| `.protection alerts <#channel>` | Choose the channel for protection alerts. | Server owner |
| `.protection approval [mode=status]` | Require a second moderator to approve bans and kicks through Actualic. | Server owner |
| `.protection dismiss <old_id>` | Close a saved deletion without bringing anything back. | Administrator |
| `.protection exempt <add\|remove> <@Role or @Member>` | Let a member or role skip the anti-nuke and spam rules, or stop letting them. | Server owner |
| `.protection integrations [kind=status] [mode=status]` | Get alerts about new bots and webhooks, and optionally block ones nobody approved. | Server owner |
| `.protection inviteroles [action=status] [duration=1d]` | Delete invites that hand out roles, punish the maker and quarantine who joined.<br>Also `.protection antiinviteroles` | Server owner |
| `.protection protected [mode=status] [member]` | Choose members only the server owner can moderate through Actualic. | Server owner |
| `.protection quarantinecheck <member>` | Check whether a quarantined member can still see other channels. | Administrator |
| `.protection recovery [off\|approval\|auto\|status]` | Bring back deleted channels and roles: off, approval or auto. Leave blank to see what's saved. | Server owner |
| `.protection restore <old ID>` | Bring back one deleted item, using its old ID from .protection recovery. | Administrator |
| `.protection spam <mentions> <repeats> <seconds>` | Set the spam limits: mentions (3–20), repeated messages (3–10) and seconds (3–30). | Server owner |
| `.protection staff <add\|remove> <@Role>` | Choose which roles can see quarantine rooms. Administrators always can. | Server owner |
| `.protection status` | See what's protected, the current limits and whether alerts work. | Server owner |
| `.protection threshold <actions> <seconds>` | How many bans, kicks or deletions (1–10) in 5–60 seconds set off anti-nuke. 1 reacts to any. | Server owner |
| `.protection watch [kind=status] [mode]` | Get alerts about new permissions, heavy moderation and server changes. | Server owner |
| `.purge <count> [skip 20] [@member\|bots\|links\|images]` | Delete the last 1–1,000 messages. Add skip 20 to keep the newest 20, or a member, bots, links or images.<br>Also `.clear` | Manage Messages, Read Message History |
| `.quarantine <@member> <reason>` | Cut a member or bot off from the server while you look into it: .q @member [reason]. Careful: using it again on the same member lets them out.<br>Also `.jail`, `.q` | Administrator |
| `.quarantine cleanup` | Archive or delete old quarantine channels. Channels still in use are left alone. | Administrator |
| `.quarantine release <@member, name or ID>` | Let a member out of quarantine and give their roles back. .unjail @member does the same.<br>Also `.unjail` | Administrator |
| `.quarantine retention [days\|off]` | Choose how long finished quarantine records are kept. Off keeps them for good. | Administrator |
| `.quarantine status` | See who's in quarantine. Only you see the list. | Administrator |
| `.reasons` | Saved moderation reasons for warn, kick, ban and timeout.<br>Also `.reasontemplates` |  |
| `.reasons add <name> <text>` | Save or replace a reason: .reasons add spam Spam or flooding.<br>Also `.reasons edit`, `.reasons set` | Manage Server |
| `.reasons remove <name>` | Delete a saved reason. Past cases keep the text they were given.<br>Also `.reasons delete`, `.reasons rm` | Manage Server |
| `.role [member] [selected]` | Give a member a role, or take it away if they have it. | Manage Roles |
| `.role add <member> <role>` | Give a member a role by mention, exact name or ID. |  |
| `.role create [#colour] <name>` | Make a role with no permissions. Start with a colour such as #9d3ffd if you like.<br>Also `.role make`, `.role new` | Manage Roles |
| `.role delete <roles>` | Delete one or more roles for good. Asks first. | Manage Roles |
| `.role perms <role> <allow\|remove> <permissions>` | Allow or remove permissions on a role. You can only change ones you have yourself.<br>Also `.role permissions` | Manage Roles |
| `.role remove <member> <role>` | Remove a role from a member by mention, exact name or ID. |  |
| `.role rename <role> <new name>` | Rename a role. Put its name in quotes if it has spaces. | Manage Roles |
| `.role strip <roles>` | Take every permission away from one or more roles. Asks first. | Manage Roles |
| `.security` | See how well the server is protected, and change it. | Server owner |
| `.security audit` | Check for powerful roles, channel exceptions and weak protection settings. | Server owner |
| `.security dashboard` | See which protections are on and what to do next. | Server owner |
| `.security raid [mode=status] [count] [seconds]` | Get an alert when lots of people join at once: .security raid alerts 8 30, off, or status. | Server owner |
| `.security setup` | Pick a staff channel and turn on alerts only. Shows what will change first. | Server owner |
| `.slowmode [time\|off] [channel]` | Make people wait between messages in a channel, such as 10s. Use off to stop it.<br>Also `.slow` | Manage Channels |
| `.stickyroles [on\|off]` | Give people their ordinary roles back when they leave and rejoin. Use on or off. | Manage Roles, Manage Server |
| `.temprole <member> <role> <duration>` | Give a member a role that comes off by itself, such as after 7d. | Manage Roles |
| `.timeoutlist` | See which members are timed out and when they can talk again.<br>Also `.mutelist` | Timeout Members |
| `.unban <user_id>` | Let a banned person join again. | Ban Members |
| `.unmute <member> [reason=No reason provided.]` | End a member's timeout early and let them know.<br>Also `.untimeout` | Timeout Members |
| `.warn <member> [reason]` | Give a member a warning and DM them the reason. | Manage Messages |

## Staff & safety

| Command | What it does | Needs |
| --- | --- | --- |
| `.appeal <guild_id> <reason>` | DM Actualic with appeal SERVER_ID REASON to appeal your own active ban. |  |
| `.appeals` | Set up ban appeals, or read the ones you've received. |  |
| `.appeals channel <channel>` | Choose the private channel new appeals are sent to. |  |
| `.appeals inbox` | Get recent ban appeals by DM. |  |
| `.appeals review <appeal ID> <approve\|deny> <reason>` | Approve or deny a ban appeal. |  |
| `.appealstatus <guild_id>` | DM Actualic with appealstatus SERVER_ID to check your latest appeal. |  |
| `.applications` | Apply to join the staff team. Your answers are private. |  |
| `.applications configure <form>` | Set up to five questions separated by \|, or use off to close applications. | Administrator |
| `.applications inbox` | See the 15 latest applications privately. | Administrator |
| `.applications review <reference>` | Open one application privately and accept or decline it. | Administrator |
| `.applications status` | See how your latest application is going. Only you can see it. |  |
| `.automation` | Make your own commands, keyword replies and welcome messages. |  |
| `.automation action <number> <action> [channel]` | Change what a rule does: reply, send or alert. Send and alert need a channel. |  |
| `.automation keyword <keyword> <reply>` | Reply whenever someone says a word. Put phrases in quotes. |  |
| `.automation list` | See your rules, their IDs and what they do. |  |
| `.automation options <number> <min_days> <cooldown>` | Set how old an account must be, and the wait between uses, for one rule. |  |
| `.automation remove <rule ID or number>` | Delete a rule, using its ID or number from .automation list. |  |
| `.automation reply <command name> <reply>` | Make a command that replies with your message. {user}, {server}, {channel}, {member_count} and {date} fill themselves in. |  |
| `.automation run <name>` | Run one of your commands, even if it shares a built-in command's name. |  |
| `.automation template <name> [channel]` | Add a ready-made rules or welcome message. Welcome needs a channel. |  |
| `.automation welcome <channel> <message>` | Send a fixed welcome message to a channel when a member joins. |  |
| `.fakepermissions` | Let a role or member moderate through Actualic, with limits.<br>Also `.fakeperm`, `.fakeperms` | Server owner |
| `.fakepermissions give <target> [actions...]` | Give a role or member access, such as ban and kick, all, or persona.<br>Also `.fakepermissions add` | Server owner |
| `.fakepermissions limit <action> <count> <duration> [hour]` | Choose how many of something is too many, and how many in an hour. | Server owner |
| `.fakepermissions remove <target> [actions...]` | Take access away, or all of it if you don't say which.<br>Also `.fakepermissions take` | Server owner |
| `.fakepermissions restore <member>` | Give access back to someone who reached a limit. | Server owner |
| `.invitelinks [choice]` | Remove members' invites to other servers. See what's allowed here.<br>Also `.antiinvite` | Manage Server |
| `.invitelinks action <choice>` | Choose warn, which also records a warning, or delete. | Manage Server |
| `.invitelinks allow <channel>` | Let anyone post invites in a channel, such as one for partners.<br>Also `.invitelinks add` | Manage Server |
| `.invitelinks remove <channel>` | Stop allowing invites in a channel. | Manage Server |
| `.ops [action] [args]` | Staff tools. Run it on its own to see how to set them up. |  |
| `.scam` | Protect members from scam links, and see the current settings. |  |
| `.scam allow <url\|domain> <link or domain>` | Moderators: never flag a link, or a whole website, in this server. |  |
| `.scam approve <report number> [url\|domain]` | Moderators: confirm a report. Choose url for that link, or domain for the whole website. |  |
| `.scam block <url\|domain> <link or domain>` | Moderators: alert staff when a link, or a whole website, is posted. Lasts 90 days. |  |
| `.scam channel <channel>` | Choose the private staff channel for scam alerts. |  |
| `.scam disallow <url\|domain> <link or domain>` | Moderators: take a link or website off the never-flag list. |  |
| `.scam feed` | Check the scam link list is working and up to date. |  |
| `.scam list` | Moderators: see allowed and flagged links, and reports waiting for you. |  |
| `.scam mode <alert\|delete>` | Choose whether scam links are only reported to staff, or removed too. |  |
| `.scam punish <action> [duration=1d]` | Owner or admin: what happens to members who post scam links (alert, timeout, kick, ban or quarantine). |  |
| `.scam reject <report number>` | Moderators: turn down a report. The link isn't flagged. |  |
| `.scam report <link>` | Report a suspicious link for moderators to review. Actualic doesn't open it. |  |
| `.scam test` | Try the scam check safely. No links are opened and nobody is punished. |  |
| `.scam trust <add\|remove> <hostname>` | Trust one exact website address, or stop trusting it. |  |
| `.scam unblock <url\|domain> <link or domain>` | Moderators: stop alerting staff about a link or website. |  |
| `.staff` | Set up your staff team: notes, warnings for staff, and activity. |  |
| `.staff audit` | Get a list of settings changes by DM. |  |
| `.staff channel <#channel\|off>` | Choose the staff-only channel where infractions are logged, or turn the log off. |  |
| `.staff configlog [record_id] [confirmation]` | Compare recent staff settings privately, and go back to an earlier version. | Administrator |
| `.staff demotion <@member> [reason]` | Record that a staff member was demoted. Actualic doesn't change their roles. |  |
| `.staff expiry <days>` | Choose how many days new staff warnings last (1–365). 0 means they never run out. |  |
| `.staff grant <@role> [scope ...]` | Choose what a role can do through Actualic. List nothing to take it all away. |  |
| `.staff incidents [state]` | Get security events by DM, or turn keeping them on or off. |  |
| `.staff infraction <@member> [reason]` | Give a staff member a warning, strike, demotion, suspension or termination. It's logged in your infraction channel.<br>Also `.staff infract` |  |
| `.staff leaderboard` | Get staff activity and case counts by DM. |  |
| `.staff module <module> <state>` | Turn one staff or safety feature on or off. |  |
| `.staff note <@member> <note>` | Save a private note about a member. Use it in a private staff channel. |  |
| `.staff permissions` | Choose whether staff can use Actualic's moderation without Discord permissions. |  |
| `.staff purge <member ID> <DELETE>` | Delete a member's staff records, even if they've left. Needs their ID. |  |
| `.staff records [number]` | Get staff records by DM. Add a number to open one. |  |
| `.staff restrict <state>` | Make staff need both an Actualic permission and the Discord one to moderate. |  |
| `.staff retention <days>` | Choose how many days new staff records are kept (7–365). |  |
| `.staff scopes` | See every permission you can give staff with .staff grant. |  |
| `.staff strike <member> [reason=No reason provided.]` | Give a staff member a strike. It's saved in staff records and your infraction channel. |  |
| `.staff suspension <member> [reason=No reason provided.]` | Record that a staff member was suspended. Actualic doesn't change their roles. |  |
| `.staff termination <member> [reason=No reason provided.]` | Record that a staff member was removed. Actualic doesn't change their roles. |  |
| `.verification` | Set up verification for new members, on verify.actualic.net. |  |
| `.verification channel <channel>` | Choose a private staff channel for verification logs and reviews. |  |
| `.verification embed` | Change the title, text, colour, picture and button of the verify message, with a preview.<br>Also `.verification message` |  |
| `.verification extra [roles...]` | Give up to 5 more roles when someone verifies, such as Member. Use none to clear them. |  |
| `.verification lobby <channel>` | Hide the channel with the Verify button or .verify from verified members. Use off to stop. |  |
| `.verification logs` | Receive recent verification events by DM. |  |
| `.verification method <method>` | Choose how members verify: website (the default) or command, which only checks account age. |  |
| `.verification panel <channel>` | Post the verify message and its button in a channel new members can see. |  |
| `.verification review [rules...]` | Choose who waits for staff to approve them: young, spammer, rejoin, default_avatar, raid. Use none for no reviews. |  |
| `.verification server` | Hide every channel from new members until they verify. Shows what will change first. | Server owner |
| `.verification setup <days> <@role> <#gate> [#gate ...]` | Choose the minimum account age, the verified role and the channels it opens. |  |
| `.verification undo` | Put back every channel permission the server setup changed, and turn verification off. | Server owner |
| `.verification unverified <role>` | Give new members this role, and take it off when they verify. Use off to stop. | Server owner |
| `.verify` | Verify yourself to open the rest of the server. |  |

## Community

| Command | What it does | Needs |
| --- | --- | --- |
| `.birthday` | Save your birthday (day and month only) and see upcoming ones.<br>Also `.bday`, `.birthdays` |  |
| `.birthday channel <channel>` | Manage Server: where birthdays are announced. Use off to stop. |  |
| `.birthday remove` | Delete your saved birthday.<br>Also `.birthday clear`, `.birthday delete` |  |
| `.birthday role <role>` | Manage Server: a role given for the day. Use off to stop. |  |
| `.birthday set <date>` | Save your birthday, day and month only. Example: .birthday set 14 March |  |
| `.clownboard <#channel\|off> [emoji] [count]` | Collect the worst messages in a channel: .clownboard #channel 🤡 3. Use off to stop. Public text channels only. | Server owner |
| `.confessions` | Anonymous confessions. Staff: channel, reports, threads, block, unblock, delete.<br>Also `.confession` |  |
| `.confessions block <number> [days=forever]` | Manage Server: block a confession's author without revealing them. Days: 1, 7, 30 or forever. |  |
| `.confessions channel <channel>` | Manage Server: turn confessions on in a channel, or off. |  |
| `.confessions delete <number>` | Manage Server: delete a confession's message. |  |
| `.confessions reports <channel>` | Manage Server: where reported confessions go, or off. |  |
| `.confessions threads <state>` | Manage Server: open a thread under each confession (on or off). |  |
| `.confessions unblock <number>` | Manage Server: unblock the author of a confession number. |  |
| `.event` | Plan something with your server, with Going, Maybe and Can't buttons.<br>Also `.events` |  |
| `.event cancel <event>` | Cancel an event, using its message link or ID.<br>Also `.event delete`, `.event remove` | Manage Events |
| `.event create <when> <name> [\| places]` | Post an event. A number after \| limits the places. Example: .event create 2d Movie night \| 10<br>Also `.event new`, `.event start` | Manage Events |
| `.event list` | Show what's coming up. |  |
| `.eventlog <#private-channel> <events>` | Choose a private channel to log server events in, and which ones. | Server owner |
| `.giveaway` | Run giveaways with a button to enter. Example: .giveaway start 1d 1 Nitro<br>Also `.giveaways`, `.gw` |  |
| `.giveaway cancel <giveaway>` | Manage Server: cancel a giveaway without drawing winners. |  |
| `.giveaway end <giveaway>` | Manage Server: end a giveaway now and draw the winners. |  |
| `.giveaway list` | Show this server's running giveaways. |  |
| `.giveaway require <giveaway> <kind> [value]` | Manage Server: set a requirement. role @role, level 5, age 7 (days), stay 3 (days) or clear. |  |
| `.giveaway reroll <giveaway> [winners]` | Manage Server: draw new winners for an ended giveaway. |  |
| `.giveaway start <duration> <winners> <prize>` | Manage Server: start a giveaway. Example: .giveaway start 1d 2 Discord Nitro | Manage Server |
| `.greeting <event> <channel> <style> <message>` | .greeting welcome\|goodbye #channel text\|embed Your message with {user} and {server}. | Server owner |
| `.insights [mode=status]` | Count channel activity, joins and voice time. Totals only. Use on, off or status. | Server owner |
| `.leaderboard` | See the 100 members with the most XP here. |  |
| `.levelbackfill <level>` | Give a level's role to everyone who already reached it. Shows who first. | Server owner |
| `.levelchannel <channel>` | Choose where level-up messages go, or `off` for wherever the member is chatting. | Server owner |
| `.levelcooldown <seconds>` | Set how long members wait between earning XP (15–3600 seconds). | Server owner |
| `.levelmessage <message>` | Change the level-up message. {user} and {level} fill themselves in. | Server owner |
| `.levelreward <level> [role]` | Give a role at a level. Leave the role out to stop. | Server owner |
| `.levelrewards` | See which roles levels give, and fix any Actualic can't hand out. | Server owner |
| `.modules [feature on\|off]` | Turn Actualic's features on or off. | Server owner |
| `.prefix [value]` | Show or change the prefix. Mention Actualic if you forget it. | Server owner |
| `.rank [member]` | See your level and XP, or someone else's. |  |
| `.response [command] [style] [value]` | Use your own wording for Actualic's replies, and for the DM a member gets when they're banned, kicked, warned or muted. Run it on its own to see everything you can change. {user}, {server}, {channel}, {member_count} and {date} fill themselves in. | Server owner |
| `.rolepanel <button\|dropdown\|reaction> <roles or emoji and role>` | Let members pick their own roles: .rolepanel button\|dropdown @Role [@Role ...], or .rolepanel reaction EMOJI @Role | Server owner |
| `.serveractivity` | Compare how active the server was over 7, 30 and 90 days. | Manage Server |
| `.serverwrapped` | See how active the server has been this month. Uses XP from Levels. |  |
| `.social` | Post new YouTube videos, Bluesky posts and Twitch streams in a channel.<br>Also `.feeds`, `.socials` |  |
| `.social add <platform> <account> <channel> [role]` | Manage Server: add a feed. Example: .social add youtube UC... #videos @Fans |  |
| `.social remove <platform> <account>` | Manage Server: remove a feed. Example: .social remove bluesky name.bsky.social<br>Also `.social delete` |  |
| `.starboard <#channel> <emoji> <count>` | Repost popular messages in a channel: .starboard #channel emoji count. Public channels only. | Server owner |
| `.stats [7\|30]` | A picture of how active this server is, over 7 or 30 days. |  |
| `.stats channel [#channel] [7\|30]` | How busy a channel is, and when. |  |
| `.stats compare [two members or two channels] [7\|30]` | Compare two members, two channels, or this week with the last one. |  |
| `.stats leaderboard [members\|channels] [7\|30]` | The most active members or the busiest channels. |  |
| `.stats member [member] [7\|30]` | Someone's XP, active days and level. |  |
| `.stats server [7\|30]` | Messages, XP, joins and voice time, against the week or month before. |  |
| `.suggest <idea>` | Post an idea to the server's suggestions channel: .suggest your idea |  |
| `.suggestion <action> <number> [note]` | Staff: .suggestion planned\|considering\|declined\|done\|open &lt;number&gt; [note]. Anyone: .suggestion withdraw &lt;number&gt; for their own. |  |
| `.suggestions` | Where suggestions go in this server, and how to post one. |  |
| `.suggestions channel <channel>` | Choose the channel suggestions are posted in. | Manage Server |
| `.suggestions off` | Stop taking new suggestions. Posted ones and their votes stay. | Manage Server |
| `.ticket <action> [@member ...]` | Manage a ticket. Use it inside the ticket's channel. |  |
| `.ticketpanel <category name or ID> <@staff role> <message>` | Post a button here for opening tickets: .ticketpanel CATEGORY STAFF_ROLE Your message | Server owner |
| `.tickettypes <panel_id> <types>` | Offer ticket types on a panel in this channel: .tickettypes PANEL_MESSAGE_ID Support, Bug report, Partnership. Use off for one button again. | Server owner |
| `.voice` | Show your voice room, or manage it with the subcommands.<br>Also `.vc` |  |
| `.voice block <member>` | Stop a member seeing or joining your room, and disconnect them. |  |
| `.voice claim` | Take over a room whose owner has left. |  |
| `.voice disable` | Remove the Join to create channel and controls. Existing rooms close when empty. | Server owner |
| `.voice disconnect <member>` | Disconnect a member from your room.<br>Also `.voice kick` |  |
| `.voice hide` | Hide your room from everyone you haven't let in. |  |
| `.voice limit <count>` | Set how many members can join your room, from 0 (no limit) to 99. |  |
| `.voice lock` | Only members you let in can join your room. |  |
| `.voice permit <member>` | Let a member see and join your room, even when it's locked or hidden.<br>Also `.voice allow` |  |
| `.voice rename <name>` | Rename your room. Discord allows two renames every ten minutes. |  |
| `.voice reveal` | Make your room visible again. |  |
| `.voice setup [panel] [category]` | Post the room controls in a channel you name, or in a new one members can't type in. | Server owner |
| `.voice template <name>` | Set the name for new rooms. {user} is the creator's display name. | Server owner |
| `.voice transfer <member>` | Give your room to another member in it. |  |
| `.voice unlock` | Let anyone who can see your room join it. |  |

## Server tools

| Command | What it does | Needs |
| --- | --- | --- |
| `.about` | What Actualic does, its prefix here, and links to the website and support server.<br>Also `.botinfo`, `.invite`, `.support` |  |
| `.access` | Administrators: choose which roles can use a command or module, and in which channels. | Administrator |
| `.access channel <channel> [commands]` | Limit several commands to one channel or category. Leave them out to see what's limited to it. | Administrator |
| `.access command <command>` | Limit a command to some roles or channels. Leave them out to see its limit. | Administrator |
| `.access list` | See everything that's limited in this server. | Administrator |
| `.access module <module>` | Limit everything in one of help's categories or topics, such as Music or Games. | Administrator |
| `.access reset <name>` | Remove the limit on a command or module. Use all to remove every limit. | Administrator |
| `.access role <role> [commands]` | Limit several commands to one role. Leave them out to see what it opens. | Administrator |
| `.activityretention <days>` | Choose after how many inactive days members lose their XP. 0 keeps it for good. | Administrator |
| `.alias` | See this server's own names for commands. Administrators can add more.<br>Also `.aliases` |  |
| `.alias add <name> <command>` | Give a command another name here: .alias add gone disconnect. Its permissions stay the same. | Administrator |
| `.alias list` | See this server's own names for commands. |  |
| `.alias remove <name>` | Take away one of this server's own names for a command.<br>Also `.alias delete` | Administrator |
| `.antinuke-status` | Open the anti-nuke page. Same as .antinuke. | Server owner |
| `.autosetup` | Set up protection, music and community features in a few clicks. You see every change first, and existing settings are kept. Literally Everything turns on every feature, including protection that punishes people.<br>Also `.quicksetup` | Server owner |
| `.category` | Make, rename or delete a category, or change who can use it. Everything counts towards anti-nuke. | Manage Channels |
| `.category create <name>` | Make a category.<br>Also `.category make`, `.category new` | Manage Channels |
| `.category delete <category>` | Delete a category and every channel in it. Asks first.<br>Also `.category remove` | Manage Channels |
| `.category perms <category> <role or member> <allow\|deny\|reset> <permissions>` | Allow, deny or reset permissions for a role or member in a category, and in channels that follow it.<br>Also `.category permissions` | Manage Roles |
| `.category rename <category> <new name>` | Rename a category. Put its name in quotes if it has spaces. | Manage Channels |
| `.channel` | Rename a channel, or change who can use it. Everything counts towards anti-nuke. | Manage Channels |
| `.channel perms <channel> <role or member> <allow\|deny\|reset> <permissions>` | Allow, deny or reset permissions for a role or member in a channel.<br>Also `.channel permissions` | Manage Roles |
| `.channel rename <channel> <new name>` | Rename a channel. | Manage Channels |
| `.channelinfo [channel]` | See a channel's topic, slowmode and when it was made.<br>Also `.ci` |  |
| `.chatbackup` | See which channels keep a backup of recent messages. |  |
| `.chatbackup autorestore <mode>` | Bring backed-up channels and their messages back whoever deletes them: on or off. | Server owner |
| `.chatbackup embeds <mode>` | Keep bots' messages and embeds too: on or off. Off deletes the saved ones. | Server owner |
| `.chatbackup off [channel]` | Stop backing up a channel and delete its copies. | Server owner |
| `.chatbackup on [channel]` | Back up a channel's recent messages. | Server owner |
| `.chatbackup optin` | Allow your new messages to be backed up again in this server. |  |
| `.chatbackup optout` | Keep your messages out of chat backups in this server and delete existing copies. |  |
| `.chatbackup preview <old_channel_id> [channel]` | Check a chat restore and send the plan privately. | Administrator |
| `.chatbackup restore <old_channel_id> [channel]` | Repost a deleted channel's backed-up messages into its restored channel. | Administrator |
| `.chatbackup server <mode>` | Back up every text channel: on or off. Off deletes all saved copies. | Server owner |
| `.forgetprofile [confirmation]` | Delete your Last.fm link, music library, saved messages, XP and settings. Lists it all first. |  |
| `.lock [channel]` | Stop @everyone talking in a channel. Roles allowed in that channel can still talk. .unlock undoes it. |  |
| `.permissions [member] [channel]` | See what a member can do, here or in another channel, and why.<br>Also `.perms` |  |
| `.persona [name]` | Give Actualic a different look in this server. | Server owner |
| `.persona custom` | Give Actualic your own name, name style, picture, banner and bio here. | Server owner |
| `.persona preview <name>` | See a persona's artwork without applying it. | Server owner |
| `.persona seasonal [setting]` | Switch to Christmas, Halloween, New Year and April Fools looks on their dates, then back. Use on or off. | Server owner |
| `.recovermessages` | Keep a private copy of your own messages, in case a channel is deleted. |  |
| `.recovermessages auto <mode>` | Save your new messages automatically: on or off. |  |
| `.recovermessages availability <mode>` | Administrators: keep saving available, or pause new saves. | Administrator |
| `.recovermessages category <category> <days>` | Administrators: days to keep messages from a category. 0 skips it, -1 uses the server setting. | Administrator |
| `.recovermessages configure <channel> <days>` | Administrators: how long to keep a channel's messages: days, forever, inherit or exclude. | Administrator |
| `.recovermessages forget` | Delete every copy of your messages saved from this server. |  |
| `.recovermessages read [old_channel_id]` | Get your saved messages by DM, once a deleted channel has been restored. |  |
| `.recovermessages save` | Reply to one of your messages with this to keep a copy. |  |
| `.recovermessages server <days>` | Administrators: how many days to keep messages by default. 0 turns the default off. | Administrator |
| `.recovermessages status` | See your saved copies. Administrators also see the channel settings. |  |
| `.renamechannels` | Rename a channel, or remove emojis from several at once. Shows the changes first.<br>Also `.channelrename` | Manage Channels |
| `.roleinfo <role>` | See a role's colour, position and permissions.<br>Also `.ri` |  |
| `.s` | See the last message deleted here. Same as .snipe. | Read Message History |
| `.serverbackup [choice]` | Copy a server you own into a new one. See your saved backups.<br>Also `.backupserver` |  |
| `.serverbackup create` | Save this server's roles, channels, emojis, look and Actualic settings.<br>Also `.serverbackup save` | Server owner |
| `.serverbackup delete <backup_id>` | Delete one of your backups for good.<br>Also `.serverbackup remove` |  |
| `.serverbackup load [backup_id]` | Add everything from a backup to this server. You confirm it first. | Server owner |
| `.serverbackup stop` | Stop the backup that's loading here. | Server owner |
| `.serverbanner` | See this server's banner at full size.<br>Also `.sbanner` |  |
| `.servericon` | See this server's icon at full size.<br>Also `.sicon` |  |
| `.serverinfo` | See when this server was made, and its member and channel counts.<br>Also `.si` |  |
| `.servername <new name>` | Rename the server. Counts towards anti-nuke.<br>Also `.renameserver`, `.setservername` | Manage Server |
| `.setguild-antinuke` | Open the anti-nuke page. Same as .antinuke. | Server owner |
| `.setservericon [off] with a picture` | Change the server's picture to one you attach or reply to, or type off to remove it. Counts towards anti-nuke.<br>Also `.serverpfp`, `.setserverpfp` | Manage Server |
| `.setup` | Set up Actualic in this server, step by step. | Manage Server |
| `.setup-antinuke` | Open the anti-nuke page. Same as .antinuke. | Server owner |
| `.snipe` | See the last message deleted in this channel. | Read Message History |
| `.snipeaccess [who]` | Choose who can use .snipe: everyone, moderators or certain roles. | Administrator |
| `.snipecapture <enabled>` | Turn .snipe on or off here. Off also clears what it remembers. | Administrator |
| `.snipepolicy <seconds> [excluded_channels]` | Choose how long .snipe remembers messages (60–3600 seconds), and channels to skip. | Administrator |
| `.stickymessage` | Keep a message at the bottom of a channel, so people always see it. Use set or clear.<br>Also `.stickymessages` |  |
| `.stickymessage clear [channel]` | Remove a channel's sticky message. | Manage Messages |
| `.stickymessage set [channel] <message>` | Choose the message to keep at the bottom of a channel. It comes back if it's deleted. | Manage Messages |
| `.trustbots` | Pick which bots anti-nuke leaves alone, from a list of every bot here.<br>Also `.trustedbots` | Server owner |
| `.unlock [channel]` | Let people talk again after .lock. |  |
| `.wl <action> <target>` | Choose trusted members and roles that protection leaves alone. | Server owner |

## Economy

| Command | What it does | Needs |
| --- | --- | --- |
| `.balance [member]` | See what you or someone else has.<br>Also `.bal`, `.cash`, `.wallet` |  |
| `.buy <item or role> [how many]` | Buy something from the shop. |  |
| `.claim` | Take every reward that's ready. |  |
| `.crime` | Pick one of three bad ideas. |  |
| `.daily` | Your daily money. It grows with every day in a row. |  |
| `.deposit <amount\|half\|all>` | Put money in the bank, where nobody can rob it.<br>Also `.dep` |  |
| `.dig` | Dig up something to sell. You need a shovel. |  |
| `.economy` | Your money, what's ready and buttons for the quick things.<br>Also `.cooldowns`, `.eco`, `.money` |  |
| `.economy cooldown [thing] [time\|none\|default]` | Change how long a cooldown is for everyone. Leave it empty to see them. | Server owner |
| `.economy currency <emoji>` | Choose the emoji this server uses for money. | Administrator |
| `.economy gambling <on\|off>` | Allow or stop slots and bets in this server. | Administrator |
| `.economy give <member> <amount>` | Add money to someone's wallet. | Administrator |
| `.economy item <member> <item> [how many]` | Set how many of something someone has. 0 takes it away. | Server owner |
| `.economy payall <amount>` | Give everyone who uses the economy the same amount. | Server owner |
| `.economy peace <on\|off>` | Stop anyone robbing you. You can't rob anyone either. |  |
| `.economy ready <member\|everyone> [thing\|all]` | Remove cooldowns for someone, or for everyone.<br>Also `.economy clearcooldown`, `.economy clearcooldowns`, `.economy resetcooldown` | Server owner |
| `.economy reset [member]` | Delete one person's money and items, or everyone's. | Administrator |
| `.economy robbing <on\|off>` | Allow or stop robbing in this server. | Administrator |
| `.economy role <role> <price\|off>` | Sell a role in the shop, or use off to stop selling it. | Administrator |
| `.economy set <member> <amount> [wallet\|bank]` | Set how much someone has in their wallet or bank. | Server owner |
| `.economy take <member> <amount>` | Take money from someone. | Administrator |
| `.economy wait <member> <thing> <time>` | Make someone wait before they can do something again. | Server owner |
| `.fish` | Catch something to sell. You need a fishing rod. |  |
| `.gamble <amount\|half\|all>` | Two dice each. Highest wins, and a draw costs a tenth.<br>Also `.bet` |  |
| `.heist` | Plan a robbery together. More people, better odds. |  |
| `.inventory [member]` | What you have, and what it's worth today.<br>Also `.bag`, `.inv` |  |
| `.job [name]` | See the jobs, or take one. Better ones open up as you work.<br>Also `.jobs` |  |
| `.market` | What fish and finds sell for today. |  |
| `.milestones [member]` | Things to aim for, and what each one pays.<br>Also `.achievements` |  |
| `.monthly` | The biggest reward, every 30 days. |  |
| `.pay <member> <amount>` | Give someone some of your money.<br>Also `.transfer` |  |
| `.rich` | The richest people in this server.<br>Also `.baltop`, `.richest` |  |
| `.rob <member>` | Try to take some of what someone's carrying. The bank is safe.<br>Also `.steal` |  |
| `.sell <item\|all> [how many\|all]` | Sell something, or everything you've found. |  |
| `.shop` | Tools, boosts, protection, pets and things to show off. |  |
| `.slots <amount\|half\|all>` | Three reels. A pair gives your bet back, three of a kind pays. |  |
| `.use <item>` | Use something you have. |  |
| `.wealth [member]` | Someone's money story: earned, lost, shifts, crimes and streaks.<br>Also `.moneystats` |  |
| `.weekly` | A bigger reward, once a week. |  |
| `.withdraw <amount\|half\|all>` | Take money out of the bank.<br>Also `.with` |  |
| `.work` | Do a shift. Some go better than others. |  |

## Fun

| Command | What it does | Needs |
| --- | --- | --- |
| `.achievement [text]` | Turn text into an achievement. Type it, or reply to a message. |  |
| `.adopt <member>` | Ask to adopt someone. They have to accept. |  |
| `.ask [question]` | Chat with Actualic. It's an AI, so it gets things wrong. Reply to its answer to carry on. |  |
| `.billboard [text]` | Put a picture on a city billboard, as a moving GIF. Attach one, reply to one, or mention a member. |  |
| `.blacktea` | Type a word with the three letters before time runs out. Last one standing wins.<br>Also `.greentea` |  |
| `.blur [text]` | Blur a picture, from 1 (soft) to 10 (hidden). Attach one, reply to one, or mention a member. |  |
| `.bonk <member>` | Bonk someone. Actualic keeps count. |  |
| `.brainrot [text]` | Turn a message into brainrot. Type it, or reply to one. |  |
| `.call` | Call another server and talk to whoever picks up.<br>Also `.userphone` |  |
| `.call avoid [choice=last]` | Never be connected to the last server again, or clear the list. | Administrator |
| `.call block <word>` | Stop messages with a word, phrase or link, in both directions. | Administrator |
| `.call channel <channel>` | Choose the one channel calls happen in. | Administrator |
| `.call links <mode>` | Choose whether links and invites can be sent in calls. | Administrator |
| `.call next` | Hang up and call someone else.<br>Also `.call skip` |  |
| `.call report [reason]` | Hang up and tell this server's staff about the call. |  |
| `.call settings` | See the channel, blocked words and links setting for calls. | Administrator |
| `.call unblock <word>` | Allow a blocked word, phrase or link again. | Administrator |
| `.caption [text]` | Add a caption to a picture or GIF. Attach one, or reply to one. |  |
| `.cat` | Get a random cat photo. |  |
| `.choose <options>` | Can't decide? Actualic picks for you: .choose pizza \| pasta \| burgers. |  |
| `.clap [text]` | Put 👏 between 👏 every 👏 word. Type it, or reply to a message. |  |
| `.coinflip` | Flip a coin.<br>Also `.flip` |  |
| `.compliment [member]` | Say something nice about someone. |  |
| `.connectfour <opponent>` | Play Connect Four with someone. Get four in a row to win. |  |
| `.deepfry [text]` | Deep-fry a picture or GIF. Attach one, or reply to one. |  |
| `.disown <member>` | Remove a child you adopted. |  |
| `.divorce` | End your marriage in this server. |  |
| `.dog` | Get a random dog photo. |  |
| `.eightball <question>` | Ask the magic 8-ball a question. |  |
| `.fact` | Get a short science or nature fact. |  |
| `.familytree [member]` | See someone's family in this server.<br>Also `.family` |  |
| `.fisheye [text]` | Bulge a picture out from the middle. Attach one, reply to one, or mention a member. |  |
| `.fmhigherlower` | Guess whether you've played an artist more or less than the last one.<br>Also `.fmhl` |  |
| `.fortnite` | Look up Fortnite Battle Royale maps, cosmetics and news. |  |
| `.fortnite drop` | Pick a named landing spot and reroll it with a button. |  |
| `.fortnite map` | Show the current Battle Royale map and named locations. |  |
| `.fortnite news` | Read current Fortnite Battle Royale announcements. |  |
| `.fortnite shop` | Browse today’s Fortnite item shop. |  |
| `.fortnite skin <cosmetic name>` | Find a Fortnite cosmetic by exact name, such as Peely. |  |
| `.fortnite stats <Epic display name>` | Look up public lifetime Battle Royale stats by Epic display name. |  |
| `.gameboy` | Play Snake, Blocks, 2048, Star Raid or Mines on a little handheld console.<br>Also `.gb` |  |
| `.gamestats [member]` | See someone's wins, streaks and fastest answers in the music games, and who leads the server. |  |
| `.gif [text]` | Turn a picture into a GIF, so you can favourite it. Attach one, reply to one, or mention a member.<br>Also `.togif` |  |
| `.grayscale [text]` | Make a picture black and white. Attach one, reply to one, or mention a member.<br>Also `.greyscale` |  |
| `.gtc` | Guess which colour matches a hex code. First right answer wins.<br>Also `.guessthecolor`, `.guessthecolour` |  |
| `.hangman` | Guess the hidden word one letter at a time. |  |
| `.hangup` | End the call, or stop ringing. |  |
| `.higherlower` | Guess whether the hidden card is higher or lower. |  |
| `.howcooked [member]` | Find out how cooked someone is today.<br>Also `.cooked` |  |
| `.hug <member>` | Hug someone. Actualic keeps count. |  |
| `.invert [text]` | Flip the colours of a picture or GIF. Attach one, or reply to one. |  |
| `.joke` | Get a random joke. |  |
| `.jumble` | Work out one of your Last.fm artists from mixed-up letters. You get 25 seconds and some hints. |  |
| `.magik [text]` | Squash and stretch a picture until it looks wrong. Attach one, reply to one, or mention a member. |  |
| `.marry <member>` | Propose to someone. They have to accept.<br>Also `.propose` |  |
| `.memory` | Find all the matching pairs. |  |
| `.mock [text]` | mAkE tExT lOoK lIkE tHiS. Type it, or reply to a message. |  |
| `.motherboard [text]` | Put a picture on a computer chip. Attach one, reply to one, or mention a member.<br>Also `.circuitboard` |  |
| `.motivate [text]` | Make a motivational poster. Add a title, and a smaller line after \|.<br>Also `.poster` |  |
| `.musicguess` | Answer a music question. Pick from the choices. |  |
| `.neon [text]` | Turn a picture's outlines into neon lights. Attach one, reply to one, or mention a member. |  |
| `.newyear` | Count down to the New Year. |  |
| `.nonsense [choice]` | Actualic joins in with nonsense made from the chat's own words. See where it's on. |  |
| `.nonsense add <channel>` | Let Actualic learn from a channel and talk nonsense in it. | Manage Server |
| `.nonsense off` | Stop the nonsense in every channel here and forget what it learned.<br>Also `.nonsense stop` | Manage Server |
| `.nonsense optin` | Let your messages be used for nonsense again. |  |
| `.nonsense optout` | Keep your messages out of the nonsense, in every server. |  |
| `.nonsense remove <channel>` | Stop the nonsense in a channel and forget what it learned there. | Manage Server |
| `.nonsense webhook <mode>` | Speak as a webhook called noob instead of as Actualic.<br>Also `.nonsense integration` | Manage Server |
| `.petpet [member]` | Pat someone's avatar, as a GIF. |  |
| `.pixel` | Name one of your albums from its pixelated cover. Each hint makes it sharper.<br>Also `.pixelcover` |  |
| `.pixelate [text]` | Make a picture or GIF blocky. Attach one, or reply to one. |  |
| `.poll <text>` | Start a poll with 2–4 choices. Put a duration before the question, e.g. .poll 30m \| Lunch? \| Pasta \| Pizza. Default 10m. |  |
| `.quiz` | Answer a general knowledge question. Pick from the choices. |  |
| `.quote [text]` | Turn a message into a quote picture. Reply to one, or type your own words.<br>Also `.quotepic` |  |
| `.quotesettings [choices]` | Choose how the quote pictures you make look: colour or grey, light or dark, and which side the avatar is on.<br>Also `.quotestyle` |  |
| `.rainbow [text]` | Make a picture cycle through every colour. Attach one, reply to one, or mention a member. |  |
| `.randomwiki` | Open a random English Wikipedia article.<br>Also `.wikiroll` |  |
| `.rate <thing>` | Get an honest rating out of 10 for anything. |  |
| `.removebackground [text]` | Cut the background out of a picture. Attach one, reply to one, or mention a member.<br>Also `.cutout`, `.nobg`, `.removebg` |  |
| `.reverse [text]` | Write text backwards. Type it, or reply to a message. |  |
| `.riddle` | Solve a riddle. Pick from the choices. |  |
| `.roast [member]` | Roast someone, gently. |  |
| `.roll [dice=1d6]` | Roll dice, for example 2d6. |  |
| `.rps <opponent>` | Play rock, paper, scissors with someone. |  |
| `.runaway` | Leave the person who adopted you. |  |
| `.russianroulette` | Join in, and the loser is timed out for a minute. Off until staff turn it on. |  |
| `.russianroulette off` | Stop the game being used in this server. | Manage Server |
| `.russianroulette on` | Allow the game in this server. | Manage Server |
| `.scramble` | Work out the jumbled word. Pick from the choices. |  |
| `.ship <first> [second]` | See how compatible two people are. The same pair always gets the same score. |  |
| `.slap <member>` | Slap someone. Actualic keeps count. |  |
| `.speechbubble [text]` | Cut a speech bubble out of the top of a picture. Attach one, reply to one, or mention a member.<br>Also `.bubble` |  |
| `.spin [text]` | Turn a picture into a spinning disc. Attach one, reply to one, or mention a member. |  |
| `.swirl [text]` | Twist a picture around its middle. Attach one, reply to one, or mention a member. |  |
| `.tictactoe <opponent>` | Play noughts and crosses with someone. |  |
| `.trivia` | Get a trivia question with the answer hidden. Click to reveal it. |  |
| `.uncaption` | Cut the caption off a meme or GIF. Attach one, or reply to one. |  |
| `.uwuify [text]` | Turn text into uwu-speak. Type it, or reply to a message. |  |
| `.uwulock <member> [duration=10m]` | Make a member talk in uwu-speak for a while, up to a day. Staff only. | Manage Messages |
| `.uwulock list` | See who's uwulocked and when it ends. | Manage Messages |
| `.uwulock off` | Turn uwulock off here and release everyone. Administrators only. | Administrator |
| `.uwulock on` | Let staff use uwulock in this server. Administrators only. | Administrator |
| `.uwulock release <member>` | Let a member talk normally again.<br>Also `.uwulock remove`, `.uwulock stop` | Manage Messages |
| `.vape` | See who has the server's one shared vape. |  |
| `.vape flavour [flavour]` | See the flavours, or change it if you have the vape.<br>Also `.vape flavor` |  |
| `.vape hit` | Take a puff, if you have the vape.<br>Also `.vape puff` |  |
| `.vape steal` | Steal the vape from whoever has it.<br>Also `.vape grab`, `.vape take` |  |
| `.vape top` | See who's had the most puffs.<br>Also `.vape leaderboard` |  |
| `.wordle` | Guess the daily five-letter word. Only you can see your guesses.<br>Also `.dailyword` |  |
| `.wordle stats` | See your wins and streaks. |  |
| `.wordle top` | See who's won the most in this server.<br>Also `.wordle leaderboard` |  |
| `.wouldyourather` | Get a would-you-rather question and pick a side. |  |
| `.zalgo [text]` | Make text look cursed and glitchy. Type it, or reply to a message. |  |

## Utilities

| Command | What it does | Needs |
| --- | --- | --- |
| `.afk [reason]` | Tell people you're away when they mention you. Your next message turns it off. |  |
| `.avatar [user]` | See someone's profile picture at full size.<br>Also `.av`, `.pfp` |  |
| `.banner [user]` | See someone's profile banner at full size. |  |
| `.bible <reference>` | Look up a Bible verse, such as John 3:16–18. |  |
| `.calculator [sum]` | A calculator with buttons to press. You can also give it a sum, such as 12 * 4.<br>Also `.calc` |  |
| `.citrus [name]` | See the custom script commands on this bot. |  |
| `.citrus reload` | Bot owner: load the script commands again after changing them. |  |
| `.currentcmds` | See how many commands Actualic has right now. |  |
| `.download <link>` | Download a public TikTok, Instagram or X post and share it here with a link to the original.<br>Also `.dl` |  |
| `.help [name]` | Find a command and see how to use it.<br>Also `.cmds`, `.commands` |  |
| `.inspirations` | See which bots inspired Actualic and what it's built with.<br>Also `.credits` |  |
| `.mydata` | See what Actualic stores about you, and change your privacy choices.<br>Also `.privacy` |  |
| `.passportmusic [favourites]` | Show your favourite music on your profile, or use off to hide it. Example: .passportmusic Artist \| Album |  |
| `.ping` | Check how fast Actualic is responding to Discord. |  |
| `.quran <reference>` | Look up a Quran verse in English, such as 2:255. |  |
| `.remind [when] [text]` | Get a reminder later, such as in 2h.<br>Also `.reminder`, `.reminders`, `.remindme` |  |
| `.remind list` | Show the reminders you set here. |  |
| `.remind remove <number>` | Remove a reminder by its number in the list.<br>Also `.remind cancel`, `.remind delete` |  |
| `.screenshot <link>` | Take a screenshot of a public website.<br>Also `.ss` |  |
| `.search <query>` | Get a Google search link for anything. |  |
| `.timestamp <when>` | Make a time that shows correctly for everyone, wherever they are. Example: .timestamp 2026-12-25T18:00+00:00 |  |
| `.ui [member]` | See someone's profile, roles and avatar. |  |
| `.updates` | See what's new in Actualic. |  |
| `.uptime` | See how long Actualic has been running since it last restarted. |  |
| `.userinfo [member]` | See someone's profile, badges, roles and avatar.<br>Also `.passport`, `.whois` |  |
| `.virustotal` | Check a file with about 70 antiviruses. Attach it, or reply to it.<br>Also `.filescan`, `.scanfile`, `.vt` |  |
| `.virustotal block [off\|delete\|quarantine]` | Remove files that were reported and confirmed as harmful, in any server. |  |

## Right-click menus

Right-click a message or a member, then choose **Apps**.

| Name | On a |
| --- | --- |
| Download media | Message |
| Quote message | Message |
| Save for channel recovery | Message |

<sub>Made from the bot itself by `web/site/tools/export_commands.py`. Don't edit it by hand.</sub>
