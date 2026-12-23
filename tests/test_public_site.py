"""Checks for the actualic.net public website in web/site.

The site is built by web/site/tools/build_site.py. These tests build it into a
temporary folder and keep it honest: the command directory must match the
bot's real command registry, contact details must match what the maintainer
chose, the Content-Security-Policy stays strict, pages load nothing from other
sites, and the status page never shows uptime it doesn't have.
"""

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "web" / "site"
TOOLS = SITE / "tools"

STRICT_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
    "connect-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)


def load_tool(name):
    spec = importlib.util.spec_from_file_location(f"actualic_site_{name}", TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = load_tool("build_site")


def site_config(**changes):
    config = json.loads((SITE / "site.json").read_text(encoding="utf-8"))
    config.update(changes)
    return config


def visible_text(markup):
    markup = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", markup)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", markup))


class BuiltSite:
    """Build the site once into a temporary folder and share it between tests."""

    def __init__(self, **changes):
        self._folder = tempfile.TemporaryDirectory()
        self.dist = Path(self._folder.name) / "dist"
        self.pages = builder.build(self.dist, config=site_config(**changes))

    def read(self, name):
        return (self.dist / name).read_text(encoding="utf-8")

    def close(self):
        self._folder.cleanup()


class SiteBuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = BuiltSite()

    @classmethod
    def tearDownClass(cls):
        cls.site.close()

    def test_easter_egg_is_image_only_and_unlisted(self):
        page = self.site.read("petergriffin.html")
        self.assertRegex(page, r'(?s)<body>\s*<img src="/assets/petergriffin.png" alt="Peter Griffin">\s*</body>')
        self.assertIn('content="noindex, nofollow, noimageindex"', page)
        for name in [*self.site.pages, "sitemap.xml"]:
            self.assertNotIn("petergriffin", self.site.read(name))

    def test_every_page_is_built(self):
        expected = {
            "404.html",
            "apps.html",
            "changelog.html",
            "commands.html",
            "faq.html",
            "features.html",
            "index.html",
            "status.html",
            "support.html",
        }
        for legal in ("terms", "privacy"):
            if (SITE / "pages" / f"{legal}.html").is_file():
                expected.add(f"{legal}.html")
        self.assertEqual(set(self.site.pages), expected)

    def test_the_eye_gallery_shows_every_real_look_and_respects_reduced_motion(self):
        from management.control_centre.eye_preferences import LOOKS

        self.assertEqual({name for name, _ in builder.EYE_LOOKS}, set(LOOKS))
        for name in ("index.html", "apps.html"):
            text = self.site.read(name)
            for picture in re.findall(r"(?s)<picture\b.*?</picture>", text):
                self.assertIn('media="(prefers-reduced-motion: reduce)"', picture)
                still, moving = re.search(r'srcset="/([^"]+)"', picture)[1], re.search(r'src="/([^"]+)"', picture)[1]
                self.assertTrue((self.site.dist / still).is_file() and (self.site.dist / moving).is_file(), picture)
            for image in re.findall(r"<img\b[^>]*>", text):
                self.assertRegex(image, r'\salt="[^"]*" width="\d+" height="\d+"')

    def test_headers_keep_the_strict_policy(self):
        headers = self.site.read("_headers")
        expected = STRICT_POLICY.replace(
            "connect-src 'self';",
            "connect-src 'self' https://actualic-pulse-prod.actualic-pulse-cloud.workers.dev;",
        )
        self.assertIn(f"Content-Security-Policy: {expected}\n", headers)
        for header in (
            "X-Content-Type-Options: nosniff",
            "Referrer-Policy: strict-origin-when-cross-origin",
            "Cross-Origin-Opener-Policy: same-origin",
            "X-Frame-Options: DENY",
        ):
            self.assertIn(header, headers)

    def test_pages_load_nothing_from_other_sites(self):
        for name in self.site.pages:
            text = self.site.read(name)
            with self.subTest(page=name):
                self.assertNotRegex(text, r'<(?:script|img|iframe|source)\b[^>]*\ssrc="(?:https?:)?//')
                for tag in re.findall(r"<link\b[^>]*>", text):
                    if 'rel="canonical"' not in tag:
                        self.assertNotRegex(tag, r'href="(?:https?:)?//')
                self.assertNotRegex(text, r"<style\b|\sstyle=|\son[a-z]+=")
                self.assertNotIn("@import", text)
        for path in (self.site.dist / "assets").glob("*.css"):
            css = path.read_text(encoding="utf-8")
            with self.subTest(stylesheet=path.name):
                self.assertNotIn("@import", css)
                self.assertNotIn("@font-face", css)
                self.assertNotRegex(css, r"url\(\s*['\"]?(?:https?:)?//")

    def test_pages_have_one_heading_and_their_own_metadata(self):
        for name in self.site.pages:
            text = self.site.read(name)
            with self.subTest(page=name):
                self.assertEqual(len(re.findall(r"<h1\b", text)), 1)
                self.assertIn('<html lang="en-GB">', text)
                self.assertIn('<a class="skip-link" href="#main">', text)
                self.assertIn('<main id="main"', text)
                self.assertRegex(text, r'<meta name="description" content="[^"]{20,}">')
                if name == "404.html":
                    self.assertIn('<meta name="robots" content="noindex">', text)
                    self.assertNotIn('rel="canonical"', text)
                else:
                    slug = name.removesuffix(".html")
                    url = "https://actualic.net/" if slug == "index" else f"https://actualic.net/{slug}"
                    self.assertIn(f'<link rel="canonical" href="{url}">', text)
                    self.assertIn(f'<meta property="og:url" content="{url}">', text)

    def test_sitemap_and_robots_list_only_public_pages(self):
        sitemap = self.site.read("sitemap.xml")
        urls = re.findall(r"<loc>([^<]+)</loc>", sitemap)
        self.assertIn("https://actualic.net/", urls)
        self.assertIn("https://actualic.net/commands", urls)
        self.assertNotIn("https://actualic.net/404", urls)
        self.assertEqual(len(urls), len(self.site.pages) - 1)
        self.assertEqual(
            self.site.read("robots.txt"),
            "User-agent: *\nAllow: /\n\nSitemap: https://actualic.net/sitemap.xml\n",
        )
        manifest = json.loads(self.site.read("site.webmanifest"))
        self.assertEqual(manifest["name"], "Actualic")
        self.assertTrue(all(icon["src"].startswith("/") for icon in manifest["icons"]))

    def test_contact_and_invite_details_are_the_chosen_ones(self):
        config = site_config()
        self.assertEqual(config["email"], "actualic@proton.me")
        self.assertEqual(config["support_server"], "https://discord.gg/MzY8UuR2RN")
        self.assertEqual(config["source_code"], "https://github.com/yzuCore/Actualic")
        self.assertEqual(
            config["invite_url"], "https://discord.com/oauth2/authorize?client_id=1547018483940982844"
        )
        for name in self.site.pages:
            text = self.site.read(name)
            with self.subTest(page=name):
                self.assertIn('href="mailto:actualic@proton.me"', text)
                self.assertIn('href="https://discord.gg/MzY8UuR2RN"', text)
                # The invite uses the permissions set in the Developer Portal, never Administrator.
                self.assertNotRegex(text, r"permissions=8\b")
                for address in re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", visible_text(text)):
                    self.assertEqual(address, "actualic@proton.me")

    def test_status_page_uses_the_production_feed_without_inventing_uptime(self):
        status = self.site.read("status.html")
        feed = "https://actualic-pulse-prod.actualic-pulse-cloud.workers.dev/pulse.json"
        self.assertIn(f'data-feed="{feed}"', status)
        self.assertIn("Checking production status", status)
        self.assertNotIn("Live status isn't connected yet", status)
        self.assertNotRegex(visible_text(status), r"\d+(?:\.\d+)?\s*%")

    def test_status_page_hides_every_figure_until_it_is_measured(self):
        status = self.site.read("status.html")
        for name in ("facts", "services", "days", "speed", "interruptions", "history"):
            with self.subTest(section=name):
                self.assertRegex(status, rf"<(?:dl|section)\b[^>]*\bdata-status-{name}\b[^>]*\bhidden\b")
        self.assertEqual(
            re.findall(r'data-status-service="(\w+)" data-state="(\w+)"', status),
            [(name, "unknown") for name in ("bot", "dashboard", "verification", "discord")],
        )

    def test_pages_do_not_invent_numbers_or_praise(self):
        commands = json.loads((SITE / "data" / "commands.json").read_text(encoding="utf-8"))
        for name in self.site.pages:
            # Product previews are labelled example data; everything else must be real.
            markup = re.sub(r"(?is)<figure\b.*?</figure>", " ", self.site.read(name))
            markup = re.sub(r'(?is)<article class="case-card".*?</article>', " ", markup)
            text = visible_text(markup)
            with self.subTest(page=name):
                self.assertNotRegex(
                    text, r"(?i)\b\d[\d,.]*\s*[km+]?\+?\s*(?:servers|guilds|users|communities)\b"
                )
                self.assertNotRegex(text, r"(?i)trusted by|testimonial|five stars|★★|99\.\d+\s*%")
                for count in re.findall(r"\b(\d+) commands\b", text):
                    self.assertIn(int(count), {commands["total"], len(commands["commands"])})
        home = self.site.read("index.html")
        for preview in re.findall(r"(?is)<figure\b.*?</figure>", home):
            self.assertIn("example", preview.casefold())

    def test_build_refuses_to_clear_an_unrelated_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "important"
            target.mkdir()
            keep = target / "keep.txt"
            keep.write_text("keep", encoding="utf-8")
            with self.assertRaises(builder.BuildError):
                builder.build(target, config=site_config())
            self.assertEqual(keep.read_text(encoding="utf-8"), "keep")


