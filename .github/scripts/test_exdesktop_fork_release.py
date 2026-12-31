import hashlib
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import exdesktop_fork_release as release


class ForkReleaseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.tag = "v7.5.1.3"
        self.source = "a" * 40
        self.archive = self.directory / release.paths(self.tag)[0]
        with tarfile.open(self.archive, "w:gz") as package:
            for name, payload in (("exDesktop", b"#!/bin/sh\n"),
                                  ("exDesktop-bin", b"\x7fELF\x02\x01" + b"\0" * 12 + b"\x3e\x00")):
                entry = tarfile.TarInfo(f"exDesktop/{name}")
                entry.size = len(payload)
                entry.mode = 0o755
                package.addfile(entry, io.BytesIO(payload))
        self.digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        (self.directory / "SHA256SUMS").write_text(f"{self.digest}  {self.archive.name}\n")
        (self.directory / "BUILDINFO").write_text(
            f"repo=Adiker/exDesktop\nsource={self.source}\nlib_ui={release.FIXED_LIB_UI}\ntag={self.tag}\n"
        )

    def test_artifact_binds_linux_binary_checksum_and_source(self):
        self.assertEqual(release.inspect_artifact(self.directory, self.tag, self.source),
                         (self.archive, f"sha256:{self.digest}"))

    def test_mirror_without_build_provenance_is_rejected(self):
        (self.directory / "BUILDINFO").unlink()
        with self.assertRaisesRegex(ValueError, "Unexpected build artifact"):
            release.inspect_artifact(self.directory, self.tag, self.source)

    def test_checksum_mismatch_is_rejected(self):
        self.archive.write_bytes(self.archive.read_bytes() + b"x")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            release.inspect_artifact(self.directory, self.tag, self.source)

    def test_build_from_another_commit_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "provenance"):
            release.inspect_artifact(self.directory, self.tag, "b" * 40)

    def test_mismatched_lib_ui_pin_is_rejected(self):
        provenance = self.directory / "BUILDINFO"
        mismatched = "0" * 40
        self.assertNotEqual(release.FIXED_LIB_UI, mismatched)
        provenance.write_text(provenance.read_text().replace(release.FIXED_LIB_UI, mismatched))
        with self.assertRaisesRegex(ValueError, "provenance"):
            release.inspect_artifact(self.directory, self.tag, self.source)

    def test_build_verifies_the_same_lib_ui_pin(self):
        workflow = Path(__file__).resolve().parents[1] / "workflows" / "linux-build.yml"
        self.assertIn(f'test "$(git -C Telegram/lib_ui rev-parse HEAD)" = {release.FIXED_LIB_UI}',
                      workflow.read_text())

    def test_invalid_tag_cannot_escape_directory(self):
        for tag in ("../../foo", "v7.5\nsource=evil", "v7.5..1"):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                release.paths(tag)

    def test_preview_uses_integrated_pr_instead_of_conflicting_base(self):
        upstream = {"tag_name": self.tag, "id": 123, "draft": False,
                    "published_at": "2026-12-23T00:00:00Z"}
        later = {**upstream, "tag_name": "v7.5.3.3", "id": 124,
                 "published_at": "2026-12-23T01:00:00Z"}
        with patch.object(release.sync, "github_releases", side_effect=[[upstream, later], []]), \
                patch.object(release.sync, "fetch_tag", return_value=("tag", "upstream")) as fetch, \
                patch.object(release.sync, "refresh_base", return_value="base"), \
                patch.object(release, "has_fixed_tree", return_value=True), \
                patch.object(release.sync, "is_ancestor", return_value=True), \
                patch.object(release.sync, "output", return_value=self.source), \
                patch.object(release.sync, "ensure_synced") as sync:
            release.prepare("", dry_run=True)
            sync.assert_not_called()
            fetch.assert_called_once_with(release.sync.UPSTREAM_GIT, self.tag, "refs/sync/upstream-tag")

    def test_sync_without_channel_cannot_plan_first_release(self):
        upstream = {"tag_name": release.CHANNEL_TAG, "id": 123, "draft": False,
                    "published_at": "2026-12-23T00:00:00Z"}
        with patch.object(release.sync, "github_releases", side_effect=[[upstream], []]), \
                patch.object(release.sync, "fetch_tag", return_value=("tag", "upstream")), \
                patch.object(release.sync, "refresh_base", return_value="sync-only"), \
                patch.object(release.sync, "is_ancestor", return_value=False) as ancestry, \
                patch.object(release.sync, "ensure_synced") as integrate:
            with self.assertRaisesRegex(ValueError, "update channel"):
                release.prepare(release.CHANNEL_TAG, dry_run=False)
            ancestry.assert_called_once_with(release.CHANNEL_SOURCE, "sync-only")
            integrate.assert_not_called()

    def test_reverted_update_code_fails_even_with_correct_ancestry(self):
        with patch.object(release.sync, "is_ancestor", return_value=True), \
                patch.object(release.sync, "output", side_effect=["", "install.sh"]):
            release.check_channel(release.CHANNEL_TAG, "integrated")
            with self.assertRaisesRegex(ValueError, "update channel"):
                release.check_channel(release.CHANNEL_TAG, "reverted")

    def test_bad_existing_publication_is_reported_without_replacing_it(self):
        upstream = {"tag_name": release.CHANNEL_TAG, "id": 123, "draft": False,
                    "published_at": "2026-12-23T00:00:00Z"}
        existing = dict(upstream, body=release.marker(upstream, self.source))
        with patch.object(release.sync, "github_releases", side_effect=[[upstream], [existing]]), \
                patch.object(release.sync, "remote_ref", return_value=self.source), \
                patch.object(release.sync, "is_ancestor", return_value=False), \
                patch.object(release, "api") as api:
            with self.assertRaisesRegex(ValueError, "update channel"):
                release.prepare(release.CHANNEL_TAG, dry_run=False)
            api.assert_not_called()

    def test_main_advance_blocks_publication_before_any_writes(self):
        commit = "c" * 40
        with patch.object(release.sync, "github_releases", return_value=[]), \
                patch.object(release.sync, "release_plan", return_value=[{}]), \
                patch.object(release.sync, "fetch_tag", return_value=("tag", commit)), \
                patch.object(release.sync, "refresh_base", return_value="d" * 40), \
                patch.object(release, "api") as api:
            with self.assertRaisesRegex(ValueError, "main changed"):
                release.publish(self.tag, self.source, commit, self.directory)
            api.assert_not_called()

    def test_main_advance_during_upload_keeps_release_private(self):
        commit = "c" * 40
        upstream = {"id": 123, "prerelease": False}
        uploaded = [{"name": p.name, "digest": release.sync.sha256(p)}
                    for p in self.directory.iterdir()]
        with patch.object(release.sync, "github_releases", return_value=[]), \
                patch.object(release.sync, "release_plan", return_value=[upstream]), \
                patch.object(release.sync, "fetch_tag", return_value=("tag", commit)), \
                patch.object(release.sync, "refresh_base", side_effect=[self.source, "d" * 40]), \
                patch.object(release.sync, "is_ancestor", return_value=True), \
                patch.object(release, "has_fixed_tree", return_value=True), \
                patch.object(release.sync, "remote_ref", return_value=""), \
                patch.object(release.sync, "release_assets", return_value=uploaded), \
                patch.object(release, "api", return_value={"id": 12}) as api:
            with self.assertRaisesRegex(ValueError, "main changed"):
                release.publish(self.tag, self.source, commit, self.directory)
            api.assert_called_once()
            self.assertIn("draft=true", api.call_args.args)

    def test_publisher_does_not_touch_release_if_artifact_is_wrong(self):
        with patch.object(release, "api") as api, self.assertRaisesRegex(ValueError, "provenance"):
            release.publish(self.tag, "b" * 40, "c" * 40, self.directory)
        api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
