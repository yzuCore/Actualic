# Contributing to Actualic

- **Something's broken, or you have an idea:** [open an issue](https://github.com/yzuCore/Actualic/issues/new/choose).
- **You want to change the code:** open an issue first, so nobody does the same work twice. Then run the [local checks](#local-checks) and send a pull request.
- **You found a security problem:** [report it privately](.github/SECURITY.md).

The rest of this page is for maintainers.

## Branches

| Branch | Purpose |
| --- | --- |
| `main` | Verified production source plus repository documentation and CI. |
| `development` | Integration branch for development work and BETA testing. |
| Feature and reconciliation branches | Review branches based on their intended destination. Retain open PR branches and remove fully merged branches once their changes are accounted for. |

Branch from `development` for everyday work. For a production reconciliation or hotfix, start from `main` and compare it with a fresh sanitised VPS export. A matching version string alone cannot confirm file parity. Preserve the production OAuth and command behaviour, and exclude Sessions from production.

## Sharing work

1. Use the same Git repository. Fetch the destination branch and check the current checkout and pending files before editing. Keep one active writer per branch. For overlapping work, use separate branches and review the diff before merging.
2. Hand over a branch and commit, the files or features still in progress, exact checks run and any failing or live-only checks. Commit unfinished work to a labelled private branch when another contributor needs to take over.
3. Run the GitHub regression workflow for the integration branch and review the public source export before promotion. Reconcile release commits back into `development` so the next update starts from the same baseline.

## Local checks

With Python 3.14 in an isolated virtual environment, install the runtime and music dependencies and run the full suite.

```sh
python -m pip install -r config/requirements.txt -r config/requirements-music.txt
python -B -m unittest discover -s tests -t .
```

Storage tests live in `tests/storage/` and local release tests in `tests/operator/`. Keep the subsystem packages importable so the release test inventory can discover them. Run the [offline app build](ecosystem/README.md) when changing ecosystem tools.

Use Node.js to syntax-check changed dashboard scripts. For audio source changes, follow [the Lavalink plugin build and test procedure](audio/README.md). Keep credentials, databases, logs and service configuration out of commits, artifacts and test fixtures. Rotate any credential committed accidentally.

## Production releases

1. Verify the actual VPS release metadata, live health and sanitised source manifest. Record differences from the candidate, including repository-only documentation or CI.
2. Run the regression suite and review the diff. If the source is already running, a GitHub reconciliation can publish it without a VPS rollout.
3. Tag the verified source as `vYYYY.MM.DD.N`. Use the exact deployed version and explain changes relative to the previous stable release in the GitHub notes.
4. For an authorised VPS rollout, verify the encrypted backup, SQLite integrity and source rollback first. Use the existing release tooling and verify Discord, command registration and the affected services after restart. Check Lavalink routing before any audio change. The source rollback does not restore the plugin JAR.
5. Stage the sanitised public export against the public branch before pushing it. Preserve the public README and visual assets, the self-hosting launchers and any public-only fixes. Review removals as well as additions and run the affected tests against the final public tree.

GitHub Actions validates source only. VPS deployments and Cloudflare changes use their own release procedures.

Website changes are tried on [beta.actualic.net](https://beta.actualic.net) first, so things there may change or break.
