import io
import json
import subprocess
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from management import cli, release_record


def run(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class ReleaseRecordTests(unittest.TestCase):
    def setUp(self):
        self.scratch = TemporaryDirectory()
        base = Path(self.scratch.name)
        self.remote, self.repo = base / "remote.git", base / "repo"
        run(base, "init", "--quiet", "--bare", "-b", "main", str(self.remote))
        run(base, "init", "--quiet", "-b", "main", str(self.repo))
        for key, value in (("user.name", "yzuCore"), ("user.email", "123+yzuCore@users.noreply.github.com")):
            run(self.repo, "config", key, value)
        self.write({"bot.py": "print('v1')\n", "management/source-manifest.txt": "bot.py\nconfig/release_notes.json\n"
                    "sessions/secret.py\n", "sessions/secret.py": "x\n"}, "2026.12.01.1", "First release")
        run(self.repo, "remote", "add", "origin", str(self.remote))
        run(self.repo, "push", "--quiet", "origin", "main")
        run(self.repo, "checkout", "--quiet", "-b", "development")
        self.release = self.write({"bot.py": "print('v2')\n"}, "2026.12.02.1", "Release notes for 2026.12.02.1")
        self.write({"bot.py": "print('v3 in testing')\n"}, "2026.12.02.2-dev", "Newer development work")

    def tearDown(self):
        self.scratch.cleanup()

    def write(self, files, version, message):
        for name, text in {**files, "config/release_notes.json": json.dumps({"version": version}, indent=2)}.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        run(self.repo, "add", "-A")
        run(self.repo, "commit", "--quiet", "-m", message)
        return run(self.repo, "rev-parse", "HEAD")

    def record(self, *extra):
        out = io.StringIO()
        code = cli.main(["release", "record", "2026.12.02.1", *extra], out=out)
        return code, out.getvalue()

    def test_dry_run_changes_nothing(self):
        result, _ = release_record.plan("2026.12.02.1", root=self.repo)
        self.assertEqual(result.commit, self.release)
        self.assertEqual(len(result.steps), 2)
        before = run(self.remote, "rev-parse", "main")
        with unittest.mock.patch.object(release_record, "repository", return_value=self.repo), \
                unittest.mock.patch("management.release_diff.repository", return_value=self.repo):
            code, text = self.record("--commit", self.release)
        self.assertEqual(code, 0)
        self.assertIn("Dry run", text)
        self.assertEqual(run(self.remote, "rev-parse", "main"), before)
        self.assertEqual(run(self.repo, "tag"), "")

    def test_release_refuses_to_publish_with_a_non_noreply_identity(self):
        result, root = release_record.plan("2026.12.02.1", root=self.repo)
        before = run(self.remote, "rev-parse", "main")
        run(self.repo, "config", "user.email", "fixture@example.invalid")
        with self.assertRaisesRegex(RuntimeError, "GitHub noreply"):
            release_record.merge_and_tag(result, root, push=True)
        self.assertEqual(run(self.remote, "rev-parse", "main"), before)

    def test_merges_the_release_not_newer_work_and_tags_it(self):
        result, root = release_record.plan("2026.12.02.1", root=self.repo)
        head = release_record.merge_and_tag(result, root, push=True)
        self.assertEqual(run(self.remote, "rev-parse", "main"), head)
        self.assertEqual(run(self.remote, "rev-parse", "v2026.12.02.1^{commit}"), head)
        self.assertEqual(run(self.repo, "show", f"{head}:bot.py"), "print('v2')")
        self.assertEqual(run(self.repo, "rev-parse", "--abbrev-ref", "HEAD"), "development")
        self.assertEqual(run(self.repo, "log", "-1", "--format=%an", head), "yzuCore")
        again, _ = release_record.plan("2026.12.02.1", root=self.repo)
        self.assertEqual(again.steps, [])

    def test_a_local_record_never_drops_unpublished_commits_from_main(self):
        run(self.repo, "checkout", "--quiet", "main")
        kept = self.write({"notes.txt": "not pushed yet\n"}, "2026.12.01.1", "Unpublished work")
        run(self.repo, "checkout", "--quiet", "development")
        result, root = release_record.plan("2026.12.02.1", root=self.repo)
        with self.assertRaisesRegex(RuntimeError, "would drop them"):
            release_record.merge_and_tag(result, root)
        self.assertEqual(run(self.repo, "rev-parse", "main"), kept)
        self.assertEqual(run(self.repo, "tag"), "")
        head = release_record.merge_and_tag(result, root, push=True)
        self.assertEqual(run(self.remote, "rev-parse", "main"), head)
        self.assertEqual(run(self.repo, "rev-parse", "main"), kept)

    def test_a_local_record_moves_main_forward(self):
        result, root = release_record.plan("2026.12.02.1", root=self.repo)
        before = run(self.repo, "rev-parse", "main")
        head = release_record.merge_and_tag(result, root)
        self.assertEqual(run(self.repo, "rev-parse", "main"), head)
        run(self.repo, "merge-base", "--is-ancestor", before, head)

    def test_a_refused_push_leaves_no_tag_behind(self):
        result, root = release_record.plan("2026.12.02.1", root=self.repo)
        hook = self.remote / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
        hook.chmod(0o755)
        before = run(self.remote, "rev-parse", "main")
        with self.assertRaises(RuntimeError):
            release_record.merge_and_tag(result, root, push=True)
        self.assertEqual(run(self.remote, "rev-parse", "main"), before)
        self.assertEqual(run(self.repo, "tag"), "")

    def test_refuses_development_versions_and_unknown_ones(self):
        self.assertIn("isn't a production version", release_record.plan("2026.12.02.2-dev", root=self.repo)[0].problem)
        self.assertIn("No commit", release_record.plan("2026.12.09.1", root=self.repo)[0].problem)

    def test_refuses_when_main_holds_a_production_fix(self):
        run(self.repo, "checkout", "--quiet", "main")
        self.write({"bot.py": "print('hotfix only on main')\n"}, "2026.12.01.1", "Production hotfix")
        run(self.repo, "push", "--quiet", "origin", "main")
        run(self.repo, "checkout", "--quiet", "development")
        result, root = release_record.plan("2026.12.02.1", root=self.repo)
        before = run(self.remote, "rev-parse", "main")
        with self.assertRaises(RuntimeError):
            release_record.merge_and_tag(result, root, push=True)
        self.assertEqual(run(self.remote, "rev-parse", "main"), before)
        self.assertEqual(run(self.repo, "tag"), "")

    def test_fills_a_folder_backs_up_and_deletes_nothing(self):
        folder, backups = Path(self.scratch.name) / "Dropbox", Path(self.scratch.name) / "backups"
        (folder / "config").mkdir(parents=True)
        (folder / "bot.py").write_bytes(b"old\n")
        (folder / "config/.env").write_text("kept\n", encoding="utf-8")
        added, would_replace = release_record.fill_folder(self.repo, self.release, folder, backups, dry=True)
        self.assertEqual((added, would_replace), (["config/release_notes.json", "management/source-manifest.txt"],
                                                  ["bot.py"]))
        self.assertEqual((folder / "bot.py").read_bytes(), b"old\n")
        self.assertFalse(backups.exists())
        written, replaced, backup = release_record.fill_folder(self.repo, self.release, folder, backups)
        self.assertEqual((folder / "bot.py").read_text(encoding="utf-8"), "print('v2')\n")
        self.assertEqual((folder / "config/.env").read_text(encoding="utf-8"), "kept\n")
        self.assertFalse((folder / "sessions").exists())
        self.assertEqual(replaced, 1)
        with zipfile.ZipFile(backup) as bundle:
            self.assertEqual(bundle.read("bot.py"), b"old\n")
        self.assertEqual(release_record.fill_folder(self.repo, self.release, folder, backups)[:2], (0, 0))


import unittest.mock  # noqa: E402

if __name__ == "__main__":
    unittest.main()