class StatusFeedTests(unittest.TestCase):
    def test_unconfigured_page_explains_why_status_is_missing(self):
        site = BuiltSite(status_feed=None)
        try:
            self.assertIn('data-feed=""', site.read("status.html"))
            self.assertIn("Live status isn't connected yet", site.read("status.html"))
        finally:
            site.close()

    def test_an_https_feed_is_the_only_extra_connection(self):
        site = BuiltSite(status_feed="https://status.example.test/pulse.json")
        try:
            headers = site.read("_headers")
            self.assertIn("connect-src 'self' https://status.example.test;", headers)
            self.assertIn('data-feed="https://status.example.test/pulse.json"', site.read("status.html"))
        finally:
            site.close()

    def test_a_feed_that_is_not_https_adds_no_connection(self):
        self.assertIn("connect-src 'self';", builder.headers_file(site_config(status_feed="http://plain.example.test/x")))
        self.assertIn("connect-src 'self';", builder.headers_file(site_config(status_feed="/status.json")))

    def test_status_script_only_accepts_the_pulse_shape(self):
        script = (SITE / "static" / "status.js").read_text(encoding="utf-8")
        self.assertIn('if (!page || !feed) return;', script)
        self.assertIn('credentials: "omit"', script)
        self.assertIn("AbortSignal.timeout(", script)
        self.assertIn('const LABELS = ["24 hours", "7 days", "30 days"];', script)
        self.assertIn("STALE_MINUTES = 15", script)
        # 2,509 good checks out of 2,510 must not read as 100%.
        self.assertIn("Math.floor((10000 * up) / total)", script)
        self.assertNotIn("toFixed(", script)
        # Text from the feed is only ever set as text, never parsed as markup.
        self.assertNotRegex(script, r"innerHTML|outerHTML|insertAdjacentHTML|document\.write")


