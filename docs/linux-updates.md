# Linux x86_64 updates · Aktualizacje

## English

**Moving from v7.5.3.3 or another old build.** Its built-in updater still checks upstream. Turn off automatic installation and avoid applying pending updates. Wait for a **newer** [Adiker release](https://github.com/Adiker/exDesktop/releases) built with this change. Check the linked source commit in the release notes. The same tag can have different archives upstream and here.

- **Portable or legacy installer** — Close the old client. Verify the fork archive against its own `SHA256SUMS`, unpack into a fresh directory and run `exDesktop`. Alternatively, use the updated `install.sh` with a fresh `--prefix`. Keep your profile and old files. The script refuses to overwrite an unversioned installation because the profile's old `exd_version` can be stale.
- **Arch / EndeavourOS (`exdesktop-bin 7.5.3.3-1`)** — Wait for the matching `exdesktop-bin` package and `SHA256SUMS-arch`. Verify it and update through pacman. The client in `/opt/exdesktop` only links to a release with a package. The installer will not replace a pacman installation.

Check `type -a exdesktop` before restarting. The script writes `~/.local/bin/exdesktop`, which can shadow the package launcher. On Arch, confirm `pacman -Qo /usr/bin/exdesktop` and start `/usr/bin/exdesktop` explicitly. For a tarball, run the new directory's `./exDesktop` directly. Check desktop shortcuts too.

The client and installer inspect the 30 most recent GitHub Releases entries from Adiker. They select the highest four-part numeric version with a published fork marker, matching Linux archive, BUILDINFO and consistent SHA256SUMS metadata. Stable excludes prereleases. Beta (installer `--pre`) includes them. No eligible release or API failure means no update. The upstream JSON files and upstream changelog are never used for Linux downloads. Windows and macOS keep their upstream channels.

Writable portable bundles keep the user's update preferences. Only a strictly newer version can replace the installed version. GitHub HTTPS and SHA-256 protect the transfer. These checks rely on the fork publisher and do not provide an independent signature.

## Polski

**Przejście z v7.5.3.3 lub starszego klienta.** Wyłącz automatyczną instalację i pomiń oczekujące aktualizacje ze starego kanału. Poczekaj na **nowsze** [wydanie Adikera](https://github.com/Adiker/exDesktop/releases) z tą zmianą. Sprawdź odnośnik do kodu w opisie wydania. Ten sam tag u autora i w forku może oznaczać różne pliki.

- **Portable lub stary instalator** — Zamknij klienta. Sprawdź archiwum według `SHA256SUMS` z wydania forka, rozpakuj je do nowego katalogu i uruchom `exDesktop`. Możesz też użyć nowego `install.sh` z osobnym `--prefix`. Zachowaj profil i poprzednie pliki. Skrypt nie nadpisze starej instalacji bez lokalnego zapisu wersji.
- **Arch / EndeavourOS (`exdesktop-bin 7.5.3.3-1`)** — Poczekaj na pakiet `exdesktop-bin` i `SHA256SUMS-arch`, sprawdź sumę i zaktualizuj pakiet przez pacmana. Klient otwiera stronę wydania z pakietem.

Sprawdź `type -a exdesktop` i skróty w menu. Skrypt tworzy `~/.local/bin/exdesktop`, który może przesłonić program z pakietu. Na Arch sprawdź `pacman -Qo /usr/bin/exdesktop` i uruchom wprost `/usr/bin/exdesktop`. Z archiwum uruchom `./exDesktop` w nowym katalogu.

Kanał stabilny pomija wersje wstępne. Beta i opcja `--pre` uwzględniają oba rodzaje wydań. Brak poprawnego wydania lub błąd API zatrzymuje aktualizację. Program zachowuje ustawienia użytkownika i nie instaluje starszej ani tej samej wersji.

## Checks / Sprawdzenie

The Linux installer needs curl and Python 3. The first command only previews the selection. The second runs offline tests with a C++20 compiler, pkg-config, Qt 6 Core and Python 3.

```sh
sh install.sh --yes --dry-run --prefix="$HOME/exDesktop-preview"
./build_linux.sh test-updates
```
