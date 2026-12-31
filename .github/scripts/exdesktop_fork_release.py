#!/usr/bin/env python3
"""Build a Linux release from the integrated fork, never from mirrored assets."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile

import exdesktop_sync as sync

FIXED_LIB_UI = "4aebbe161dcfbe9480a5ff1ec4fbd9424e7a1938"
# The first release with the new update channel must include both stacked PRs.
CHANNEL_TAG = "v7.5.4.1"
CHANNEL_SOURCE = "8ecbb498e6e4a537e2f22e0ccb6cc92b371f812d"
LEGACY_TAG = "v7.5.1.3"
LEGACY_ASSET_SHA = "sha256:acf92cdfebfd7dfd8a696c0bec93ef303514ee47f7acafe111eb14765680be3c"
VERSION_TAG = re.compile(r"v[0-9]+(?:\.[0-9]+)+(?:[-.][A-Za-z0-9]+)*\Z")
SHA = re.compile(r"[a-f0-9]{40}\Z")
OUTPUT = "exdesktop-fork-release"


def api(*args):
    return json.loads(sync.output("gh", "api", *args))


def paths(tag):
    if not VERSION_TAG.fullmatch(tag) or len(tag) > 80:
        raise ValueError(f"Unsupported version tag: {tag!r}")
    name = f"exDesktop-linux-x64.{tag[1:]}.tar.gz"
    return name, f"upstream-mirror-{name}", f"fork-candidate-{name}"


def marker(upstream, source):
    return f"<!-- exdesktop-fork-linux:{upstream['id']}:{source} -->"


def has_fixed_tree(source):
    entry = sync.output("git", "ls-tree", source, "--", "Telegram/lib_ui")
    return entry == f"160000 commit {FIXED_LIB_UI}\tTelegram/lib_ui"


def check_channel(tag, source):
    if tag != CHANNEL_TAG:
        return
    if not sync.is_ancestor(CHANNEL_SOURCE, source) or sync.output(
            "git", "diff", "--name-only", CHANNEL_SOURCE, source, "--",
            "Telegram", "cmake", "lib", "CMakeLists.txt", ".gitmodules", "install.sh"):
        raise ValueError(f"{tag}: expected the reviewed Linux update channel and its build inputs")


def check_current(source):
    if sync.refresh_base() != source:
        raise ValueError("main changed since the build was planned; refusing to publish stale binaries")


def prepare(requested, dry_run):
    if requested:
        paths(requested)
    candidates = sync.release_plan(sync.github_releases(sync.UPSTREAM), requested)
    done = {r["tag_name"]: r for r in sync.github_releases(sync.FORK)}
    for upstream in candidates:
        tag = upstream["tag_name"]
        paths(tag)
        existing = done.get(tag)
        if existing and not existing["draft"] and f"<!-- exdesktop-fork-linux:{upstream['id']}:" in (existing.get("body") or ""):
            if tag == CHANNEL_TAG:
                # Never silently accept a publication from just the sync PR.
                source = sync.remote_ref(sync.FORK_GIT, f"refs/tags/{tag}")
                if not SHA.fullmatch(source) or marker(upstream, source) not in existing["body"]:
                    raise ValueError(f"{tag}: published source differs from the fork tag")
                check_channel(tag, source)
            print(f"{tag}: fork build already published.")
            continue
        if existing and tag != LEGACY_TAG and not existing["draft"]:
            raise ValueError(f"{tag}: unrelated public release; refusing to replace it")
        tag_object, commit = sync.fetch_tag(sync.UPSTREAM_GIT, tag, "refs/sync/upstream-tag")
        base = sync.refresh_base()
        check_channel(tag, "HEAD" if dry_run else base)
        if not has_fixed_tree("HEAD" if dry_run else base):
            raise ValueError("main no longer pins the reviewed Wayland scroll fix")
        # A manual conflict-resolution PR already contains the upstream tag.
        # Preview that integrated tree rather than re-merging the conflicting
        # remote base. A real release still requires integration into main.
        if dry_run and sync.is_ancestor(base, "HEAD") and sync.is_ancestor(commit, "HEAD"):
            integration = sync.output("git", "rev-parse", "HEAD")
        else:
            integration = sync.ensure_synced(tag, tag_object, commit, dry_run)
        if dry_run:
            print(f"{tag}: would build Linux from the integrated fork.")
            # Match the real prepare job: only the first pending release is
            # processed per invocation; later releases need their own plan.
            return
        check_channel(tag, integration)
        if not has_fixed_tree(integration):
            raise ValueError("upstream synchronization displaced the reviewed Wayland scroll fix")
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as file:
            file.write(f"tag={tag}\nsource={integration}\nupstream_commit={commit}\n")
        return


def inspect_artifact(directory, tag, source):
    name, _, _ = paths(tag)
    archive = directory / name
    checksum = directory / "SHA256SUMS"
    provenance = directory / "BUILDINFO"
    if {p.name for p in directory.iterdir()} != {name, "SHA256SUMS", "BUILDINFO"}:
        raise ValueError("Unexpected build artifact contents")
    if not 0 < archive.stat().st_size < 2 * 1024**3:
        raise ValueError("Unsupported archive size")
    digest = sync.sha256(archive)
    if checksum.read_text() != f"{digest.removeprefix('sha256:')}  {name}\n":
        raise ValueError("Archive SHA-256 does not match the build manifest")
    if provenance.read_text() != (f"repo={sync.FORK}\nsource={source}\n"
                                   f"lib_ui={FIXED_LIB_UI}\ntag={tag}\n"):
        raise ValueError("Build provenance does not match the reviewed integration")
    with tarfile.open(archive, "r:gz") as package:
        members = {member.name: member for member in package}
        for filename in ("exDesktop/exDesktop", "exDesktop/exDesktop-bin"):
            entry = members.get(filename)
            if not entry or not entry.isfile() or not (entry.mode & 0o111):
                raise ValueError(f"Missing executable: {filename}")
        with package.extractfile(members["exDesktop/exDesktop-bin"]) as binary:
            header = binary.read(20)
            if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\x3e\x00":
                raise ValueError("Unexpected Linux executable format")
    return archive, digest


def change_asset_name(asset, name):
    return api("--method", "PATCH", f"repos/{sync.FORK}/releases/assets/{asset['id']}", "-f", f"name={name}")


def upload(release_id, filename, asset_name=None):
    target = asset_name or filename.name
    if not sync.FILENAME.fullmatch(target):
        raise ValueError(f"Unsafe asset name: {target!r}")
    endpoint = f"https://uploads.github.com/repos/{sync.FORK}/releases/{int(release_id)}/assets?name={target}"
    return api("--method", "POST", endpoint, "-H", "Content-Type: application/octet-stream", "--input", str(filename))


def publish(tag, source, upstream_commit, directory):
    name, backup, temporary = paths(tag)
    if not SHA.fullmatch(source) or not SHA.fullmatch(upstream_commit):
        raise ValueError("Invalid source or upstream SHA")
    archive, digest = inspect_artifact(directory, tag, source)
    upstream, = sync.release_plan(sync.github_releases(sync.UPSTREAM), tag)
    _, commit = sync.fetch_tag(sync.UPSTREAM_GIT, tag, "refs/sync/upstream-tag")
    check_current(source)
    check_channel(tag, source)
    if commit != upstream_commit or not sync.is_ancestor(commit, source) or not has_fixed_tree(source):
        raise ValueError("Source, tag or reviewed submodule changed since the build was planned")
    releases = [r for r in sync.github_releases(sync.FORK) if r["tag_name"] == tag]
    if len(releases) > 1:
        raise ValueError("Multiple releases use the same tag")
    mark = marker(upstream, source)
    legacy = tag == LEGACY_TAG and bool(releases)
    if releases:
        release = releases[0]
        body = release.get("body") or ""
        if f"<!-- exdesktop-fork-linux:{upstream['id']}:" in body and not release["draft"]:
            raise ValueError("Already published; refusing a second replacement")
        if legacy:
            if release["draft"] or release.get("immutable") or f"<!-- exdesktop-upstream:{upstream['id']}:{commit}:" not in body:
                raise ValueError("Legacy release is not the expected editable mirror")
        elif not release["draft"] or mark not in body:
            raise ValueError("Unrelated release or draft; refusing to modify it")
    else:
        fork_tag = sync.remote_ref(sync.FORK_GIT, f"refs/tags/{tag}")
        if fork_tag and fork_tag != source:
            raise ValueError("The tag already points at different source")
        release = api("--method", "POST", f"repos/{sync.FORK}/releases",
                      "-f", f"tag_name={tag}", "-f", f"target_commitish={source}",
                      "-f", f"name=exDesktop {tag} (fork build)", "-f", f"body={mark}",
                      "-F", "draft=true", "-F", f"prerelease={str(upstream['prerelease']).lower()}")
    release_id = release["id"]
    assets = {asset["name"]: asset for asset in sync.release_assets(sync.FORK, release)}
    old = assets.get(name)
    if old and old.get("digest") == digest:
        pass  # Resume after the replacement succeeded but a later step failed.
    elif legacy:
        if old and (old.get("digest") != LEGACY_ASSET_SHA or backup in assets):
            raise ValueError("The old Linux binary no longer matches the original mirror")
        if not old and assets.get(backup, {}).get("digest") != LEGACY_ASSET_SHA:
            raise ValueError("Missing canonical asset and verified rollback copy")
        staged = assets.get(temporary) or upload(release_id, archive, temporary)
        if staged.get("digest") != digest or staged.get("size") != archive.stat().st_size:
            raise ValueError("GitHub did not verify the staged fork build")
        if old:
            change_asset_name(old, backup)
        try:
            change_asset_name(staged, name)
        except subprocess.CalledProcessError:
            if old:
                change_asset_name(old, name)
            raise
    elif old:
        raise ValueError("Unexpected asset is already attached to the draft")
    else:
        upload(release_id, archive)
    for extra in ("SHA256SUMS", "BUILDINFO"):
        current = {a["name"]: a for a in sync.release_assets(sync.FORK, release)}.get(extra)
        if current and current.get("digest") != sync.sha256(directory / extra):
            raise ValueError(f"An unrelated {extra} is already present")
        if not current:
            upload(release_id, directory / extra)
    final = {a["name"]: a["digest"] for a in sync.release_assets(sync.FORK, release)}
    if final.get(name) != digest or any(final.get(extra) != sync.sha256(directory / extra) for extra in ("BUILDINFO", "SHA256SUMS")):
        raise ValueError("GitHub did not confirm the published asset digests")
    note = (f"Linux x64 built from [fork source](https://github.com/{sync.FORK}/tree/{source}) "
            f"at `{source}` with the Wayland mouse-wheel fix. See BUILDINFO and SHA256SUMS.\n\n"
            f"[Upstream release](https://github.com/{sync.UPSTREAM}/releases/tag/{tag}) "
            f"at `{commit}`.\n\n")
    if legacy:
        note += "The existing tag was not moved. Windows/macOS assets and the renamed Linux rollback archive are unchanged upstream mirrors.\n\n"
    note += f"{mark}\n"
    latest = "false" if upstream["prerelease"] else "legacy"
    # Uploading a large draft can take minutes. Recheck before making it public.
    check_current(source)
    api("--method", "PATCH", f"repos/{sync.FORK}/releases/{release_id}",
        "-f", f"name=exDesktop {tag} (Linux fork build)", "-f", f"body={note}",
        "-F", "draft=false", "-F", f"prerelease={str(upstream['prerelease']).lower()}",
        "-f", f"make_latest={latest}")
    print(f"https://github.com/{sync.FORK}/releases/tag/{tag}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", default="")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--source")
    parser.add_argument("--upstream-commit")
    parser.add_argument("--directory", type=Path)
    args = parser.parse_args()
    if args.directory:
        publish(args.tag, args.source, args.upstream_commit, args.directory)
    else:
        prepare(args.tag, args.dry_run)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Fork release stopped: {error}") from None
