# Final major development update

## Try it in development

- `?doctor` sends a private setup report for monitoring, permissions, alerts,
  tickets, logs, starboard, SQLite, backups, audio and Last.fm. It reports
  observed service status. Use `?setup` to open the existing controls.
- `?incidents [all|moderation|security|recovery|pending] [page]` sends a
  private, administrator-only timeline. It reads recent records from the
  existing case, incident, quarantine, recovery and local moderation stores.
  `?incidentreview ID` shows a security incident and recent review notes in DM.
  In a staff-restricted channel, use `?incidentreview ID note TEXT` or
  `?incidentreview ID resolve TEXT` to record an audited decision.
- `?modreconcile JOURNAL_REF AUDIT_ENTRY_ID` confirms a new interrupted ban,
  kick or timeout using its unique marker in Discord’s audit log. It creates
  or recovers only the case and counter. The original action is never sent
  again. Older unmarked intents require review through the existing console
  journal and Discord audit log. Ambiguous cases remain open.
- `?staff configlog [ID]` shows before and after values for selected staff
  settings. Use `?staff configlog ID RESTORE` after reviewing the revision.
  New history snapshots exclude channel IDs, role grants, rules and free text.
  The current values must match the reviewed revision. Existing audit and
  configuration permissions still apply.
- `?library`, `?library save NAME`, `?library play NAME`,
  `?library favourite`, `?library delete NAME` and
  `?library history [on|off|status]` manage personal voice playback data.
  Saved playlists have up to 20 tracks. History is off by default and retains
  20 track names and timestamps when enabled. Turning history off deletes it.
  `?forgetprofile DELETE` also removes the music library. A player must already
  be active for voice library actions. Queueing a library follows the existing
  DJ restrictions. Saved recordings may become unavailable upstream.
- `?wrapped week|month|year` sends a private Last.fm recap using the opt-in
  listening index. Totals and trends describe indexed scrobbles. First-seen
  artists are based on that index, and the footer reports incomplete history
  and the last completed check. Share the DM card yourself if you want to.

Use your server’s prefix for these examples.

## Reliability and compatibility

Starboard recovery pages through up to 100 messages per attempt and saves a
cursor and upper bound. Privacy retractions resume after restart. Deleted
highlights leave a compact marker to prevent republishing, and confirmed live
posts retain the references needed for later retraction. Recovery still relies
on Discord delivering permission changes or a later visibility check.

The release console previews eligible new modules and changed Python imports
before confirmation. It merges added paths into the production manifest,
backs up changed files and the database, runs the hybrid staged test tree,
and rolls back added files and the manifest with the previous source on a
failed cutover. Diagnostics are in development `runtime/release-check.log`
with bounded output limited to test count, fixed events and test names.
Entry-point, database, production audio and Sessions changes still need a
separately reviewed release. Dynamic imports and frontend/assets outside the
source allowlist need explicit review. A production cutover is outside this
development update.

SQLite remains at schema version 1. The music library uses the existing state
table with a new per-user collection key. Configuration audit snapshots and
moderation evidence extend existing JSON records. Starboard scan fields are
optional and compatible with existing reservations. There is no bulk data
rewrite.