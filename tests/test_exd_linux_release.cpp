#include "exd/exd_linux_release.h"
#include "exd/exd_update_file.h"

#include <QtCore/QFile>
#include <QtCore/QTemporaryDir>
#include <cstdio>

using namespace Exd::Update::LinuxRelease;

namespace {

const auto kFork = QStringLiteral("sha256:95bd675e2e7fa4e86e6a44b0d0b0179a8db3d0938c816715353c1ea583124068");
const auto kUpstream = QStringLiteral("sha256:629843e62d117561861275b7819508878c5fbca77f2728175e4d08eeefa9ae6d");

QJsonObject Release(QString version = "7.5.3.3", bool pre = false) {
	const auto tag = "v" + version;
	const auto name = "exDesktop-linux-x64." + version + ".tar.gz";
	const auto asset = [&](QString file, QString digest, int size) {
		return QJsonObject{
			{ "name", file }, { "size", size }, { "state", "uploaded" },
			{ "browser_download_url", Page + "/download/" + tag + '/' + file },
			{ "digest", digest },
		};
	};
	const auto line = (kFork.mid(7) + "  " + name + '\n').toLatin1();
	const auto sum = QCryptographicHash::hash(line, QCryptographicHash::Sha256);
	return {
		{ "tag_name", tag }, { "html_url", Page + "/tag/" + tag },
		{ "published_at", "2026-12-20T12:00:00Z" },
		{ "draft", false }, { "prerelease", pre },
		{ "body", "<!-- exdesktop-fork-linux:493765365:3a4de7efd92018f573e9ac3d48436d1738bb97ab -->" },
		{ "assets", QJsonArray{
			asset(name, kFork, 42),
			asset("SHA256SUMS", "sha256:" + QString::fromLatin1(sum.toHex()), line.size()),
			asset("BUILDINFO", kFork, 140),
			asset("exdesktop-bin-" + version + "-1-x86_64.pkg.tar.zst", kFork, 30),
			asset("SHA256SUMS-arch", kFork, 80),
		} },
	};
}

QJsonObject WithAsset(QString key, QJsonValue value) {
	auto release = Release();
	auto assets = release.value("assets").toArray();
	auto archive = assets.first().toObject();
	archive.insert(key, value);
	assets[0] = archive;
	release.insert("assets", assets);
	return release;
}

} // namespace

