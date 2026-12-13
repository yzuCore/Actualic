# Maintaining Actualic

| Branch | Purpose |
| --- | --- |
| `main` | Verified production source plus repository documentation and CI. |
| `development` | Integration branch for development work and BETA testing. |
| Feature and reconciliation branches | Review branches based on their intended destination. Retain open PR branches and remove fully merged branches once their changes are accounted for. |

Branch from `development` for everyday work. For a production reconciliation or hotfix, start from `main` and compare it with a fresh sanitised VPS export. A matching version string alone cannot confirm file parity. Preserve the production OAuth and command behaviour, and exclude Sessions from production.

## Local checks

With Python 3.14 in an isolated virtual environment, install the runtime and music dependencies and run the full suite.

```sh
python -m pip install -r config/requirements.txt -r config/requirements-music.txt
python -B -m unittest discover -s tests -t .
```

Use Node.js to syntax-check changed dashboard scripts. For audio source changes, follow [the Lavalink plugin build and test procedure](audio/README.md). Keep credentials, databases, logs and service configuration out of commits, artifacts and test fixtures. Rotate any credential committed accidentally.

## Production releases

1. Verify the actual VPS release metadata, live health and sanitised source manifest. Record differences from the candidate, including repository-only documentation or CI.
2. Run the regression suite and review the diff. If the source is already running, a GitHub reconciliation can publish it without a VPS rollout.
3. Tag the verified source as `vYYYY.MM.DD.N`. Use the exact deployed version and explain changes relative to the previous stable release in the GitHub notes.
4. For an authorised VPS rollout, verify the encrypted backup, SQLite integrity and source rollback first. Use the existing release tooling and verify Discord, command registration and the affected services after restart. Check Lavalink routing before any audio change. The source rollback does not restore the plugin JAR.

GitHub Actions validates source only. VPS deployments and Cloudflare changes use their own release procedures.
