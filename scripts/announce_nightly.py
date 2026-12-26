"""Tell Hyperdrive that a nightly build is published, with the commits that went into it.

Hyperdrive writes the public build update (X, LinkedIn, Telegram) from these commit
messages. The message is JSON, signed with HMAC-SHA256 in the X-Hub-Signature-256 header.
"""

import argparse
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone


RELEASE_URL = "https://github.com/LunCoSim/lunco-sim-updates/releases/tag/"
REGULAR_TAG = re.compile(r"^nightly-\d{8}T\d{6}Z$")
SOURCE_RANGE = re.compile(r"/compare/([0-9a-f]{40})\.\.\.([0-9a-f]{40})\)")
TRAILER = re.compile(r"^(co-authored-by|signed-off-by):.*$", re.IGNORECASE | re.MULTILINE)
MAX_BODY = 900
MIN_BODY = 200
MAX_TOTAL = 200_000


def source_range(release_notes):
    """The source commits of the previous nightly and of this one, from the changelog link."""
    match = SOURCE_RANGE.search(release_notes)
    if not match:
        raise ValueError("the release notes have no changelog link with two source commits")
    return match.group(1), match.group(2)


def commits_between(source, base, head):
    """Commits in this build that the previous nightly did not have, newest first, without merges."""
    log = subprocess.check_output(
        ["git", "log", "--no-merges", "--format=%s%x1f%b%x1e", f"{base}..{head}"],
        cwd=source,
        text=True,
    )
    commits = []
    for entry in log.split("\x1e"):
        if not entry.strip():
            continue
        subject, _, body = entry.strip("\n").partition("\x1f")
        commits.append({"subject": subject.strip(), "body": TRAILER.sub("", body).strip()})
    limit = max(MIN_BODY, min(MAX_BODY, MAX_TOTAL // max(1, len(commits))))
    for commit in commits:
        if len(commit["body"]) > limit:
            commit["body"] = commit["body"][:limit].rstrip() + "…"
    return commits


def build_payload(tag, release_notes, source, published):
    base, head = source_range(release_notes)
    return {
        "tag": tag,
        "release_url": RELEASE_URL + tag,
        "published": published,
        "base": base,
        "head": head,
        "commits": commits_between(source, base, head),
    }


def sign(secret, body):
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def send(url, secret, body, attempts=5, pause=20, opener=urllib.request.urlopen, sleep=time.sleep):
    """POST the signed message. A refusal (4xx) fails at once; an outage is tried again."""
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "lunco-nightly-announce",
            "X-Hub-Signature-256": sign(secret, body),
        },
    )
    for attempt in range(1, attempts + 1):
        try:
            with opener(request, timeout=30) as response:
                return response.status
        except urllib.error.HTTPError as error:
            if error.code < 500 and error.code != 429:
                raise RuntimeError(f"Hyperdrive refused the message: HTTP {error.code}") from None
            problem = f"HTTP {error.code}"
        except (urllib.error.URLError, TimeoutError) as error:
            problem = type(error).__name__
        if attempt == attempts:
            raise RuntimeError(f"Hyperdrive did not take the message after {attempts} tries ({problem})")
        print(f"Try {attempt} failed ({problem}); trying again in {pause} s.")
        sleep(pause)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", required=True, help="checkout of LunCoSim/lunco-sim with full history")
    args = parser.parse_args(argv)

    tag = os.environ.get("RELEASE_TAG", "")
    url = os.environ.get("HYPERDRIVE_NIGHTLY_WEBHOOK_URL", "")
    secret = os.environ.get("HYPERDRIVE_NIGHTLY_WEBHOOK_SECRET", "")
    if not REGULAR_TAG.match(tag):
        print(f"'{tag}' is not a regular nightly tag; nothing is announced.")
        return 0
    if not url or not secret:
        print("The Hyperdrive webhook secrets are not set in this repository; nothing is announced.")
        return 0

    published = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = build_payload(tag, os.environ.get("RELEASE_NOTES", ""), args.source, published)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    status = send(url, secret, body)
    print(f"Hyperdrive took {tag}: {len(payload['commits'])} commits, {len(body)} bytes, HTTP {status}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