int main() {
	auto failures = 0;
	const auto check = [&](const char *name, bool ok) {
		std::printf("%s: %s\n", ok ? "PASS" : "FAIL", name);
		failures += !ok;
	};
	const auto select = [](QJsonArray releases, bool beta = false, bool packaged = false) {
		return Select(200, QJsonDocument(releases).toJson(), beta, packaged);
	};
	auto stable = Release();
	const auto beta = Release("7.5.10.1", true);
	const auto archive = select({ stable }).value("assets").toArray();
	check("canonical fork digest only", archive.size() == 1
		&& archive.first().toObject().value("digest") == kFork);
	check("same tag, upstream digest", select({ WithAsset("digest", kUpstream) }).isEmpty());
	check("missing digest", select({ WithAsset("digest", {}) }).isEmpty());
	check("wrong algorithm", select({ WithAsset("digest", "md5:abc") }).isEmpty());
	check("incomplete upload", select({ WithAsset("state", "new") }).isEmpty());
	check("wrong host", select({ WithAsset("browser_download_url", "https://github.com.evil/file") }).isEmpty());
	check("wrong asset", select({ WithAsset("name", "upstream-mirror-exDesktop-linux-x64.7.5.3.3.tar.gz") }).isEmpty());
	check("stable excludes prereleases", select({ beta }).isEmpty());
	check("beta includes stable", select({ stable }, true).value("tag_name") == "v7.5.3.3");
	check("numeric ordering", select({ stable, beta }, true).value("tag_name") == "v7.5.10.1");
	check("bad version", select({ Release("7.5.3.3junk") }).isEmpty());
	check("no releases", select({}).isEmpty());
	check("HTTP error", Select(403, QJsonDocument(QJsonArray{ stable }).toJson(), false, false).isEmpty());
	check("invalid JSON", Select(200, "[{", false, false).isEmpty());
	check("package ready", !select({ stable }, false, true).isEmpty());
	auto assets = stable.value("assets").toArray();
	assets.removeLast();
	stable.insert("assets", assets);
	check("package incomplete", select({ stable }, false, true).isEmpty());
	stable.insert("draft", true);
	check("draft", select({ stable }, true).isEmpty());
	auto malformed = Release();
	malformed.remove("prerelease");
	check("missing flag", select({ malformed }, true).isEmpty());
	malformed = Release();
	malformed.insert("html_url", "https://github.com/metawka/exDesktop/releases/tag/v7.5.3.3");
	check("upstream page", select({ malformed }).isEmpty());
	malformed = Release();
	assets = malformed.value("assets").toArray();
	assets.append(assets.first());
	malformed.insert("assets", assets);
	check("duplicate archive", select({ malformed }).isEmpty());
	assets.removeFirst();
	assets.removeLast();
	malformed.insert("assets", assets);
	check("no archive", select({ malformed }).isEmpty());
	stable.insert("draft", false);
	stable.insert("body", "mirrored");
	check("unmarked mirror", select({ stable }).isEmpty());
	check("Arch path", Packaged("/opt/exdesktop") && !Portable("/opt/exdesktop", "/opt/exdesktop/exDesktop-bin"));
	auto dir = QTemporaryDir();
	auto wrapper = QFile(dir.filePath("exDesktop"));
	if (!dir.isValid() || !wrapper.open(QIODevice::WriteOnly)) return 1;
	wrapper.setPermissions(QFile::ExeOwner);
	wrapper.close();
	check("portable", Portable(dir.path(), dir.filePath("exDesktop-bin")));
	check("unrelated layout", !Portable(dir.path(), dir.filePath("Telegram")));
	const auto cdn = QString("https://release-assets.githubusercontent.com/github-production-release-asset/");
	check("fork redirect", AssetRedirect(QUrl(cdn + "1490226749/file?sig=example")));
	check("foreign redirect", !AssetRedirect(QUrl(cdn + "1234/file")));
	check("insecure redirect", !AssetRedirect(QUrl("http://github.com/Adiker/exDesktop")));
	// A completed file and a late callback must both belong to the same offer.
	auto cache = Exd::Update::DownloadCache();
	const auto name = QString("exDesktop-linux-x64.7.5.3.3.tar.gz");
	const auto fork = Exd::Update::UpdateFile{
		"v7.5.3.3", Page + "/download/v7.5.3.3/" + name, name, kFork.mid(7), 166817160,
	};
	if (!cache.select(fork)) return 1;
	auto cached = QFile(dir.filePath(name));
	if (!cached.open(QIODevice::WriteOnly) || cached.write("abc") != 3) return 1;
	cached.close();
	cache.path = cached.fileName();
	check("unchanged offer", !cache.select(fork) && cache.path == cached.fileName());
	const auto stale = [&](const char *label, Exd::Update::UpdateFile next) {
		const auto pending = cache.revision;
		cache.path = cached.fileName();
		check(label, cache.select(next) && cache.path.isEmpty()
			&& !cache.current(pending) && cache.select(fork) && !cache.current(pending));
	};
	auto changed = fork;
	changed.digest = kUpstream.mid(7);
	stale("same tag with upstream digest", changed);
	changed = fork;
	changed.url.replace("Adiker", "metawka");
	stale("same tag with upstream URL", changed);
	changed = fork;
	++changed.size;
	stale("same tag with changed size", changed);
	stale("withdrawn offer", {});
	auto sample = fork;
	sample.size = 3;
	sample.digest = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";
	check("verified cached bytes", sample.verify(cached.fileName()));
	if (!cached.open(QIODevice::WriteOnly) || cached.write("bad") != 3) return 1;
	cached.close();
	check("same size tampering fails recheck", !sample.verify(cached.fileName()));
	return failures;
}
