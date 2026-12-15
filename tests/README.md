# Tests

Each file covers one feature and says which in its first line. Each test is named after what it proves, so a failure
reads like a sentence: `test_ticket_room_is_private_and_opens_only_once`.

Run everything:

```powershell
py -3.14 -B -m unittest discover -s tests -t .
```

Run one file:

```powershell
py -3.14 -B -m unittest tests.test_tickets
```

`scripts/ci-local.ps1` runs everything GitHub checks, including coverage.

## Where things are

- `support.py` is a stand-in Discord server with members, roles and channels.
- `fixtures.py` has ready-made starting points: an empty data folder (`TempFolderCase`), a bot with the community
  features (`CommunityCase`), the protection service (`ProtectionCase`) and Last.fm (`LastFmCase`).
- `storage/` covers the database, and `operator_checks/` covers release tools that run on a PC.

## Adding a test

- Put it in the file for that feature. Don't name a file after a date or an update.
- Name it after the result people would notice, not the function it calls.
- Keep it under 60 lines. If it checks several things, split it and share the set-up.
- `test_readable_tests.py` checks these rules.
