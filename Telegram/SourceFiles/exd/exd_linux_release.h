#pragma once

#include <QtCore/QCryptographicHash>
#include <QtCore/QDateTime>
#include <QtCore/QFileInfo>
#include <QtCore/QJsonArray>
#include <QtCore/QJsonDocument>
#include <QtCore/QJsonObject>
#include <QtCore/QRegularExpression>
#include <QtCore/QUrl>
#include <QtCore/QVersionNumber>

namespace Exd::Update::LinuxRelease {

inline const auto Page = QStringLiteral(
	"https://github.com/Adiker/exDesktop/releases");
inline const auto Api = QStringLiteral(
	"https://api.github.com/repos/Adiker/exDesktop/releases?per_page=30");

[[nodiscard]] inline bool AssetRedirect(const QUrl &url) {
	// GitHub's signed CDN path includes the numeric repository ID.
	return url.toEncoded().startsWith(
		"https://release-assets.githubusercontent.com/github-production-release-asset/1490226749/")
		&& !url.path().contains(QStringLiteral(".."));
}

[[nodiscard]] inline bool Packaged(const QString &dir) {
	// The Arch recipe replaces the bundled launcher with /usr/bin/exdesktop.
	const auto path = QStringLiteral("/opt/exdesktop");
	return dir == path || (!dir.isEmpty() && dir == QFileInfo(path).canonicalFilePath());
}

[[nodiscard]] inline bool Portable(const QString &dir, const QString &exe) {
	const auto wrapper = QFileInfo(dir + QStringLiteral("/exDesktop"));
	return !Packaged(dir)
		&& exe == dir + QStringLiteral("/exDesktop-bin")
		&& wrapper.isFile() && wrapper.isExecutable() && !wrapper.isSymLink();
}

[[nodiscard]] inline QJsonObject Asset(
		const QJsonObject &release,
		const QString &name) {
	static const auto digest = QRegularExpression(
		QStringLiteral("\\Asha256:[0-9a-f]{64}\\z"));
	const auto url = Page + QStringLiteral("/download/")
		+ release.value("tag_name").toString() + '/' + name;
	auto result = QJsonObject();
	for (const auto &entry : release.value("assets").toArray()) {
		const auto item = entry.toObject();
		if (item.value("name").toString() != name) {
			continue;
		}
		const auto size = item.value("size").toInteger();
		if (!result.isEmpty()
			|| item.value("state").toString() != QStringLiteral("uploaded")
			|| item.value("browser_download_url").toString() != url
			|| !digest.match(item.value("digest").toString()).hasMatch()
			|| size <= 0 || size >= (1LL << 31)) {
			return {};
		}
		result = item;
	}
	return result;
}

[[nodiscard]] inline QJsonObject Select(
		int status,
		const QByteArray &bytes,
		bool beta,
		bool packaged) {
	if (status != 200) {
		return {};
	}
	static const auto format = QRegularExpression(QStringLiteral(
		"\\Av[1-9][0-9]{0,2}(?:\\.(?:0|[1-9][0-9]{0,2})){3}\\z"));
	static const auto marker = QRegularExpression(QStringLiteral(
		"<!-- exdesktop-fork-linux:[1-9][0-9]*:[0-9a-f]{40} -->"));
	auto best = QVersionNumber();
	auto result = QJsonObject();
	for (const auto &entry : QJsonDocument::fromJson(bytes).array()) {
		auto release = entry.toObject();
		const auto tag = release.value("tag_name").toString();
		const auto pre = release.value("prerelease");
		const auto published = QDateTime::fromString(
			release.value("published_at").toString(),
			Qt::ISODate);
		const auto page = Page + QStringLiteral("/tag/") + tag;
		if (release.value("draft").toBool(true)
			|| !pre.isBool() || (pre.toBool() && !beta)
			|| !format.match(tag).hasMatch()
			|| !marker.match(release.value("body").toString()).hasMatch()
			|| !published.isValid()
			|| release.value("html_url").toString() != page) {
			continue;
		}
		const auto version = tag.mid(1);
		const auto number = QVersionNumber::fromString(version);
		if (number <= best) {
			continue;
		}
		const auto name = QStringLiteral("exDesktop-linux-x64.%1.tar.gz").arg(version);
		const auto archive = Asset(release, name);
		const auto sums = Asset(release, QStringLiteral("SHA256SUMS"));
		// linux-build.yml emits exactly one sha256sum line. Check its
		// GitHub digest too, so a swapped archive cannot inherit the marker.
		const auto line = archive.value("digest").toString().mid(7).toLatin1()
			+ "  " + name.toLatin1() + '\n';
		const auto hash = QCryptographicHash::hash(line, QCryptographicHash::Sha256);
		const auto expected = QStringLiteral("sha256:") + QString::fromLatin1(hash.toHex());
		if (archive.isEmpty()
			|| Asset(release, QStringLiteral("BUILDINFO")).isEmpty()
			|| sums.value("size").toInteger() != line.size()
			|| sums.value("digest").toString() != expected) {
			continue;
		}
		if (packaged) {
			const auto revision = (version == QStringLiteral("7.5.1.3")) ? 2 : 1;
			const auto package = QStringLiteral("exdesktop-bin-%1-%2-x86_64.pkg.tar.zst")
				.arg(version).arg(revision);
			if (Asset(release, package).isEmpty()
				|| Asset(release, QStringLiteral("SHA256SUMS-arch")).isEmpty()) {
				continue;
			}
		}
		best = number;
		release.insert("assets", QJsonArray{ archive });
		result = release;
	}
	return result;
}

} // namespace Exd::Update::LinuxRelease
