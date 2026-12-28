# Actualic staff operations

Each module starts disabled for each server. Use your server’s prefix in the examples. In DMs, use `?` or mention Actualic.

## Setup

Open **Staff and safety** in the dashboard, under Safety, and choose what to see from **Show**. Or run `?ops` in Discord. Use Discord Developer Mode to copy role, channel, server and member IDs. When configuring JSON, quote Discord IDs so JavaScript does not round them.

| Feature | Command or dashboard setting |
|---|---|
| Scam protection | `?ops config scam {"enabled":true,"mode":"alert","channel":"CHANNEL_ID","trusted":["example.com"]}` |
| Verification | `?ops config verification {"enabled":true,"min_days":7,"role":"ROLE_ID","gates":["GATE_CHANNEL_ID"]}`; members run `?verify` |
| Staff records | `?ops config staff {"enabled":true,"infraction_days":30}` |
| Appeals | `?ops config appeals {"enabled":true,"channel":"CHANNEL_ID"}` |
| Security incident history | `?ops config incidents {"enabled":true}` |
| Automation | `?ops config automation {"enabled":true,"rules":[{"template":"rules"}]}` |
| Dashboard delegation | `?ops config delegation {"enabled":true,"grants":{"ROLE_ID":["staff_read","incidents"]}}` |

### Scam protection

Links are checked by linkTrace against PhishTank's list of confirmed phishing pages, which is downloaded about every six hours while any server has scam protection on. Set `ACTUALIC_LINKTRACE=0` to stop that. Links are compared on this machine, and are never opened or sent anywhere. A confirmed page follows the server's **mode** and **punish** settings. A link that only looks suspicious, such as a misspelt brand, alerts staff and does nothing else. If the list is more than seven days old, only suspicious links are noticed.

