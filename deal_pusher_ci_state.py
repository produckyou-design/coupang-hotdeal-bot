"""Git boundary for the serialized production Deal Pusher Actions job."""

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys


MAIN = "refs/heads/main"
STATE_FILES = ("seen_deals.json", "post_quota.json", "flyer_queue.json")
COMMIT_ID = re.compile(r"[0-9a-f]{40}")
KST = timezone(timedelta(hours=9))
QUOTA_NUMERIC_FIELDS = (
    "community_sent", "goldbox_sent", "lowchart_sent", "dealbago_sent", "dealspot_sent",
    "direct_tracker_sent", "high_discount_solo_sent", "last_community_ts",
    "toss_sent", "toss_night_sent", "last_toss_ts",
)


class StateSyncError(RuntimeError):
    pass


def _git(root, *args):
    try:
        return subprocess.run(
            ("git", "-C", str(root), *args), capture_output=True, check=False, timeout=45,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise StateSyncError("Git did not complete; stop this job rather than retry delivery.") from exc


def _checked(root, *args, message):
    result = _git(root, *args)
    if result.returncode != 0:
        # Do not print Git's potentially authenticated remote output.
        raise StateSyncError(message)
    return result.stdout


def _sha(root, ref):
    out = _checked(root, "rev-parse", "--verify", f"{ref}^{{commit}}", message="Cannot resolve the expected Git ref.")
    sha = out.decode("ascii").strip()
    if not COMMIT_ID.fullmatch(sha):
        raise StateSyncError("Git returned an unexpected commit ID.")
    return sha


def _production_scope(ref, reviewed_sha):
    if ref != MAIN or not COMMIT_ID.fullmatch(reviewed_sha):
        raise StateSyncError("Production Deal Pusher requires the reviewed main commit.")


def _quota_valid(value):
    # load_post_quota() falls back to *all* zeroes if one numeric conversion
    # fails. Old optional fields were not always present; their default is 0.
    raw_date = value.get("date")
    if not isinstance(raw_date, str) or not re.fullmatch(r"[0-9]{8}", raw_date):
        raise StateSyncError("Invalid post_quota.json date.")
    try:
        recorded = date(int(raw_date[:4]), int(raw_date[4:6]), int(raw_date[6:]))
    except ValueError as exc:
        raise StateSyncError("Invalid post_quota.json date.") from exc
    if recorded > datetime.now(KST).date():
        raise StateSyncError("Future KST date in post_quota.json; refusing to reset counts.")
    for field in QUOTA_NUMERIC_FIELDS:
        if field in value and (type(value[field]) is not int or value[field] < 0):
            raise StateSyncError(f"Invalid post_quota.json field: {field}.")
    if "toss_slot_counts" in value:
        toss_slots = value["toss_slot_counts"]
        if not isinstance(toss_slots, dict) or any(
            not isinstance(k, str) or not k.strip() or type(v) is not int or v < 0
            for k, v in toss_slots.items()
        ):
            raise StateSyncError("Invalid post_quota.json field: toss_slot_counts.")
    slots = value.get("flushed_slots", [])
    if not isinstance(slots, list) or any(not isinstance(slot, str) or not slot.strip() for slot in slots):
        raise StateSyncError("Invalid post_quota.json field: flushed_slots.")


def _state_valid(name, raw):
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise StateSyncError(f"Invalid runtime state: {name}; refusing to run with defaults.") from exc
    expected = dict if name == "post_quota.json" else list
    item_type = str if name == "seen_deals.json" else dict
    if not isinstance(value, expected) or (expected is list and any(not isinstance(item, item_type) for item in value)):
        raise StateSyncError(f"Unexpected runtime state shape: {name}.")
    if name == "post_quota.json":
        _quota_valid(value)


def _state_tree(root, revision):
    for name in STATE_FILES:
        entry = _checked(root, "ls-tree", revision, "--", name, message=f"Cannot inspect {name}.")
        if not entry.startswith(b"100644 blob ") or not entry.endswith(b"\t" + name.encode() + b"\n"):
            raise StateSyncError(f"Required runtime state is missing or is not a normal file: {name}.")
        raw = _checked(root, "show", f"{revision}:{name}", message=f"Cannot read {name}.")
        _state_valid(name, raw)


def _fetch_main(root):
    shallow = _checked(root, "rev-parse", "--is-shallow-repository", message="Cannot verify checkout ancestry.")
    options = ("--unshallow",) if shallow.strip() == b"true" else ()
    # Fetch only main, not all branches and tags.
    _checked(root, "fetch", "--no-tags", "--no-recurse-submodules", *options, "origin", MAIN,
             message="Cannot fetch current production state; Deal Pusher was not started.")
    return _sha(root, "FETCH_HEAD")


def prepare(root, ref, reviewed_sha):
    """Advance only across exact state-only commits, before the emitter is started."""
    _production_scope(ref, reviewed_sha)
    if _sha(root, "HEAD") != reviewed_sha:
        raise StateSyncError("Checkout does not match the reviewed trigger commit.")
    if _checked(root, "status", "--porcelain", "--untracked-files=no", message="Cannot check the worktree.").strip():
        raise StateSyncError("Tracked files have local changes before production state preparation.")

    latest = _fetch_main(root)
    if _git(root, "merge-base", "--is-ancestor", reviewed_sha, latest).returncode != 0:
        raise StateSyncError("Current main does not descend from the reviewed commit; start a fresh reviewed run.")
    non_state = _git(root, "diff", "--quiet", "--no-ext-diff", reviewed_sha, latest, "--", ".",
                     *(f":(top,exclude,literal){name}" for name in STATE_FILES))
    if non_state.returncode != 0:
        raise StateSyncError("Current main changed outside runtime state; stale code was not run. Start a fresh reviewed run.")
    _state_tree(root, latest)

    if latest != reviewed_sha:
        _checked(root, "merge", "--ff-only", latest, message="Cannot apply verified state without a fast-forward.")
    if _sha(root, "HEAD") != latest:
        raise StateSyncError("Prepared runtime state does not match the verified main commit.")
    return latest


def publish(root, ref, prepared_sha):
    """Push one state commit, without rerunning delivery or merging competing ledgers."""
    _production_scope(ref, prepared_sha)
    if _sha(root, "HEAD") != prepared_sha:
        raise StateSyncError("Git changed while Deal Pusher was running; inspect delivery and state before retrying.")
    if _git(root, "diff", "--cached", "--quiet").returncode != 0:
        raise StateSyncError("The Actions index already contains changes; refusing to publish.")
    for name in STATE_FILES:
        file = root / name
        if file.is_symlink() or not file.is_file():
            raise StateSyncError(f"Required output state is missing or is not a normal file: {name}.")
        try:
            _state_valid(name, file.read_bytes())
        except OSError as exc:
            raise StateSyncError(f"Cannot read output state: {name}.") from exc
    _checked(root, "add", "--", *STATE_FILES, message="Could not stage the three Deal Pusher state files.")
    change = _git(root, "diff", "--cached", "--quiet").returncode
    if change == 0:
        return False
    if change != 1:
        raise StateSyncError("Cannot determine changes to the Deal Pusher state.")

    _checked(root, "-c", "user.name=github-actions[bot]", "-c",
             "user.email=github-actions[bot]@users.noreply.github.com",
             "commit", "-m", "chore: update seen deals [skip ci]", "--", *STATE_FILES,
             message="Could not commit the Deal Pusher state.")
    # The exact expected remote revision also detects an operator rollback.
    # With the parent proof below, the leased push can only be a fast-forward;
    # it cannot overwrite either an advanced head or a rolled-back head.
    history = _checked(root, "rev-list", "--parents", "-n", "1", "HEAD",
                       message="Cannot confirm that the state commit has exactly one parent.")
    parts = history.decode("ascii").split()
    if len(parts) != 2 or parts[1] != prepared_sha:
        raise StateSyncError("State commit is not a direct child of prepared main; refusing to publish.")
    _checked(root, "push", f"--force-with-lease={MAIN}:{prepared_sha}", "origin", f"HEAD:{MAIN}",
             message="State push did not succeed after delivery. Check actual sends and remote state before any rerun.")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "publish"))
    parser.add_argument("sha")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    try:
        if args.command == "prepare":
            print(prepare(root, os.getenv("GITHUB_REF", ""), args.sha))
        else:
            changed = publish(root, os.getenv("GITHUB_REF", ""), args.sha)
            print("Deal Pusher state saved." if changed else "No Deal Pusher state changes.")
        return 0
    except StateSyncError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