class OutputCheckTests(unittest.TestCase):
    def check(self, markup, extra=None):
        with tempfile.TemporaryDirectory() as folder:
            dist = Path(folder)
            (dist / "index.html").write_text(markup, encoding="utf-8")
            for name, text in (extra or {}).items():
                (dist / name).write_text(text, encoding="utf-8")
            return builder.check_output(dist)

    def test_page_with_working_links_passes_the_output_check(self):
        self.assertEqual(
            self.check('<a href="/">Home</a><a href="/faq#x">FAQ</a>', {"faq.html": '<p id="x"></p>'}),
            ["faq.html", "index.html"],
        )

    def test_problems_fail_the_build(self):
        cases = {
            "inline style": "<p style='color:red'>x</p>",
            "style element": "<style>p{}</style>",
            "handler": '<button onclick="x()">x</button>',
            "inline script": "<script>alert(1)</script>",
            "external script": '<script src="https://cdn.example.test/x.js"></script>',
            "protocol-relative image": '<img src="//cdn.example.test/x.png" alt="">',
            "external stylesheet": '<link rel="stylesheet" href="https://fonts.example.test/x.css">',
            "broken link": '<a href="/missing">x</a>',
            "missing anchor": '<a href="#nowhere">x</a>',
        }
        for label, markup in cases.items():
            with self.subTest(label), self.assertRaises(builder.BuildError):
                self.check(markup)

    def test_page_templates_reject_unknown_commands_and_values(self):
        context = {"commands_by_name": {"ban": {}}, "values": {"email": "actualic@proton.me"}}
        self.assertIn('href="/commands#cmd-ban"', builder.render_tokens("{{ cmd:ban }}", context))
        for template in ("{{ cmd:not-a-command }}", "{{ unknown_value }}", "{{ email:extra }}"):
            with self.subTest(template), self.assertRaises(builder.BuildError):
                builder.render_tokens(template, context)


class CommandDirectoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads((SITE / "data" / "commands.json").read_text(encoding="utf-8"))

    def test_directory_matches_the_bot_registry(self):
        # A separate interpreter keeps the exporter's cogs out of this test run's bot object.
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                "import asyncio, sys; sys.path.insert(0, 'web/site/tools'); import export_commands as e; "
                "sys.stdout.reconfigure(encoding='utf-8'); sys.stdout.write(e.render(asyncio.run(e.collect())))",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout,
            (SITE / "data" / "commands.json").read_text(encoding="utf-8"),
            "commands.json is out of date: run py -3.14 web/site/tools/export_commands.py",
        )

    def test_directory_covers_background_cogs_and_their_context_menus(self):
        directory = json.loads((SITE / "data" / "commands.json").read_text(encoding="utf8"))
        names = {entry["name"] for entry in directory["commands"]}
        self.assertTrue({"chatbackup", "giveaway", "recovermessages", "quote", "suggest"} <= names)
        menus = {entry["name"] for entry in directory["app_commands"] if entry["type"] == "message"}
        self.assertIn("Quote message", menus)

    def test_counts_and_categories_add_up(self):
        def count(entries):
            return sum(1 + count(entry.get("subcommands", ())) for entry in entries)

        self.assertEqual(self.data["total"], count(self.data["commands"]))
        self.assertEqual(self.data["prefix"], "?")
        names = [entry["name"] for entry in self.data["commands"]]
        self.assertEqual(len(names), len(set(names)))
        for entry in self.data["commands"]:
            with self.subTest(command=entry["name"]):
                self.assertIn(entry["category"], self.data["categories"])
                self.assertTrue(entry["description"].strip())
                for child in entry.get("subcommands", ()):
                    self.assertTrue(child["name"].startswith(entry["name"] + " "))

    def test_pages_only_link_to_real_commands(self):
        known = builder.command_index(self.data)
        for path in (SITE / "pages").glob("*.html"):
            for name in re.findall(r"\{\{\s*cmd:([^}]+?)\s*\}\}", path.read_text(encoding="utf-8")):
                with self.subTest(page=path.name, command=name):
                    self.assertIn(name, known)


