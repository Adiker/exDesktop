# Upstream sync and Linux fork releases

GitHub Actions checks hourly at minute 43 UTC. The workflow can also be started
from Actions with an optional upstream tag (the default is a read-only preview).
A live run synchronizes published upstream tags through a PR. Conflicts,
changes to CI automation, and loss of the reviewed `Telegram/lib_ui` pin stop
the run instead of silently publishing a build without the Wayland fix.

## One-time setup

Add your own Telegram application's `TDESKTOP_API_ID` and `TDESKTOP_API_HASH`
under Settings → Secrets and variables → Actions. Obtain them at
[my.telegram.org](https://my.telegram.org/apps); do not store them in Git, paste
them in issues, or use another app's credentials. The read-only build job uses
them; the publish job does not receive them. The repository setting allowing
GitHub Actions to create pull requests is required for automated sync.

## What gets published

After merging upstream, an isolated job compiles Linux x64 from the exact fork
commit and checks the package. Only that run's artifact is eligible to publish.
Releases carry a SHA-256 manifest and a BUILDINFO file naming the build commit,
upstream tag and reviewed lib_ui commit. New releases from this workflow are
Linux only, not Windows/macOS builds.

For v7.5.1.3 only, the existing release is updated in place after CI verifies
the new Linux asset. The old Linux binary is kept under an explicitly named
rollback asset. Existing Windows and macOS binaries remain the upstream
mirrors, and the original tag is not moved. Look at BUILDINFO and the release
notes for the exact fork commit used to build the replacement.
