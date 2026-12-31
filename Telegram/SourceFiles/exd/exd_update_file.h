#pragma once

#include <QtCore/QCryptographicHash>
#include <QtCore/QFile>

namespace Exd::Update {

struct UpdateFile {
	QString tag;
	QString url;
	QString name;
	QString digest;
	qint64 size = 0;

	bool operator==(const UpdateFile &) const = default;

	[[nodiscard]] bool verify(const QString &path) const {
		auto file = QFile(path);
		if (digest.isEmpty() || !file.open(QIODevice::ReadOnly)
			|| (size > 0 && file.size() != size)) {
			return false;
		}
		auto hash = QCryptographicHash(QCryptographicHash::Sha256);
		return hash.addData(&file)
			&& QString::fromLatin1(hash.result().toHex()) == digest;
	}
};

struct DownloadCache {
	UpdateFile file;
	QString path;
	quint64 revision = 0;

	// A tag can be republished. Even A -> B -> A invalidates A's callbacks.
	[[nodiscard]] bool select(const UpdateFile &next) {
		if (file == next) {
			return false;
		}
		file = next;
		path.clear();
		++revision;
		return true;
	}

	[[nodiscard]] bool current(quint64 id) const {
		return revision == id;
	}
};

} // namespace Exd::Update
