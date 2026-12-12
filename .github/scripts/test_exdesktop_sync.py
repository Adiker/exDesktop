"""Regression tests for the exDesktop release synchronizer."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import exdesktop_sync as sync


def release(tag, published, number=1, **fields):
    defaults = {"tag_name": tag, "published_at": published, "id": number,
                "draft": False, "prerelease": False}
    return defaults | fields


def asset(name="exDesktop-linux.tar.gz", digest="sha256:" + "a" * 64, size=1):
    return {"name": name, "digest": digest, "size": size}


class PlanningTests(unittest.TestCase):
    def test_orders_stable_and_prereleases_not_drafts_or_history(self):
        older = release("v7.5.1.2", "2026-12-08T19:56:29Z")
        current = release("v7.5.1.3", sync.START)
        pre = release("v7.5.1.4beta", "2026-12-13T21:40:00Z", 2, prerelease=True)
        draft = release("v7.5.1.4", "2026-12-14T20:00:00Z", draft=True)
        self.assertEqual(sync.release_plan([pre, draft, current, older]), [current, pre])
        self.assertEqual(sync.release_plan([older], "v7.5.1.2"), [older])
        with self.assertRaises(ValueError):
            sync.release_plan([draft], "v7.5.1.4")

    def test_new_platform_is_added_without_reuploading(self):
        linux = asset()
        mac = asset("exDesktop-macos-arm64.dmg")
        self.assertEqual(sync.missing_assets([linux, mac], [linux]), [mac])
        self.assertEqual(sync.missing_assets([linux, mac], [linux, mac]), [])

    def test_refuses_to_replace_or_delete_existing_assets(self):
        same_name_other_bytes = asset(digest="sha256:" + "b" * 64)
        with self.assertRaises(ValueError):
            sync.missing_assets([asset()], [same_name_other_bytes])
        with self.assertRaises(ValueError):
            sync.missing_assets([], [asset()])
        for name, digest in [("../unsafe.zip", "sha256:" + "b" * 64), ("app.zip", None)]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                sync.missing_assets([asset(name, digest)], [])

    def test_dry_run_never_writes_to_github(self):
        rel = release("v7.5.1.3", sync.START)
        with (
            patch.object(sync, "fetch_tag", return_value=("tag", "commit")),
            patch.object(sync, "remote_ref", return_value=""),
            patch.object(sync, "release_assets", return_value=[asset()]),
            patch.object(sync, "ensure_synced") as check,
            patch.object(sync, "output", side_effect=AssertionError("unexpected write")),
        ):
            sync.ensure_release(rel, None, "v7.5.1.3", True)
            check.assert_called_once_with("v7.5.1.3", "tag", "commit", True)

    def test_refuses_to_touch_manual_release(self):
        rel = release("v7.5.1.3", sync.START)
        with (
            patch.object(sync, "fetch_tag", side_effect=[("tag", "commit"), ("tagged", "integration")]),
            patch.object(sync, "remote_ref", return_value="tagged"),
            patch.object(sync, "refresh_base", return_value="base"),
            patch.object(sync, "is_ancestor", return_value=True),
            patch.object(sync, "ensure_synced", side_effect=AssertionError("must stop before sync")),
            self.assertRaisesRegex(ValueError, "not owned"),
        ):
            sync.ensure_release(rel, {"body": "Manual notes"}, "v7.5.1.3", False)


class GitTests(unittest.TestCase):
    def setUp(self):
        before = os.getcwd()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, before)
        os.chdir(folder.name)
        sync.output("git", "init", "-b", "main")
        sync.output("git", "config", "user.name", "Test")
        sync.output("git", "config", "user.email", "test@example.invalid")
        sync.output("git", "config", "commit.gpgsign", "false")
        self.root = self.commit("main.txt", "common")
        self.base = self.commit("main.txt", "fork")

    @staticmethod
    def commit(file, content):
        path = Path(file)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        sync.output("git", "add", "--", file)
        sync.output("git", "commit", "-m", content)
        return sync.output("git", "rev-parse", "HEAD")

    def test_real_clean_merge_preserves_both_sides(self):
        sync.output("git", "switch", "-c", "upstream", self.root)
        upstream = self.commit("new.txt", "upstream")
        tree = sync.merge_tree(self.base, upstream)
        self.assertEqual(sync.output("git", "show", f"{tree}:main.txt"), "fork")
        self.assertEqual(sync.output("git", "show", f"{tree}:new.txt"), "upstream")
        self.assertTrue(sync.is_ancestor(self.root, self.base))
        self.assertFalse(sync.is_ancestor(upstream, self.base))

    def test_real_conflict_blocks_sync(self):
        sync.output("git", "switch", "-c", "upstream", self.root)
        upstream = self.commit("main.txt", "conflict")
        with self.assertRaisesRegex(ValueError, "Merge conflict"):
            sync.merge_tree(self.base, upstream)

    def test_upstream_workflow_changes_require_review(self):
        sync.output("git", "switch", "-c", "upstream", self.root)
        upstream = self.commit(".github/workflows/unreviewed.yml", "unreviewed")
        with self.assertRaisesRegex(ValueError, "automation files"):
            sync.merge_tree(self.base, upstream)


if __name__ == "__main__":
    unittest.main()