def source(path):
    return (ROOT / path).read_text(encoding="utf-8")


class LegalPagesTests(unittest.TestCase):
    """The Terms and Privacy pages must match the chosen details and what the code really does."""

    @classmethod
    def setUpClass(cls):
        cls.site = BuiltSite()
        cls.privacy = visible_text(cls.site.read("privacy.html"))
        cls.terms = visible_text(cls.site.read("terms.html"))

    @classmethod
    def tearDownClass(cls):
        cls.site.close()

    def test_pages_are_published_and_linked_everywhere(self):
        self.assertIn("privacy.html", self.site.pages)
        self.assertIn("terms.html", self.site.pages)
        sitemap = self.site.read("sitemap.xml")
        for slug in ("terms", "privacy"):
            self.assertIn(f"<loc>https://actualic.net/{slug}</loc>", sitemap)
        for name in self.site.pages:
            with self.subTest(page=name):
                text = self.site.read(name)
                self.assertIn('<a href="/terms">Terms of Service</a>', text)
                self.assertIn('<a href="/privacy">Privacy Policy</a>', text)

    def test_pages_carry_the_chosen_details(self):
        updated = builder.date.fromisoformat(site_config()["legal_updated"])
        stamp = f"Last updated {builder.long_date(updated)}"
        for text in (self.privacy, self.terms):
            self.assertIn(stamp, text)
            self.assertIn("actualic@proton.me", text)
            self.assertIn("at least 13, or the minimum age to use Discord in your country if that's higher", text)
            self.assertIn("parent or guardian's permission", text)
            self.assertNotRegex(text, r"(?i)lorem|todo|tbd|\[(?:name|address|company)\]|\{\{")
        self.assertIn("Information Commissioner's Office", self.privacy)
        self.assertIn("Discord's Terms of Service and Community Guidelines", self.terms)
        # The controller is named only as Actualic; no invented company, address or person.
        self.assertNotRegex(self.privacy + self.terms, r"\b(?:Ltd|Limited|LLC|PLC|GmbH|Registered office|Company number)\b")

    def test_self_service_commands_exist(self):
        known = builder.command_index(json.loads((SITE / "data" / "commands.json").read_text(encoding="utf-8")))
        for name in ("mydata", "forgetprofile", "fmlogin", "fmlogout", "fmindex"):
            self.assertIn(name, known)

    def test_retention_claims_match_the_code(self):
        claims = {
            # Claim on the page: code that makes it true.
            "Earlier versions of a changed reason are kept for 365 days": (
                "database/cases.py", "CASE_HISTORY_RETENTION_DAYS = 365"),
            "from 7 to 365 days (90 days by default)": ("security/ops_policy.py", "integer(patch, 7, 365)"),
            "Daily activity counts Up to 90 days": ("community/retention.py", "now // 86400 - 89"),
            "Server insights 31 days": ("community/activity_insights.py", "// 3600 - 744"),
            "From 1 to 60 minutes": ("community/privacy.py", "60 <= seconds <= 3600"),
            "up to 365 days, or with no time limit": ("security/recovery_store.py", "maximum=365"),
            "Automatic backups are kept for 7 days": ("database/database_backups.py", "group[:-7]"),
            "a sign-in session cookie that lasts an hour": ("dashboard/auth.py", 'cookie(response, "actualic", sid, 3600)'),
            'the basic "identify" permission': ("dashboard/auth.py", 'scope="identify"'),
        }
        for claim, (path, code) in claims.items():
            with self.subTest(claim=claim):
                self.assertIn(claim, self.privacy)
                self.assertIn(code, source(path))
        self.assertIn('.get("retention", 90)', source("security/operations.py"))

    def test_off_by_default_claims_match_the_code(self):
        # Snipe: a server with no saved choice counts as disabled.
        self.assertIn("self.disabled.get(str(guild_id), True)", source("community/snipe.py"))
        # Insights only count when the owner has set them to exactly True.
        self.assertIn('.get("insights") is True', source("community/activity_insights.py"))
        # Automatic message copies need the member's own consent record.
        self.assertRegex(source("security/recovery_store.py"), r"automatic\s+and not db\.execute\(\s+\"SELECT 1 FROM recovery_message_consent")
        # The dashboard drops Discord's access token after reading the user ID.
        auth = source("dashboard/auth.py")
        self.assertNotRegex(auth, r"sessions\[sid\] = \([^)]*access")

    def test_chat_backup_default_matches_the_approved_wording(self):
        code = source("security/chat_backup_store.py")
        for claim, proof in {
            "This is off unless the server owner turns it on.": "a start still to come was never anyone's choice",
            "Copies are encrypted and kept for up to 30 days.": "KEEP_DAYS = 30",
        }.items():
            self.assertIn(claim, self.privacy)
            self.assertIn(proof, code)
        self.assertIn("Actualic posts a notice when it starts, and nothing sent before that is saved.", self.privacy)
        self.assertNotIn("check_default", source("security/chat_backup.py"))

    def test_forgetprofile_erases_what_the_policy_lists(self):
        erase = source("community/privacy.py").split("def erase_profile", 1)[1].split("\ndef ", 1)[0]
        for stored in (
            "clear_index",  # listening history
            "recovery_messages",
            "recovery_message_consent",
            "forget_chat_backup",
            "forget_verification_reviews",
            "application_pending",
            "activity",
            "user_data.json",
            ".lastfm_sessions.json",
            "lastfm_settings.json",
            "music_library.json",
            "passport.json",
            "birthdays.json",
            "confessions.json",  # the link to confession authors
            "scam_reports",
        ):
            self.assertIn(stored, erase)
        self.assertIn(
            "erases your Last.fm link and preferences, listening history, music library, passport, birthday, "
            "saved messages, chat backup copies, XP, application answers, scam link reports and the link between you and any confessions",
            self.privacy,
        )


