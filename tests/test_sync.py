"""Offline integration tests with real Git commits and simulated LeetCode responses."""

import json
import os
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import sync_leetcode as sync


def response(data, status=200):
    return Mock(status_code=status, headers={}, json=Mock(return_value=data))


def row(sid, slug="two-sum", lang="cpp", status="Accepted"):
    return {"id": str(sid), "title_slug": slug, "lang": lang, "status_display": status}


class SyncTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        self.source = Path(directory.name) / "automation"
        self.destination = Path(directory.name) / "destination"
        self.source.mkdir()
        self.destination.mkdir()
        os.chdir(self.destination)
        self.enterContext(patch.object(sync, "ROOT", self.source))
        self.sleep = self.enterContext(patch.object(sync.time, "sleep"))
        self.session = self.enterContext(sync.requests.Session())
        self.session.request = Mock()
        self.api = sync.LeetCode(self.session, "fake", "fake")
        self.rows = []
        self.timestamps = {9: 100, 10: 100}
        self.session.request.side_effect = self.respond
        sync.git("init", "-q", "-b", "main")
        sync.git("config", "user.name", "Test")
        sync.git("config", "user.email", "test@example.org")
        sync.git("config", "commit.gpgsign", "false")
        sync.git("commit", "--allow-empty", "-m", "initial")

    def respond(self, method, url, **kwargs):
        if method == "GET":
            params = kwargs["params"]
            start = params["offset"]
            end = start + params["limit"]
            return response(
                {"submissions_dump": self.rows[start:end], "has_next": end < len(self.rows)}
            )
        variables = kwargs["json"]["variables"]
        if kwargs["json"]["query"] == sync.SESSION:
            return response({"data": {"userStatus": {"isSignedIn": True}}})
        if "titleSlug" in variables:
            slug = variables["titleSlug"]
            number, title = ("1", "Two Sum") if slug == "two-sum" else ("42", "Trapping Rain Water")
            return response(
                {
                    "data": {
                        "question": {
                            "questionFrontendId": number,
                            "title": title,
                            "titleSlug": slug,
                            "difficulty": "Easy",
                        }
                    }
                }
            )
        sid = variables["submissionId"]
        return response(
            {
                "data": {
                    "submissionDetails": {
                        "timestamp": self.timestamps.get(sid, sid),
                        "code": f"// code {sid}\n",
                        "runtimeDisplay": "3 ms",
                        "runtimePercentile": 94.12,
                        "memoryDisplay": "14.1 MB",
                        "memoryPercentile": 78.45,
                    }
                }
            }
        )

    def test_separate_destination(self):
        sync.git("init", "-q", "-b", "main", str(self.source))
        sync.git("init", "-q", "--bare", "../remote.git")
        sync.git("remote", "add", "origin", "../remote.git")
        self.rows = [row(123)]
        os.chdir(self.source)
        with (
            patch("sys.argv", ["sync_leetcode.py", "--destination", "../destination"]),
            patch.dict(os.environ, {"TARGET_LANGUAGE": "cpp", "LOOKBACK_LIMIT": "20"}),
            patch.object(sync, "LeetCode", return_value=self.api),
        ):
            sync.main()
        self.assertEqual(Path.cwd(), self.destination)
        sync.git("push", "-q", "origin", "HEAD:refs/heads/main")
        self.assertEqual(
            sync.git("ls-tree", "-r", "--name-only", "origin/main").splitlines(),
            ["cpp/#1 - TwoSum.cpp", "sync_state.json"],
        )
        self.assertEqual(sync.git("-C", str(self.source), "status", "--porcelain"), "")
        self.assertEqual(sync.git("-C", str(self.source), "branch", "--list"), "")
        with (
            patch("sys.argv", ["sync_leetcode.py", "--destination", str(self.source)]),
            self.assertRaisesRegex(sync.SyncError, "separate solutions checkout"),
        ):
            sync.main()

    def test_history(self):
        self.rows = (
            [
                row(9),
                row(55, "trapping-rain-water"),
                row(500, lang="java"),
                row(600, status="Wrong Answer"),
            ]
            + [row(12, lang="python3")] * 16
            + [row(10), row(700)]
        )
        sync.sync(self.api, "cpp", 21, True)
        self.assertFalse(sync.STATE.exists())
        self.assertFalse(Path("cpp").exists())
        sync.sync(self.api, "cpp", 21, False)
        self.assertEqual(
            sync.git("log", "-2", "--format=%s").splitlines(),
            [
                "feat(leetcode): add #1 - TwoSum (cpp)",
                "feat(leetcode): add #42 - TrappingRainWater (cpp)",
            ],
        )
        self.assertEqual(list(json.loads(sync.git("show", "HEAD~:sync_state.json"))["cpp"]), ["42"])
        path = Path("cpp/#1 - TwoSum.cpp")
        self.assertTrue(path.read_text().endswith("// code 10\n"))
        head = sync.git("rev-parse", "HEAD")
        sync.sync(self.api, "cpp", 21, False)
        self.assertEqual(sync.git("rev-parse", "HEAD"), head)
        self.rows = [row(101)]
        sync.sync(self.api, "cpp", 20, False)
        self.assertEqual(
            sync.git("log", "-1", "--format=%B").strip(),
            """refactor(leetcode): update #1 - TwoSum (cpp)

- Problem: #1 - Two Sum (Easy)
- Language: cpp
- Runtime: 3 ms (beats 94.12%) | Memory: 14.1 MB (beats 78.45%)
- Submission ID: 10 -> 101
- Submitted At: 1970-01-01 00:01:41 UTC
- URL: [https://leetcode.com/problems/two-sum/](https://leetcode.com/problems/two-sum/)""",
        )
        self.assertEqual(
            set(sync.git("diff", "--name-only", "HEAD~", "HEAD").splitlines()),
            {str(path), "sync_state.json"},
        )
        self.assertIn("// code 101", path.read_text())
        self.assertEqual(sync.git("status", "--porcelain"), "")

    def test_latest_date_across_pages_and_runs(self):
        # Deliberately use an older submission with a larger ID and out-of-order pages.
        self.timestamps = {
            900: int(datetime(2025, 12, 31, 23, 59, tzinfo=UTC).timestamp()),
            100: int(datetime(2026, 1, 1, 0, 1, tzinfo=UTC).timestamp()),
            200: int(datetime(2026, 12, 15, 8, 30, tzinfo=UTC).timestamp()),
        }
        self.rows = [row(900)] + [row(i, lang="java") for i in range(19)] + [row(100)]
        sync.sync(self.api, "cpp", 21, False)
        path = Path("cpp/#1 - TwoSum.cpp")
        self.assertIn("2026-01-01 00:01:00 UTC", path.read_text())
        self.assertTrue(path.read_text().endswith("// code 100\n"))
        self.assertEqual(sync.git("rev-list", "--count", "HEAD").strip(), "2")

        self.rows = [row(200), row(100), row(900)]
        sync.sync(self.api, "cpp", 20, False)
        self.assertEqual(list(Path("cpp").iterdir()), [path])
        self.assertTrue(path.read_text().endswith("// code 200\n"))
        self.assertIn("100 -> 200", sync.git("log", "-1", "--format=%B"))
        record = json.loads(sync.STATE.read_text())["cpp"]["1"]
        self.assertEqual(record["timestamp"], self.timestamps[200])
        self.assertEqual(record["submission_id"], "200")

        # A later poll returning only stale attempts must never roll state back.
        head = sync.git("rev-parse", "HEAD")
        self.rows = [row(900), row(100)]
        sync.sync(self.api, "cpp", 20, False)
        self.assertEqual(sync.git("rev-parse", "HEAD"), head)
        self.assertEqual(sync.git("status", "--porcelain"), "")

    def test_multiple_languages(self):
        self.rows = [
            row(101, lang="cpp"), row(102, lang="java"), row(103, lang="python3"),
            row(99, lang="java"), row(104, lang="python3", status="Wrong Answer"),
        ]
        sync.sync(self.api, ["cpp", "java", "python3"], 20, False)
        state = json.loads(sync.STATE.read_text())
        self.assertEqual(
            {lang: entries["1"]["submission_id"] for lang, entries in state.items()},
            {"cpp": "101", "java": "102", "python3": "103"},
        )
        self.assertEqual(
            {p.name for lang in state for p in Path(lang).iterdir()},
            {"#1 - TwoSum.cpp", "#1 - TwoSum.java", "#1 - TwoSum.py"},
        )
        self.assertEqual(sync.git("rev-list", "--count", "HEAD").strip(), "4")
        self.assertIn("(python3)", sync.git("log", "-1", "--format=%s"))
        head = sync.git("rev-parse", "HEAD")
        sync.sync(self.api, ["cpp", "java", "python3"], 20, False)
        self.assertEqual(sync.git("rev-parse", "HEAD"), head)

    def test_default_full_history_includes_scala(self):
        self.rows = [
            row(500, lang="cpp"),
            row(490, lang="scala", status="Wrong Answer"),
            row(480, lang="java"),
            row(470, lang="python3"),
        ] + [row(i, lang="python3", status="Wrong Answer") for i in range(460, 419, -1)]
        self.rows += [row(410, lang="scala"), row(400, lang="scala")]
        with (
            patch("sys.argv", ["sync_leetcode.py", "--destination", str(self.destination)]),
            patch.dict(os.environ),
            patch.object(sync, "LeetCode", return_value=self.api),
        ):
            os.environ.pop("TARGET_LANGUAGE", None)
            os.environ.pop("LOOKBACK_LIMIT", None)
            sync.main()
        state = json.loads(sync.STATE.read_text())
        self.assertEqual(
            {lang: group["1"]["submission_id"] for lang, group in state.items()},
            {"java": "480", "python3": "470", "scala": "410"},
        )
        self.assertEqual(state["scala"]["1"]["file_path"], "scala/#1 - TwoSum.scala")
        self.assertIn("// code 410", Path("scala/#1 - TwoSum.scala").read_text())
        self.assertFalse(Path("cpp").exists())
        self.assertEqual(
            sync.git("log", "-3", "--format=%s").splitlines(),
            [f"feat(leetcode): add #1 - TwoSum ({lang})" for lang in ("java", "python3", "scala")],
        )

    def test_retry_and_expiry(self):
        self.session.request.side_effect = [response({}, 429), response({}, 502), response({}, 403)]
        with self.assertRaisesRegex(sync.SyncError, "LEETCODE_SESSION and LEETCODE_CSRF_TOKEN"):
            list(self.api.recent(20))
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [2, 4])

    def test_retry_empty_response_and_rotated_csrf(self):
        def replies(*args, **kwargs):
            if self.session.request.call_count == 1:
                self.session.cookies.set("csrftoken", "rotated", domain=".leetcode.com", secure=True)
                return response({})
            self.assertEqual(self.session.headers["x-csrftoken"], "rotated")
            return response({"data": {"userStatus": {"isSignedIn": True}}})

        self.session.request.side_effect = replies
        self.api.check_session()
        self.assertEqual(self.session.request.call_count, 2)
        self.assertNotIn("Cookie", self.session.headers)

    def test_signed_out_is_not_retried(self):
        self.session.request.side_effect = [response({"data": {"userStatus": {"isSignedIn": False}}})]
        with self.assertRaisesRegex(sync.SyncError, "did not confirm sign-in"):
            self.api.check_session()
        self.assertEqual(self.session.request.call_count, 1)

    def test_empty_account(self):
        for signed_in in [True, False]:
            self.session.request.side_effect = [
                response({"submissions_dump": []}),
                response({"data": {"userStatus": {"isSignedIn": signed_in}}}),
            ]
            if signed_in:
                self.assertEqual(list(self.api.recent(20)), [])
            else:
                with self.assertRaisesRegex(sync.SyncError, "Refresh"):
                    list(self.api.recent(20))

    def test_shared_extension_uses_separate_directories(self):
        self.rows = [row(1, lang="python3"), row(2, lang="python")]
        sync.sync(self.api, ["python3", "python"], 20, False)
        for language in ("python", "python3"):
            self.assertTrue(Path(language, "#1 - TwoSum.py").is_file())

    def test_all_history_and_legacy_migration(self):
        self.rows = [row(110, lang="java")]
        sync.sync(self.api, "java", 20, False)
        current = Path("java/#1 - TwoSum.java")
        original = current.read_bytes()
        legacy = Path("solutions") / current.name
        legacy.parent.mkdir()
        current.rename(legacy)
        state = json.loads(sync.STATE.read_text())
        state["java"]["1"]["file_path"] = str(legacy)
        sync.STATE.write_text(json.dumps(state))
        sync.git("add", "--", "solutions", "java", "sync_state.json")
        sync.git("commit", "-m", "simulate previous layout")
        self.rows += [row(i, lang="java", status="Wrong Answer") for i in range(40)]
        self.rows += [row(51, "trapping-rain-water", lang="python3")]
        with (
            patch("sys.argv", ["sync_leetcode.py", "--destination", str(self.destination)]),
            patch.dict(os.environ, {"TARGET_LANGUAGE": "java,python3", "LOOKBACK_LIMIT": "all"}),
            patch.object(sync, "LeetCode", return_value=self.api),
        ):
            sync.main()
        self.assertFalse(legacy.exists())
        self.assertEqual(current.read_bytes(), original)
        self.assertTrue(Path("python3/#42 - TrappingRainWater.py").exists())
        state = json.loads(sync.STATE.read_text())
        self.assertEqual(state["java"]["1"]["file_path"], str(current))
        self.assertEqual(state["python3"]["42"]["submission_id"], "51")
        head = sync.git("rev-parse", "HEAD")
        sync.sync(self.api, ["java", "python3"], None, False)
        self.assertEqual(sync.git("rev-parse", "HEAD"), head)

    def test_repeated_page_stops_full_import(self):
        page = response({"submissions_dump": [row(1)], "has_next": True})
        self.session.request.side_effect = [page, page]
        with self.assertRaisesRegex(sync.SyncError, "Repeated submissions page"):
            list(self.api.recent(None))
