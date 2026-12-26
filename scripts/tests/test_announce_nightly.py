from pathlib import Path
import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
import announce_nightly  # noqa: E402


def git(repo, *args):
    env = dict(
        os.environ,
        GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com",
        GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.com",
    )
    return subprocess.check_output(["git", *args], cwd=repo, text=True, env=env).strip()


def commit(repo, message):
    git(repo, "commit", "--allow-empty", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


class AnnounceNightlyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = self.directory.name
        git(self.repo, "init", "-q", "-b", "main")
        self.base = commit(self.repo, "Previous nightly")

    def notes(self, head):
        return f"View the [changelog](https://github.com/LunCoSim/lunco-sim/compare/{self.base}...{head}).\n"

    def test_payload_lists_the_commits_the_previous_nightly_did_not_have(self):
        git(self.repo, "checkout", "-q", "-b", "feature")
        commit(self.repo, "Add graphs\n\nGraphs open in tabs.\n\nCo-Authored-By: Someone <someone@example.com>")
        git(self.repo, "checkout", "-q", "main")
        commit(self.repo, "Fix the loading notice")
        git(self.repo, "merge", "-q", "--no-ff", "-m", "Merge feature", "feature")
        head = git(self.repo, "rev-parse", "HEAD")

        payload = announce_nightly.build_payload(
            "nightly-20261226T015849Z", self.notes(head), self.repo, "2026-12-26T05:09:47Z"
        )

        self.assertEqual(payload["tag"], "nightly-20261226T015849Z")
        self.assertEqual(
            payload["release_url"],
            "https://github.com/LunCoSim/lunco-sim-updates/releases/tag/nightly-20261226T015849Z",
        )
        self.assertEqual((payload["base"], payload["head"]), (self.base, head))
        self.assertCountEqual(
            payload["commits"],
            [
                {"subject": "Add graphs", "body": "Graphs open in tabs."},
                {"subject": "Fix the loading notice", "body": ""},
            ],
        )

    def test_long_bodies_are_cut(self):
        head = commit(self.repo, "Long\n\n" + "x" * 5000)
        commits = announce_nightly.commits_between(self.repo, self.base, head)
        self.assertEqual(len(commits[0]["body"]), announce_nightly.MAX_BODY + 1)

    def test_notes_without_a_changelog_link_are_refused(self):
        with self.assertRaises(ValueError):
            announce_nightly.source_range("no link here")

    def test_signature_is_hmac_sha256_of_the_body(self):
        body = b'{"tag": "nightly"}'
        expected = "sha256=" + hmac.new(b"key", body, hashlib.sha256).hexdigest()
        self.assertEqual(announce_nightly.sign("key", body), expected)

    def test_send_signs_the_body_and_retries_an_outage(self):
        calls = []

        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *args): return False

        def opener(request, timeout):
            calls.append(request)
            if len(calls) == 1:
                raise urllib.error.HTTPError(request.full_url, 503, "busy", {}, None)
            return Response()

        body = b"{}"
        status = announce_nightly.send("https://example.com/hook", "key", body, opener=opener, sleep=lambda s: None)
        self.assertEqual(status, 200)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1].get_header("X-hub-signature-256"), announce_nightly.sign("key", body))

    def test_send_fails_at_once_when_refused(self):
        def opener(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 401, "no", {}, None)

        with self.assertRaises(RuntimeError):
            announce_nightly.send("https://example.com/hook", "key", b"{}", opener=opener, sleep=lambda s: None)

    def test_a_test_tag_or_missing_secrets_announce_nothing(self):
        for env in (
            {"RELEASE_TAG": "nightly-20260802T-test", "HYPERDRIVE_NIGHTLY_WEBHOOK_URL": "https://example.com", "HYPERDRIVE_NIGHTLY_WEBHOOK_SECRET": "key"},
            {"RELEASE_TAG": "nightly-20261226T015849Z"},
        ):
            with self.subTest(env=env), mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(announce_nightly, "send") as send:
                self.assertEqual(announce_nightly.main(["--source", self.repo]), 0)
                send.assert_not_called()

    def test_main_sends_json_that_hyperdrive_can_read(self):
        head = commit(self.repo, "Add graphs")
        env = {
            "RELEASE_TAG": "nightly-20261226T015849Z",
            "RELEASE_NOTES": self.notes(head),
            "HYPERDRIVE_NIGHTLY_WEBHOOK_URL": "https://example.com/hook",
            "HYPERDRIVE_NIGHTLY_WEBHOOK_SECRET": "key",
            "PATH": os.environ["PATH"],
        }
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(announce_nightly, "send", return_value=200) as send:
            self.assertEqual(announce_nightly.main(["--source", self.repo]), 0)
        url, secret, body = send.call_args.args
        self.assertEqual((url, secret), ("https://example.com/hook", "key"))
        self.assertEqual(json.loads(body)["commits"], [{"subject": "Add graphs", "body": ""}])


if __name__ == "__main__":
    unittest.main()