class ChangelogTests(unittest.TestCase):
    def test_releases_are_production_versions_newest_first(self):
        data = json.loads((SITE / "data" / "changelog.json").read_text(encoding="utf-8"))
        versions = [release["version"] for release in data["releases"]]
        self.assertTrue(versions)
        self.assertEqual(len(versions), len(set(versions)))
        for release in data["releases"]:
            with self.subTest(version=release["version"]):
                self.assertRegex(release["version"], r"^\d{4}\.\d{2}\.\d{2}\.\d+$")
                self.assertTrue(release["title"].strip())
                self.assertTrue(release["description"].strip())
                builder.release_date(release["version"])
        key = [tuple(int(part) for part in version.split(".")) for version in versions]
        self.assertEqual(key, sorted(key, reverse=True))


def public_commands():
    def walk(entries):
        for entry in entries:
            yield entry
            yield from walk(entry.get("subcommands", ()))

    return walk(json.loads((ROOT / "web/site/data/commands.json").read_text(encoding="utf-8"))["commands"])


class CommandExampleTests(unittest.TestCase):
    def test_every_command_with_options_has_a_working_example(self):
        for entry in public_commands():
            with self.subTest(command=entry["name"]):
                if re.search(r"[<\[]", entry["usage"]):
                    self.assertTrue(entry["example"], "Add one to core/command_examples.py.")
                if entry["example"]:
                    words = entry["example"].removeprefix("?").split()
                    names = [entry["name"], *entry["aliases"]]
                    parent, _, _ = entry["name"].rpartition(" ")
                    typed = " ".join(words[:len(entry["name"].split())])
                    self.assertTrue(typed in names or parent == "" and entry.get("subcommands") or typed.split()[-1] == entry["name"].split()[-1],
                                    f"{entry['example']} runs a different command.")


if __name__ == "__main__":
    unittest.main()
