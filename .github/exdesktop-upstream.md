# Upstream release automation

The **Sync and mirror exDesktop releases** workflow on this fork checks
[metawka/exDesktop Releases](https://github.com/metawka/exDesktop/releases)
hourly (minute 37, UTC; GitHub may delay scheduled runs). It considers published
releases and prereleases starting with **v7.5.1.3**, in publication order.
Earlier releases are not backfilled unless their tag is specified manually.

## Enable and try it

1. Merge the setup PR into the fork's default branch (`main`).
2. In [Settings → Actions → General](https://github.com/Adiker/exDesktop/settings/actions),
   enable **Allow GitHub Actions to create and approve pull requests**.
   The workflow creates but never approves PRs. Keep the default token
   permissions read-only: the write job requests its own narrowly scoped
   access and can only run on this fork's `main`.
3. If prompted on the Actions tab, enable scheduled workflows for the fork.
4. Choose **Run workflow** on `main`. Leave **dry_run** checked for a preview
   with a read-only token. Uncheck it to process the release now.
   An optional **tag** scopes the run. No Telegram API credentials are required.

## What happens

The workflow checks the exact published tag for conflicts with the fork.
If needed, it opens a PR for that tag and merges via GitHub using a real merge
commit (not a squash). GitHub's branch rules still apply. If the code is already
included, the workflow proceeds without a duplicate PR. Checkout and preview
do not launch or build the application.

A conflict stops the run before publishing. The log shows the conflicting
paths. Resolve by merging the upstream tag into `main` through a PR using a
**merge commit**, then rerun; this preserves upstream ancestry. Changes to
workflow files or this automation's scripts also require review before merging
because workflow changes can affect CI credentials.

The fork's release tag records a commit on fork main that includes upstream.
The release notes link to the exact upstream source of the mirrored binaries. The
installer, portable archive, Linux and macOS binaries are **upstream builds,
not compiled by the fork**. The first publication waits for at least one file.
Assets added upstream later are mirrored on a subsequent check. Each download
is checked against the upstream size and SHA-256 from GitHub, and the uploaded
asset digest is checked again. A draft can resume after an interruption.
Existing assets, unrelated releases, and diverged tags are not overwritten.
The release notes link to the original changelog, credits and corresponding
upstream source.

To pause the automation, disable this workflow from Actions.
