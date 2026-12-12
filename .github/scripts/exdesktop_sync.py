#!/usr/bin/env python3
"""Bring published exDesktop tags into the fork and mirror their official assets."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

UPSTREAM = "metawka/exDesktop"
FORK = "Adiker/exDesktop"
UPSTREAM_GIT = f"https://github.com/{UPSTREAM}.git"
FORK_GIT = f"https://github.com/{FORK}.git"
BASE = "main"
# Start at the current release when this automation was introduced, not the
# entire historical catalogue. Explicit dispatch can select an older tag.
START = "2026-12-12T03:12:28Z"
TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,199}\Z")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
GH_GIT = ("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential")


def run(*args, check=True):
    return subprocess.run(args, check=check, text=True, stdout=subprocess.PIPE)


def output(*args):
    return run(*args).stdout.strip()


def api_pages(endpoint):
    return [
        item
        for page in json.loads(output("gh", "api", "--paginate", "--slurp", endpoint))
        for item in page
    ]


def github_releases(repo):
    return api_pages(f"repos/{repo}/releases?per_page=100")


def release_plan(upstream_releases, requested=""):
    eligible = [
        r for r in upstream_releases
        if not r["draft"] and r.get("published_at")
        and (r["tag_name"] == requested if requested else r["published_at"] >= START)
    ]
    if requested and not eligible:
        raise ValueError(f"No published upstream release for {requested}")
    return sorted(eligible, key=lambda r: (r["published_at"], r["id"]))


def release_assets(repo, release):
    assets = api_pages(f"repos/{repo}/releases/{release['id']}/assets?per_page=100")
    if any(asset["state"] != "uploaded" for asset in assets):
        raise ValueError(f"{repo}: release {release['tag_name']} has incomplete uploads")
    return assets


def missing_assets(upstream_assets, fork_assets):
    official = {}
    for asset in upstream_assets:
        name = asset["name"]
        if not FILENAME.fullmatch(name) or not DIGEST.fullmatch(asset.get("digest") or ""):
            raise ValueError(f"Unsafe name or missing SHA-256 for asset {name!r}")
        if name in official or not 0 < asset["size"] < 2 * 1024**3:
            raise ValueError(f"Duplicate or unsupported-size upstream asset {name!r}")
        official[name] = asset
    seen = set()
    for asset in fork_assets:
        name = asset["name"]
        if name not in official or any(
            official[name][field] != asset.get(field) for field in ("digest", "size")
        ):
            raise ValueError(f"Existing fork asset {name!r} does not match upstream")
        seen.add(name)
    return [asset for name, asset in official.items() if name not in seen]


def remote_ref(remote, ref):
    value = output("git", "ls-remote", "--refs", remote, ref)
    return value.split("\t")[0] if value else ""


def refresh_base():
    output("git", "fetch", "--no-tags", FORK_GIT, f"+refs/heads/{BASE}:refs/sync/base")
    return output("git", "rev-parse", "refs/sync/base")


def fetch_tag(remote, tag, ref):
    output("git", "fetch", "--no-tags", remote, f"+refs/tags/{tag}:{ref}")
    return output("git", "rev-parse", ref), output("git", "rev-parse", f"{ref}^{{commit}}")


def is_ancestor(commit, base):
    result = run("git", "merge-base", "--is-ancestor", commit, base, check=False)
    if result.returncode not in (0, 1):
        result.check_returncode()
    return result.returncode == 0


def merge_tree(base, commit):
    result = run("git", "merge-tree", "--write-tree", base, commit, check=False)
    if result.returncode == 1:
        print(result.stdout, flush=True)
        raise ValueError("Merge conflict: resolve the upstream tag into main and rerun. No automatic merge.")
    result.check_returncode()
    tree = result.stdout.splitlines()[0]
    # Do not automatically approve new upstream automation or replace the sync code.
    changed = output("git", "diff", "--name-only", base, tree, "--", ".github/workflows",
                     ".github/scripts/exdesktop_sync.py", ".github/scripts/test_exdesktop_sync.py")
    if changed:
        raise ValueError(f"Upstream changes automation files; review and merge manually:\n{changed}")
    return tree


def ensure_synced(tag, tag_object, commit, dry_run):
    base = refresh_base()
    if is_ancestor(commit, base):
        print(f"{tag}: upstream commit is already in {BASE}", flush=True)
        return base
    tree = merge_tree(base, commit)
    print(f"{tag}: clean merge {base[:12]} + {commit[:12]} -> tree {tree}", flush=True)
    if dry_run:
        return

    if refresh_base() != base or remote_ref(UPSTREAM_GIT, f"refs/tags/{tag}") != tag_object:
        raise ValueError("main or the upstream tag changed; rerun")
    branch = f"automation/exdesktop/{tag}"
    ref = f"refs/heads/{branch}"
    old = remote_ref(FORK_GIT, ref)
    candidate = ""
    if old:
        output("git", "fetch", "--no-tags", FORK_GIT, f"+{ref}:refs/sync/previous")
        old_head, *parents = output("git", "rev-list", "--parents", "-1", "refs/sync/previous").split()
        if (old_head != old or len(parents) != 2 or parents[1] != commit
                or not is_ancestor(parents[0], base)
                or output("git", "rev-parse", f"{old}^{{tree}}") != merge_tree(parents[0], commit)
                or output("git", "show", "-s", "--format=%an <%ae>", old)
                != "github-actions[bot] <41898282+github-actions[bot]@users.noreply.github.com>"):
            raise ValueError(f"{branch} has unexpected commits; refusing to overwrite it")
        if parents[0] == base:
            candidate = old
    if not candidate:
        # Attach upstream as the second parent, but publish the tested merge
        # tree. A raw upstream branch could reintroduce older workflow files,
        # which the GitHub App token is not authorized to change.
        identity = ("-c", "user.name=github-actions[bot]", "-c",
                    "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                    "-c", "commit.gpgsign=false")
        candidate = output("git", *identity, "commit-tree", tree, "-p", base, "-p", commit,
                           "-m", f"Merge exDesktop upstream {tag}")
        output("git", *GH_GIT, "push", f"--force-with-lease={ref}:{old}",
               FORK_GIT, f"{candidate}:{ref}")

    prs = json.loads(output("gh", "pr", "list", "-R", FORK, "--state", "open",
                            "--base", BASE, "--head", branch, "--json", "number,headRefOid,isCrossRepository"))
    if not prs:
        output("gh", "pr", "create", "-R", FORK, "--base", BASE, "--head", branch,
               "--title", f"Sync exDesktop upstream {tag}",
               "--body", f"Merge [upstream {tag}](https://github.com/{UPSTREAM}/releases/tag/{tag}) "
                         f"at commit `{commit}`. Checked for merge conflicts. "
                         "The Linux release builds from the integrated fork after synchronization.")
        prs = json.loads(output("gh", "pr", "list", "-R", FORK, "--state", "open",
                                "--base", BASE, "--head", branch, "--json", "number,headRefOid,isCrossRepository"))
    if len(prs) != 1 or prs[0]["headRefOid"] != candidate or prs[0]["isCrossRepository"]:
        raise ValueError("Cannot verify the synchronization PR head")
    if refresh_base() != base or remote_ref(UPSTREAM_GIT, f"refs/tags/{tag}") != tag_object:
        raise ValueError("main or the upstream tag changed after PR creation; rerun")
    number = str(prs[0]["number"])
    print(f"https://github.com/{FORK}/pull/{number}", flush=True)
    # Use the normal PR merge endpoint (no --admin, no push to main), so GitHub
    # can enforce any required checks/reviews or branch rules.
    output("gh", "pr", "merge", number, "-R", FORK, "--merge", "--match-head-commit", candidate)
    merged = refresh_base()
    if not is_ancestor(commit, merged):
        raise ValueError("GitHub has not merged the upstream commit yet; release not published")
    # Keep the branch: a rerun is idempotent and need not delete remote refs.
    return merged


def sha256(path):
    with path.open("rb") as stream:
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def notes(tag, release_id, commit, tagged_commit):
    return (
        f"Mirror of [official exDesktop {tag}](https://github.com/{UPSTREAM}/releases/tag/{tag}). "
        "Binaries are built and signed (where applicable) by upstream, not by this fork. "
        "Platforms are added when upstream publishes their files.\n\n"
        f"[Exact upstream source and build instructions](https://github.com/{UPSTREAM}/tree/{commit}) "
        f"(`{commit}`). Credits and changelog are on the upstream release. "
        "Each binary is checked against GitHub's upstream SHA-256 before upload.\n\n"
        "The fork tag records its integration commit; the link above identifies "
        "the exact source of the mirrored binaries.\n\n"
        f"<!-- exdesktop-upstream:{release_id}:{commit}:{tagged_commit} -->\n"
    )


def ensure_release(release, existing, upstream_latest, dry_run):
    tag = release["tag_name"]
    if not TAG.fullmatch(tag) or ".." in tag or tag.endswith((".", ".lock")):
        raise ValueError(f"Unsupported tag {tag!r}")
    tag_object, commit = fetch_tag(UPSTREAM_GIT, tag, "refs/sync/upstream-tag")
    release_id = release["id"]
    origin_tag = remote_ref(FORK_GIT, f"refs/tags/{tag}")
    if existing and not origin_tag:
        raise ValueError(f"{tag}: existing mirror has no source tag")
    tagged_commit = ""
    if origin_tag:
        _, tagged_commit = fetch_tag(FORK_GIT, tag, "refs/sync/fork-tag")
        if not is_ancestor(commit, tagged_commit) or not is_ancestor(tagged_commit, refresh_base()):
            raise ValueError(f"{tag}: fork tag does not identify this integration in main")
    marker = f"<!-- exdesktop-upstream:{release_id}:{commit}:{tagged_commit} -->"
    if existing and marker not in (existing.get("body") or ""):
        raise ValueError(f"{tag}: existing release is not owned by this workflow")
    upstream_assets = release_assets(UPSTREAM, release)
    fork_assets = release_assets(FORK, existing) if existing else []
    missing = missing_assets(upstream_assets, fork_assets)
    integration = ensure_synced(tag, tag_object, commit, dry_run)
    if not upstream_assets:
        print(f"{tag}: upstream has no binaries yet; leaving release unpublished", flush=True)
        return
    prerelease = release["prerelease"]
    latest = "true" if not prerelease and tag == upstream_latest else "false"
    metadata_changed = existing and existing["prerelease"] != prerelease
    print(f"{tag}: {'would synchronize' if dry_run else 'synchronizing'} release, "
          f"{len(missing)} new asset(s): {', '.join(a['name'] for a in missing) or 'none'}", flush=True)
    if dry_run or (existing and not missing and not existing["draft"] and not metadata_changed):
        return

    def verify_upstream_tag():
        if remote_ref(UPSTREAM_GIT, f"refs/tags/{tag}") != tag_object:
            raise ValueError(f"{tag}: upstream tag changed during the run")

    verify_upstream_tag()
    if not origin_tag:
        tagged_commit = integration
        ref = f"refs/tags/{tag}"
        output("git", *GH_GIT, "push", f"--force-with-lease={ref}:", FORK_GIT, f"{tagged_commit}:{ref}")
    if not existing:
        # Use the ID in the create response. The repository's release listing
        # can briefly omit a new draft immediately after a successful create.
        existing = json.loads(output(
            "gh", "api", "--method", "POST", f"repos/{FORK}/releases",
            "-f", f"tag_name={tag}", "-f", f"name=exDesktop {tag} (upstream mirror)",
            "-f", f"body={notes(tag, release_id, commit, tagged_commit)}",
            "-F", "draft=true", "-f", "make_latest=false",
            "-F", f"prerelease={str(prerelease).lower()}",
        ))
    with tempfile.TemporaryDirectory(prefix="exdesktop-mirror-") as directory:
        for asset in missing:
            name = asset["name"]
            path = Path(directory) / name
            # The asset ID comes from the fixed upstream repository's API.
            with path.open("wb") as stream:
                subprocess.run(
                    ("gh", "api", "-H", "Accept: application/octet-stream",
                     f"repos/{UPSTREAM}/releases/assets/{int(asset['id'])}"),
                    check=True, stdout=stream,
                )
            if path.stat().st_size != asset["size"] or sha256(path) != asset["digest"]:
                raise ValueError(f"{tag}: SHA-256 or size mismatch for {name}")
            # Do not replace an existing asset, even on an interrupted upload.
            upload = run("gh", "release", "upload", tag, "-R", FORK, str(path), check=False)
            if upload.returncode:
                raise ValueError(f"{tag}: upload of {name} failed; verified draft retained")
            path.unlink()

    if missing_assets(upstream_assets, release_assets(FORK, existing)):
        raise ValueError(f"{tag}: GitHub does not report the complete verified asset set")
    verify_upstream_tag()
    if existing["draft"] or metadata_changed:
        output("gh", "release", "edit", tag, "-R", FORK, "--draft=false",
               f"--prerelease={str(prerelease).lower()}", f"--latest={latest}")
    print(f"https://github.com/{FORK}/releases/tag/{tag}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--tag", default="")
    args = parser.parse_args()
    releases = github_releases(UPSTREAM)
    candidates = release_plan(releases, args.tag)
    if not candidates:
        print("No eligible published upstream releases.")
        return
    fork_releases = {r["tag_name"]: r for r in github_releases(FORK)}
    if any(not r["prerelease"] for r in candidates):
        latest = json.loads(output("gh", "api", f"repos/{UPSTREAM}/releases/latest"))["tag_name"]
    else:
        latest = ""
    for release in candidates:
        ensure_release(release, fork_releases.get(release["tag_name"]), latest, args.dry_run)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"exDesktop synchronization stopped: {error}") from None
