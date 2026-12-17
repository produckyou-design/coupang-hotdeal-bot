"""Offline queued-GitHub-run regressions; all remotes are disposable bare repos."""

from datetime import datetime, timedelta
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from deal_pusher_ci_state import KST, MAIN, STATE_FILES, StateSyncError, prepare, publish


def git(root, *args, check=True):
    proc = subprocess.run(("git", "-C", str(root), *args), capture_output=True, timeout=30)
    if check and proc.returncode != 0:
        raise AssertionError(proc.stderr.decode(errors="replace"))
    return proc.stdout.decode().strip() if check else proc


def state(root, **values):
    files = dict(zip(("seen", "quota", "queue"), STATE_FILES))
    for key, val in values.items():
        (root / files[key]).write_text(json.dumps(val) + "\n", encoding="utf-8")


def read(root, name):
    return json.loads((root / name).read_text(encoding="utf-8"))


class DealPusherCIStateTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="hotpang-ci-")
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.remote = self.temp / "origin.git"
        self.writer = self.temp / "writer"
        self.runner = self.temp / "runner"
        self.today = datetime.now(KST).strftime("%Y%m%d")
        git(self.temp, "init", "-q", "--bare", "--initial-branch=main", str(self.remote))
        git(self.temp, "clone", "-q", self.remote.as_uri(), str(self.writer))
        for key, value in (("user.name", "Fixture Writer"), ("user.email", "writer@example.test")):
            git(self.writer, "config", key, value)
        (self.writer / "publisher.py").write_text("# reviewed workflow code\n", encoding="utf-8")
        state(self.writer, seen=["old"], quota={"date": self.today, "community_sent": 2},
              queue=[{"id": "consumed"}, {"id": "keep"}])
        git(self.writer, "add", ".")
        self.trigger = self.writer_commit("reviewed starting point")
        git(self.temp, "clone", "-q", "--depth=1", self.remote.as_uri(), str(self.runner))
        git(self.runner, "checkout", "-q", "--detach", self.trigger)
        self.sent = []

    def writer_commit(self, msg):
        git(self.writer, "commit", "-qm", msg)
        git(self.writer, "push", "-q", "origin", "HEAD:refs/heads/main")
        return git(self.writer, "rev-parse", "HEAD")

    def prior_runner_publishes(self):
        state(self.writer, seen=["old", "already-sent"],
              quota={"date": self.today, "community_sent": 3},
              queue=[{"id": "keep"}])
        git(self.writer, "add", *STATE_FILES)
        return self.writer_commit("prior serialized writer persisted production state")

    def synthetic_delivery_and_accounting(self):
        """Side-effect oracle using the production ledger file shapes, no live services."""
        seen = read(self.runner, "seen_deals.json")
        q = read(self.runner, "post_quota.json")
        for item in ("already-sent", "new-deal"):
            if item not in seen:
                self.sent.append(item)
                seen.append(item)
                q["community_sent"] += 1
        state(self.runner, seen=seen, quota=q)

    def test_stale_checkout_would_duplicate_and_merge_conflict(self):
        advanced = self.prior_runner_publishes()
        self.synthetic_delivery_and_accounting()
        self.assertEqual(self.sent, ["already-sent", "new-deal"])
        self.assertEqual(read(self.runner, "post_quota.json")["community_sent"], 4)
        git(self.runner, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-qam", "old runner")
        git(self.runner, "fetch", "-q", "--unshallow", "origin", MAIN)
        old_merge = git(self.runner, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "merge", "--no-edit", advanced, check=False)
        # Git invokes merge commit identity setup only after resolving content.
        self.assertNotEqual(old_merge.returncode, 0)
        self.assertIn("CONFLICT (content): Merge conflict in seen_deals.json", old_merge.stdout.decode())
        self.assertEqual(git(self.remote, "rev-parse", "HEAD"), advanced)

    def test_refresh_serialized_state_before_delivery_retains_counts_and_queue(self):
        advanced = self.prior_runner_publishes()
        acquired = prepare(self.runner, MAIN, self.trigger)
        self.assertEqual(acquired, advanced)
        self.assertEqual((self.runner / "publisher.py").read_text(encoding="utf-8"), "# reviewed workflow code\n")
        self.assertEqual(read(self.runner, "post_quota.json")["community_sent"], 3)
        self.assertEqual(read(self.runner, "flyer_queue.json"), [{"id": "keep"}])
        self.synthetic_delivery_and_accounting()
        self.assertEqual(self.sent, ["new-deal"])
        self.assertEqual(read(self.runner, "post_quota.json")["community_sent"], 4)
        (self.runner / "sales_tracker.json").write_text('{"fixture-private":true}', encoding="utf-8")
        self.assertTrue(publish(self.runner, MAIN, acquired))
        self.assertEqual(git(self.remote, "rev-parse", "HEAD^"), advanced)
        self.assertEqual(set(git(self.remote, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()),
                         {"seen_deals.json", "post_quota.json"})
        self.assertEqual(json.loads(git(self.remote, "show", "HEAD:flyer_queue.json")), [{"id": "keep"}])
        self.assertNotIn("sales_tracker.json", git(self.remote, "ls-tree", "--name-only", "HEAD").splitlines())

    def test_no_change_does_not_create_or_push_commit(self):
        advanced = self.prior_runner_publishes()
        self.assertEqual(prepare(self.runner, MAIN, self.trigger), advanced)
        self.assertFalse(publish(self.runner, MAIN, advanced))
        self.assertEqual(git(self.remote, "rev-parse", "HEAD"), advanced)

    def test_non_main_dispatch_and_wrong_trigger_ref_stop(self):
        with self.assertRaisesRegex(StateSyncError, "requires the reviewed main"):
            prepare(self.runner, "refs/heads/preview", self.trigger)
        with self.assertRaisesRegex(StateSyncError, "does not match"):
            prepare(self.runner, MAIN, "0" * 40)
        self.assertEqual(self.sent, [])
        self.assertEqual(git(self.runner, "rev-parse", "HEAD"), self.trigger)

    def test_new_code_ref_stops_this_run_without_checking_it_out(self):
        self.prior_runner_publishes()
        (self.writer / "publisher.py").write_text("# incompatible newer code\n", encoding="utf-8")
        git(self.writer, "add", "publisher.py")
        self.writer_commit("superseding code")
        with self.assertRaisesRegex(StateSyncError, "changed outside runtime state"):
            prepare(self.runner, MAIN, self.trigger)
        self.assertEqual(self.sent, [])
        self.assertEqual(git(self.runner, "rev-parse", "HEAD"), self.trigger)
        self.assertNotIn("incompatible", (self.runner / "publisher.py").read_text(encoding="utf-8"))

    def test_dirty_tracked_worktree_is_not_overwritten(self):
        self.prior_runner_publishes()
        state(self.runner, seen=["local-unexpected"])
        with self.assertRaisesRegex(StateSyncError, "Tracked files have local changes"):
            prepare(self.runner, MAIN, self.trigger)
        self.assertEqual(read(self.runner, "seen_deals.json"), ["local-unexpected"])

    def test_invalid_remote_ledger_stops_before_defaults_or_delivery(self):
        (self.writer / "post_quota.json").write_text("{malformed", encoding="utf-8")
        git(self.writer, "add", "post_quota.json")
        self.writer_commit("broken state")
        with self.assertRaisesRegex(StateSyncError, "Invalid runtime state: post_quota.json"):
            prepare(self.runner, MAIN, self.trigger)
        self.assertEqual(self.sent, [])
        self.assertEqual(read(self.runner, "post_quota.json")["community_sent"], 2)

    def test_valid_json_with_malformed_counter_preserves_other_remote_quotas(self):
        state(self.writer, quota={"date": self.today, "community_sent": "malformed",
                                  "goldbox_sent": 7, "dealbago_sent": 5})
        git(self.writer, "add", "post_quota.json")
        remote_head = self.writer_commit("syntactically valid but malformed counter")
        with self.assertRaisesRegex(StateSyncError, "Invalid post_quota.json field: community_sent"):
            prepare(self.runner, MAIN, self.trigger)
        self.assertEqual(self.sent, [])
        self.assertEqual(git(self.remote, "rev-parse", "HEAD"), remote_head)
        existing = json.loads(git(self.remote, "show", "HEAD:post_quota.json"))
        self.assertEqual((existing["goldbox_sent"], existing["dealbago_sent"]), (7, 5))

    def test_optional_legacy_quota_fields_and_prior_valid_day_are_allowed(self):
        previous = (datetime.now(KST) - timedelta(days=1)).strftime("%Y%m%d")
        state(self.writer, quota={"date": previous, "community_sent": 2, "goldbox_sent": 4})
        git(self.writer, "add", "post_quota.json")
        advanced = self.writer_commit("legacy current state with older quota date")
        self.assertEqual(prepare(self.runner, MAIN, self.trigger), advanced)
        self.assertEqual(read(self.runner, "post_quota.json")["goldbox_sent"], 4)
        self.assertNotIn("direct_tracker_sent", read(self.runner, "post_quota.json"))

    def test_invalid_dates_and_slots_fail_without_start_and_on_publish(self):
        fixtures = [
            ({"date": "20260230"}, "Invalid post_quota.json date"),
            ({"date": (datetime.now(KST) + timedelta(days=2)).strftime("%Y%m%d")}, "Future KST date"),
            ({"date": self.today, "flushed_slots": [{"bad": "type"}]}, "Invalid post_quota.json field: flushed_slots"),
        ]
        for q, why in fixtures:
            with self.subTest(why=why):
                state(self.writer, quota=q)
                git(self.writer, "add", "post_quota.json")
                self.writer_commit("invalid date or slot state")
                with self.assertRaisesRegex(StateSyncError, why):
                    prepare(self.runner, MAIN, self.trigger)
                state(self.runner, quota=q)
                with self.assertRaisesRegex(StateSyncError, why):
                    publish(self.runner, MAIN, self.trigger)
                self.assertEqual(git(self.runner, "rev-parse", "HEAD"), self.trigger)
                git(self.runner, "restore", "--", "post_quota.json")
        self.assertEqual(self.sent, [])

    def test_removed_ledger_does_not_reset_queue(self):
        git(self.writer, "rm", "-q", "flyer_queue.json")
        self.writer_commit("deleted state")
        with self.assertRaisesRegex(StateSyncError, "Required runtime state is missing"):
            prepare(self.runner, MAIN, self.trigger)
        self.assertEqual(read(self.runner, "flyer_queue.json"), [{"id": "consumed"}, {"id": "keep"}])

    def test_fetch_failure_stops_before_delivery(self):
        git(self.runner, "remote", "set-url", "origin", (self.temp / "missing.git").as_uri())
        with self.assertRaisesRegex(StateSyncError, "Cannot fetch current production state"):
            prepare(self.runner, MAIN, self.trigger)
        self.assertEqual(self.sent, [])

    def test_unrelated_main_history_stops_even_with_matching_code(self):
        git(self.writer, "checkout", "-q", "--orphan", "rewrite")
        git(self.writer, "add", ".")
        git(self.writer, "commit", "-qm", "fixture main rewrite")
        git(self.writer, "push", "-q", "--force", "origin", "HEAD:refs/heads/main")
        with self.assertRaisesRegex(StateSyncError, "does not descend from the reviewed commit"):
            prepare(self.runner, MAIN, self.trigger)
        self.assertEqual(self.sent, [])

    def test_unexpected_writer_after_start_is_not_overwritten_or_replayed(self):
        advanced = self.prior_runner_publishes()
        self.assertEqual(prepare(self.runner, MAIN, self.trigger), advanced)
        self.synthetic_delivery_and_accounting()
        state(self.writer, seen=["old", "already-sent", "independent"], quota={"date": self.today, "community_sent": 8})
        git(self.writer, "add", *STATE_FILES)
        winner = self.writer_commit("out of band writer")
        with self.assertRaisesRegex(StateSyncError, "Check actual sends and remote state before any rerun"):
            publish(self.runner, MAIN, advanced)
        self.assertEqual(self.sent, ["new-deal"])
        self.assertEqual(git(self.remote, "rev-parse", "HEAD"), winner)
        self.assertEqual(json.loads(git(self.remote, "show", "HEAD:post_quota.json"))["community_sent"], 8)
        self.assertNotIn("new-deal", json.loads(git(self.remote, "show", "HEAD:seen_deals.json")))

    def test_remote_rollback_after_start_is_not_recrossed_by_our_commit(self):
        advanced = self.prior_runner_publishes()
        self.assertEqual(prepare(self.runner, MAIN, self.trigger), advanced)
        self.synthetic_delivery_and_accounting()
        git(self.writer, "push", "-q", "--force", "origin", f"{self.trigger}:{MAIN}")
        with self.assertRaisesRegex(StateSyncError, "Check actual sends and remote state"):
            publish(self.runner, MAIN, advanced)
        self.assertEqual(git(self.remote, "rev-parse", "HEAD"), self.trigger)
        self.assertEqual(self.sent, ["new-deal"])

    def test_unrelated_staged_data_refuses_publication(self):
        advanced = prepare(self.runner, MAIN, self.trigger)
        state(self.runner, seen=["old", "new"])
        (self.runner / "sales_tracker.json").write_text("{}", encoding="utf-8")
        git(self.runner, "add", "sales_tracker.json")
        with self.assertRaisesRegex(StateSyncError, "index already contains changes"):
            publish(self.runner, MAIN, advanced)
        self.assertEqual(git(self.remote, "rev-parse", "HEAD"), self.trigger)


if __name__ == "__main__":
    unittest.main()
