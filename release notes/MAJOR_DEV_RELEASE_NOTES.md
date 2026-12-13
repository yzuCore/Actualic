# Development release notes · Last.fm and reliability

## Last.fm

- Automatic artwork colours recognise the CDN used by Last.fm's public album reports. Diagnostics report generic fallback categories without including image or request URLs.
- Link from Discord with `?fmlogin`. `?setfm USERNAME` and `?verifyfm` route through the same authorisation flow. Linking atomically saves the verified account and encrypted session. Existing read-only links remain available, and need fresh authorisation before leaderboard opt-in.
- `?fmindex on` opts in. `?fmindex sync` indexes public history in a bounded request. `?fmindex off` deletes your listening index. Sign-out and profile deletion also remove it.
- `?wk`, `?wkt` and `?wka` rank indexed listeners in the current server. `?gwk`, `?gwkt` and `?gwka` rank Actualic-wide participants. Leave the query blank to use recent listening, or enter an artist or `artist | title`. These are indexed counts, with up to four pages per manual sync and a 24-hour freshness window. The index may be incomplete. Unicode and case normalisation are supported. Arbitrary artist aliases may still split counts.
- `?weeklyartists` keeps the old dated weekly chart. `?globalartist` keeps worldwide artist totals. `?topalbums` shows a user's top albums.

## Playback, tickets and moderation

- Now-playing controls follow the dedicated card through queue transitions for up to 15 minutes, and check which track is shown before applying changes. Queued-track receipts omit playback controls. A pause with listeners present no longer counts as empty-channel inactivity.
- Use `?volume 40`, `?seek 1:30` or `?shuffle` in the shared voice channel.
- Ticket creation removes the private room if its database record fails to save. If Discord refuses cleanup, Actualic reports the orphaned private room. Ticket staff can unclaim, transfer or reopen tickets.
- `?casefind TEXT` searches case reasons within the server. `?casereason MEMBER_ID/CASE_NUMBER REASON` records an administrator edit together with prior and new reasons. Both commands use existing granular moderation checks. Historical case numbers and appeal links are preserved.

## Verification scope

The live public artwork probe was run without credentials. Last.fm authorisation, private-history changes, Discord voice, and ticket permission changes require live testing in a development server.

DJ permissions are optional. The server owner can run `?musicdj @DJ`; rerun it without a role to clear the restriction. When configured, playback mutations need the DJ role, Manage Server or server ownership in addition to the existing voice checks. `?remove POSITION` removes a queued track and `?clearqueue` leaves the current track playing.

## Historical sync and privacy follow-up

Run `?fmindex status` to check the next historical page, recent import and rate-limit backoff. Participants can also start a batch with `?fmindex sync`. Existing partial imports resume via a rebuild of derived counts. Ranking counts are bounded by the public history Last.fm returns and may omit late additions to completed windows. Ticket close/reopen retains custom permission overwrites. `?casehistory MEMBER_ID/CASE_NUMBER` sends a case's retained edits to a current administrator by DM. Saved edit history expires after 365 days; existing cases and backups follow their separate retention rules.

### Mutable-window and access follow-up

Imports publish after a second fresh pass confirms page counts. If Last.fm shifts pages within a window, the staged counts are discarded and retried. Reopen with `?ticket reopen` for staff-only access, or explicitly select one reviewed member with `?ticket reopen @Member`. Use `?movequeue 3 1` to reorder upcoming tracks.

Who Knows rechecks current participation before posting and shows Discord display names in server rankings. Album metadata can supply real artwork when recent-track data supplies a placeholder. The fm footer shows artist scrobbles. Ticket administrators can restore up to ten reviewed, suspended members after reopening.

## 2026.11.28.2 — Final UI polish

Now-playing cards show artist and track play counts with a state-aware Love toggle. Who Knows keeps its Actualic-only opt-in scope and provides an import hint when empty. Help uses Components V2 and paginates keyword results. Moderation shares input validation and clearer errors, with typo suggestions and explicit ID selection for ambiguous supported references.
