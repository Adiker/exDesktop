"""Exercise the actual installer in a disposable HOME, with no network or launch."""

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

import exdesktop_fork_release as publisher

INSTALL = Path(__file__).resolve().parents[2] / "install.sh"
API = "https://api.github.com/repos/Adiker/exDesktop/releases?per_page=30"
PAGE = "https://github.com/Adiker/exDesktop/releases"
CDN = "https://release-assets.githubusercontent.com/github-production-release-asset/1490226749/file"


class LinuxInstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.prefix = self.home / "fork app"
        self.package = self.home / "package"
        with tarfile.open(self.package, "w:gz") as archive:
            for name in ("exDesktop", "exDesktop-bin"):
                item = tarfile.TarInfo("exDesktop/" + name)
                item.size = 4
                item.mode = 0o755
                archive.addfile(item, io.BytesIO(b"test"))
        self.env = dict(HOME=tmp.name, XDG_DATA_HOME=tmp.name, PATH=tmp.name + ":" + os.environ["PATH"])
        curl = self.home / "curl"
        curl.write_text("""#!/bin/sh
set -eu
while [ "$2" != -o ]; do shift; done
echo "$1" >> "$HOME/requests"
case "$1" in
  https://api.github.com/*) cp "$HOME/json" "$3"; printf '%s ' "${HTTP:-200}" ;;
  https://github.com/*) printf '302 %s' "$REDIRECT" ;;
  https://release-assets.githubusercontent.com/*) cp "$HOME/package" "$3"; printf 200 ;;
  *) exit 1 ;;
esac
""")
        curl.chmod(0o755)
        self.env["REDIRECT"] = CDN

    def release(self, tag="v7.5.3.3", pre=False):
        name = publisher.paths(tag)[0]

        def asset(filename, data):
            return dict(name=filename, state="uploaded", size=len(data),
                        browser_download_url=f"{PAGE}/download/{tag}/{filename}",
                        digest="sha256:" + hashlib.sha256(data).hexdigest())

        archive = asset(name, self.package.read_bytes())
        sums = f"{archive['digest'][7:]}  {name}\n".encode()
        return dict(tag_name=tag, prerelease=pre, draft=False, html_url=f"{PAGE}/tag/{tag}",
                    body=publisher.marker({"id": 123}, "a" * 40), published_at="2026-12-20T12:00:00Z",
                    assets=[archive, asset("SHA256SUMS", sums), asset("BUILDINFO", b"info")])

    def install(self, data, *args, ok=False):
        (self.home / "json").write_text(data if isinstance(data, str) else json.dumps(data))
        requests = self.home / "requests"
        requests.write_text("")
        result = subprocess.run(["sh", INSTALL, "--yes", "--no-tgws", "--no-menu", "--no-launch",
                                 "--prefix=" + str(self.prefix), *args],
                                text=True, capture_output=True, env=self.env, timeout=10)
        self.assertEqual(result.returncode == 0, ok, result.stderr + result.stdout)
        return requests.read_text().splitlines(), result

    def test_install_checks_fork_and_cdn_and_refuses_reinstall_or_downgrade(self):
        release = self.release()
        calls, _ = self.install([release], ok=True)
        self.assertEqual(calls, [API, release["assets"][0]["browser_download_url"], CDN])
        self.assertEqual((self.prefix / "exDesktop-bin").read_bytes(), b"test")
        for tag in ("v7.5.3.3", "v7.5.3.2"):
            self.assertEqual(self.install([self.release(tag)])[0], [API])

    def test_stable_and_beta_order(self):
        stable = self.release()
        beta = self.release("v7.5.10.1", True)
        self.assertIn("7.5.3.3", self.install([beta, stable], "--dry-run", ok=True)[1].stdout)
        self.assertIn("7.5.10.1", self.install([stable, beta], "--pre", "--dry-run", ok=True)[1].stdout)
        self.assertEqual(self.install([beta], "--version=7.5.10.1")[0], [API])

    def test_no_fallback(self):
        release = self.release()
        for data in ("[{", {}, [], [dict(release, assets=[])], [dict(release, draft=True)],
                     [dict(release, body="mirror")], [self.release("v7.5.3.3-bad")]):
            self.assertEqual(self.install(data)[0], [API])
        self.env["HTTP"] = "403"
        self.assertEqual(self.install([release])[0], [API])

    def test_invalid_archive_metadata(self):
        release = self.release()
        url = release["assets"][0]["browser_download_url"]
        for change in (dict(digest=""), dict(digest="sha256:" + "a" * 64), dict(state="new"),
                       dict(browser_download_url=url.replace("Adiker", "metawka")),
                       dict(browser_download_url=url.replace("github.com", "github.com.invalid"))):
            item = self.release()
            item["assets"][0].update(change)
            self.assertEqual(self.install([item])[0], [API])

    def test_foreign_redirect(self):
        self.env["REDIRECT"] = CDN.replace("1490226749", "1")
        self.assertEqual(len(self.install([self.release()])[0]), 2)
        self.assertFalse(self.prefix.exists())

    def test_tampering_preserves_previous_files(self):
        release = self.release()
        self.prefix.mkdir()
        (self.prefix / ".exdesktop-version").write_text("7.5.3.2")
        binary = self.prefix / "exDesktop-bin"
        binary.write_bytes(b"old")
        self.package.write_bytes(b"bad")
        self.assertIn("checksum mismatch", self.install([release])[1].stderr)
        self.assertEqual(binary.read_bytes(), b"old")

    def test_pacman_and_unversioned_install(self):
        self.prefix.mkdir()
        (self.prefix / "exDesktop-bin").touch()
        self.assertIn("unknown installed version", self.install([])[1].stderr)
        pacman = self.home / "pacman"
        pacman.write_text('#!/bin/sh\n[ "$1" = -Qo ]\n')
        pacman.chmod(0o755)
        self.assertIn("use pacman", self.install([])[1].stderr)

    def test_existing_profile_is_newer(self):
        profile = self.home / "exDesktop/tdata"
        profile.mkdir(parents=True)
        (profile / "key_datas").write_bytes(b"TDF$" + (7005004).to_bytes(4, "little"))
        self.assertIn("older than saved data", self.install([self.release()])[1].stderr)
        self.assertFalse(self.prefix.exists())

    def test_macos_keeps_upstream(self):
        uname = self.home / "uname"
        uname.write_text('#!/bin/sh\ncase "$1" in -s) echo Darwin ;; -m) echo arm64 ;; esac\n')
        uname.chmod(0o755)
        release = self.release()
        name = "exDesktop-macos-arm64.7.5.3.3.zip"
        page = "https://github.com/metawka/exDesktop/releases"
        release["assets"][0].update(name=name, browser_download_url=f"{page}/download/v7.5.3.3/{name}")
        calls, result = self.install([release], "--dry-run", ok=True)
        self.assertEqual(calls[0], API.replace("Adiker", "metawka"))
        self.assertIn(page, result.stdout)