OpenPhish is a second, optional list. The operator must set `ACTUALIC_OPENPHISH=1` in the development configuration and restart development after reviewing the [OpenPhish Community Feed terms](https://openphish.com/terms.html). That feed is for permitted noncommercial use. The bot downloads only that fixed feed endpoint and compares exact URLs locally. It does not send messages, links or user details to the provider. The cache is in memory, checked for refresh every 30 minutes and disabled after 24 hours without a successful download. A refresh does not prove the publisher has added new entries. There is no redirect chasing or domain-wide inference. Exact hostname exceptions do not include subdomains.

**Alert** is the default when enabled. **Delete** removes the matched message only when Actualic has Manage Messages in the source channel. No account punishment is applied by this module. Configure a staff-restricted channel whose View Channel overwrites restrict it to appropriate staff and the bot.

### Verification and permissions

Use a dedicated verification role below Actualic with zero guild permissions. Leave the verification channel available to new members and require the verification role on other channels through Discord overwrites. Actualic grants the role only when a member requests verification and meets the minimum account age. Existing members keep their roles and permissions. This is an account-age check, not an identity check. Actualic needs Manage Roles. The server owner designates the role; it cannot also be a staff grant, self-assigned or an XP reward.

The server owner controls delegation, retention, and record deletion. Discord administrators can configure the other modules and review appeals. A delegated role grants only listed scopes and still requires the matching Discord permission. Scope names and native permissions:

- `scam` and `automation` require Manage Messages.
- `verification` requires Manage Roles.
- `staff_write` requires Moderate Members.
- `staff_read`, `incidents` and `audit` require View Audit Log.

Delegated dashboard users get only the parts of Staff and safety they can access. Existing dashboard configuration and moderation history remain owner-only. Dashboard identity is checked against current guild membership; subsequent requests recheck access. Assign delegated roles with care and keep them out of self-service panels.

### Staff records and appeals

- In a private staff channel, run `?ops note @Member TEXT` or `?ops infraction @Member TEXT`. Staff cannot record actions against the server owner, themselves or a member at or above their highest role. This feature records staff infractions without applying a timeout or other Discord punishment.
- Use `?ops leaderboard` to rank recorded staff actions, or `?ops staff` for private history. Legacy shift records are hidden and expire on their existing retention schedule.
- A banned user can DM Actualic `?appeal SERVER_ID REASON` and check the outcome with `?appealstatus SERVER_ID`. Actualic needs Ban Members to confirm an active ban. New Actualic bans carry explicit case metadata and can link to appeals. Older bans may have no case link.
- An administrator can run `?ops appeals` or review in the dashboard. In a private channel, use `?ops review APPEAL_ID approve REASON` or `?ops review APPEAL_ID deny REASON`. Approval records the decision. The administrator checks the current ban and uses the existing unban command separately.
- Run `?ops incidents`, `?ops verification` or `?ops audit` for private records. Command results go by DM. Dashboard logs are visible only with the corresponding permission. Configuration audit entries identify the actor, timestamp and section changed, and omit configuration field values.
- Default retention for new records is 90 days. Use `?ops retention DAYS` to set 7–365 days. Infraction expiry is separate. Use `?ops purge USER_ID` to delete staff-operation records involving a member from that server. Existing moderation cases and database backups retain their separate retention rules. Backups made before deletion can still contain those records.

### Automation

Configure up to 12 rules. An example custom command:

```json
{"enabled":true,"rules":[{"trigger":"command","match":"rules","action":"reply","text":"Read the rules before posting.","min_days":0,"cooldown":30}]}
```

Triggers are `command`, `keyword` and `join`. Actions are `reply`, `send` and `alert`. `send` and `alert` need a channel ID. A message-triggered send stays in the originating channel, and alert destinations must be private. Use the **rules** template for a custom command or the **welcome** template with a destination channel for a join notice. Conditions include a minimum account age, an exact command name or a case-insensitive keyword. Built-in commands keep precedence. Automation ignores bots and webhooks, disables mentions, executes at most one action per input and applies per-rule and guild cooldowns. Cooldowns are in memory and reset on restart. Rules cannot execute code, ban members or change permissions.

### Website verification

`method` is `web` or `command` (`?verify` only checks account age). Where the website is set up, a server that hasn't chosen a method uses it, with the same role, channels and minimum age as before. Where it isn't, `?verify` keeps checking account age. Web needs `ACTUALIC_VERIFY_ORIGIN`, `ACTUALIC_VERIFY_EDGE_KEY`, `ACTUALIC_TURNSTILE_SITE_KEY` and `ACTUALIC_TURNSTILE_SECRET` on the bot, and the Worker in `web/verify-worker`. Without them, choosing `web` is refused.

- Links are random, held in memory as a SHA-256 hash, last 10 minutes and move one way: new → passed Turnstile → used. A restart cancels open links.
- Turnstile is checked server-side without `remoteip`. The hostname, the `verify` action and the link's own cdata must match.
- Discord sign-in uses only `identify`. The token is revoked straight after reading the user ID, and the ID must be the member the link was made for.
- Before granting, Actualic refetches the member and rechecks that web verification is on, the role is still safe, it has Manage Roles, the member isn't quarantined and panic is off.
- `review` lists rules that hold a member for staff: `young`, `spammer` (Discord's flag), `rejoin`, `default_avatar`, `raid` (a rapid-join alert in the last 10 minutes). If `young` isn't a review rule, young accounts are declined as with `?verify`. Nothing is punished automatically.
- `panel` holds the verify message's `title`, `text`, `colour`, `image` and `button`, and only the parts that differ from Actualic's own wording. Pictures must be on Discord. `posted` is the message's channel and ID, so a change updates it. `?verify` shows the same message, and the private link only ever appears to the person who presses the button.
- `unverified` is a role new members hold until they verify. It's swapped for the verified role on the website, by `?verify`, by the button or by staff approval: the new roles go on first, so a failure never locks anyone out. Members waiting on Discord's rules screen get it once they've agreed.
- `server` means `?verification server` changed the channels. With an Unverified role, the verified role may have ordinary permissions and see any public channel, but not staff, log, ticket or quarantine ones, and `gates` is optional. The table `verification_access` keeps each permission's earlier value, so `?verification undo` restores only what's still as Actualic left it. `verification_joins` keeps the time of the newest join dealt with, so members who joined while Actualic was offline are caught up. Both are deleted when Actualic leaves the server.
- A review keeps the server, member, matched rule names and time. It's deleted on decision, after 7 days, on profile erase or when Actualic leaves. Decisions recheck the moderator's `verification` access and are kept as staff records.
- The verify host has its own security policy allowing only challenges.cloudflare.com for scripts and frames. Dashboard pages and the dashboard's policy are unchanged, and the dashboard host doesn't serve verification paths.

### Extra roles and the verify channel

- `extra`: up to five roles given with the verification role. Each must pass the auto role checks (below Actualic, not managed, no powerful permissions) and can't be a staff, exempt, delegated or the verification role. They're rechecked at every grant, and any that have become unsafe are skipped.
- `lobby`: the channel with the Verify button or `?verify`. @everyone must be able to see it, it can't be a gate, and Actualic needs Manage Permissions there. Actualic adds a View Channel deny for the verification role, keeping that overwrite's other settings, and removes it if the lobby changes or is turned off. The verification role's own checks ignore denies, so this doesn't affect them.
- Only the server owner can change either, like the role and gates.

### Development verification

Before public use, confirm OAuth and delegated-role revocation, Discord channel overrides, account-age verification, banned-user DM delivery and private review, actual feed access and benign alert handling, and live anti-nuke/quarantine/recovery incident delivery in a disposable development guild. Keep the pre-migration SQLite backup. The staff tables are additive and existing data is preserved.

### Hardening follow-up

- Verification role grants are limited to individually selected text channels, with an explicit View Channel deny for @everyone and no other View Channel grants except Actualic. Known ticket, quarantine, alert and logging channels are rejected. Put the role overwrite directly on each selected channel. Existing verification roles with broader grants need their overwrites and gate selection reviewed before verification resumes.
- Under **Delegation**, enable **Restrict moderation** to require one of the additional mod scopes for existing ban, kick, timeout, warning, purge, case and statistics commands. Owner and administrator bypasses still require the applicable Discord rules, and the original command permission and hierarchy checks still apply. This option defaults off.
- The scam page and `?ops feed` report feed status and the last successful download. Uncached edits that match the feed get a bounded fetch to check the message author and current content. Staff alerts record the hostname and IDs, without posting a clickable phishing URL.
- Staff leaderboard totals include existing guild-scoped moderation cases. Leaving a guild removes current staff-service settings and role grants; records still expire according to their stored retention. Startup also reconciles saved settings against connected guilds. A leave and rejoin that both happen while the bot is offline cannot be inferred from the current guild list.

Select at least one gate channel. Each gate must explicitly allow View Channel for the verification role and deny it for @everyone. Leave a separate onboarding channel available for the verify command. If the staff service cannot load, Actualic pauses covered moderation commands until their permission policy is available. Matching uncached edits are queued up to 64 at a time, deduplicated, and rechecked against the latest Discord message before enforcement. Saturation is recorded in the log.

## Discord-first setup

Use `?staff`, `?appeals`, `?scam`, `?verification` and `?automation` for the new Discord setup and navigation. The `?verification` panel opens a form for the role, gate channels and minimum account age. Use `?help verification setup` for the equivalent typed command. `?ops` remains compatible with older workflows. See [the command guide](../COMMAND_GUIDE.md) for additional examples.

## Feed licensing and testing

The OpenPhish Community Feed is an opt-in provider for authorised uses. Review [OpenPhish's terms](https://www.openphish.com/terms.html) before enabling it. The community feed is non-commercial, and wider use or redistribution requires the provider's permission. Actualic does not bundle the feed. Use the scam feed command to see the last refresh attempt and use scam test for a local, synthetic check with no moderation actions.
