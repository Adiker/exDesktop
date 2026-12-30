#include "exd/exd_update.h"
#include "exd/exd_update_file.h"
#ifdef Q_OS_LINUX
#include "exd/exd_linux_release.h"
#include <QtCore/QStandardPaths>
#endif
#include "core/application.h"
#include "exd/exd_config.h"
#include <QtCore/QCoreApplication>
#include <QtCore/QDir>
#include <QtCore/QFile>
#include <QtCore/QJsonArray>
#include <QtCore/QProcess>
#include <QtCore/QStorageInfo>
#include <QtCore/QPointer>
#include <QtCore/QUuid>
#include <QtCore/QSysInfo>
#include <QtCore/QFileInfo>
#include <QtCore/QDateTime>

#include "base/timer.h"
#include "core/version.h"
#include "ui/basic_click_handlers.h"

#include <QtCore/QJsonDocument>
#include <QtCore/QJsonObject>
#include <QtNetwork/QNetworkAccessManager>
#include <QtNetwork/QNetworkReply>
#include <QtNetwork/QNetworkRequest>

namespace Exd::Update {

QString ReleasesUrl() {
#ifdef Q_OS_LINUX
	return LinuxRelease::Page;
#else
	return u"https://github.com/metawka/exDesktop/releases"_q;
#endif
}

namespace {

constexpr auto kExdBase = AppVersionStr;
constexpr auto kExdBaseNumber = AppVersion;
constexpr auto kExdBuild = 1;
constexpr auto kExdSuffix = "";
constexpr auto kCheckInterval = 6 * 60 * 60 * crl::time(1000);
constexpr auto kFirstCheckDelay = 10 * crl::time(1000);

struct State {
	quint64 checkId = 0;
	QNetworkAccessManager *manager = nullptr;
	rpl::variable<bool> available = false;
	QString version;
	QString url;
	DownloadCache cache;
	QPointer<QNetworkReply> downloadReply;
	QString notes;
	QDateTime published;
	bool prerelease = false;
	bool newer = false;
	rpl::variable<float64> progress = -1.;
	bool downloading = false;
	bool installAfterDownload = false;
	std::unique_ptr<base::Timer> timer;
};

State &Instance() {
	static auto result = State();
	return result;
}

[[nodiscard]] std::vector<int> Parse(QString version) {
	if (version.startsWith('v') || version.startsWith('V')) {
		version = version.mid(1);
	}
	auto result = std::vector<int>();
	auto stable = 1;
	for (const auto &part : version.split('.')) {
		auto digits = QString();
		auto index = 0;
		for (; index != part.size(); ++index) {
			if (!part[index].isDigit()) {
				break;
			}
			digits += part[index];
		}
		if (index != part.size()) {
			stable = 0;
		}
		result.push_back(digits.toInt());
	}
	result.resize(4);
	result.push_back(stable);
	return result;
}

[[nodiscard]] std::vector<int> Current() {
	auto result = Parse(QString::fromLatin1(kExdBase));
	result.resize(3);
	result.push_back(kExdBuild);
	result.push_back(QByteArray(kExdSuffix).isEmpty() ? 1 : 0);
	return result;
}

enum class Kind {
	None,
	Setup,
	Portable,
	Linux,
	Mac,
};

[[maybe_unused]] [[nodiscard]] bool Installed() {
	return QFile::exists(
		QCoreApplication::applicationDirPath() + u"/unins000.exe"_q);
}

[[nodiscard]] Kind CurrentKind() {
#if defined Q_OS_WIN
	return Installed() ? Kind::Setup : Kind::Portable;
#elif defined Q_OS_MAC
	return Kind::Mac;
#elif defined Q_OS_LINUX
	return (QSysInfo::buildCpuArchitecture() == u"x86_64"_q)
		? Kind::Linux
		: Kind::None;
#else
	return Kind::None;
#endif
}

[[nodiscard]] QString BundlePath() {
	return QDir(QCoreApplication::applicationDirPath() + u"/../.."_q)
		.canonicalPath();
}

[[nodiscard]] QString TargetPath() {
	switch (CurrentKind()) {
	case Kind::Setup:
	case Kind::Portable:
	case Kind::Linux:
		return QCoreApplication::applicationDirPath();
	case Kind::Mac: {
		const auto bundle = BundlePath();
		return bundle.endsWith(u".app"_q) ? bundle : QString();
	}
	case Kind::None: break;
	}
	return QString();
}

[[nodiscard]] bool Writable() {
	const auto kind = CurrentKind();
	if (kind == Kind::Setup) {
		return true;
	}
	const auto target = TargetPath();
	if (target.isEmpty()) {
		return false;
	}
	const auto check = (kind == Kind::Mac)
		? QFileInfo(target).absolutePath()
		: target;
	return QFileInfo(check).isWritable();
}

[[nodiscard]] bool AssetMatches(const QString &name) {
	switch (CurrentKind()) {
	case Kind::Setup:
		return name.startsWith(u"exDesktop-setup-x64"_q)
			&& name.endsWith(u".exe"_q);
	case Kind::Portable:
		return name.startsWith(u"exDesktop-portable-x64."_q)
			&& name.endsWith(u".zip"_q);
	case Kind::Linux:
		return name.startsWith(u"exDesktop-linux-x64."_q)
			&& name.endsWith(u".tar.gz"_q);
	case Kind::Mac: {
		const auto arch = (QSysInfo::buildCpuArchitecture() == u"arm64"_q)
			? u"arm64"_q
			: u"x64"_q;
		return name.startsWith(u"exDesktop-macos-"_q + arch + '.')
			&& name.endsWith(u".zip"_q);
	}
	case Kind::None: break;
	}
	return false;
}

[[nodiscard]] bool Installable() {
#ifdef Q_OS_LINUX
	const auto &state = Instance();
	if (!state.newer
		|| (state.prerelease && !Exd::Bool(u"exd_update_beta"_q))
		|| !LinuxRelease::Portable(TargetPath(), QCoreApplication::applicationFilePath())) {
		return false;
	}
#endif
	return (CurrentKind() != Kind::None)
		&& !Instance().cache.file.url.isEmpty()
		&& Writable();
}

void SelectFile(const UpdateFile &file) {
	auto &state = Instance();
	if (state.cache.select(file)) {
		state.installAfterDownload = false;
		state.downloading = false;
		if (const auto reply = state.downloadReply.data()) {
			state.downloadReply.clear();
			reply->abort();
		}
		state.progress = -1.;
	}
}

void Verify(const QString &path, Fn<void(bool)> done) {
	const auto &cache = Instance().cache;
	const auto file = cache.file;
	const auto revision = cache.revision;
	crl::async([=] {
		const auto ok = file.verify(path);
		crl::on_main([=] {
			if (!Instance().cache.current(revision)) {
				QFile::remove(path);
				return;
			}
			done(ok && Installable());
		});
	});
}

[[nodiscard]] QString Quoted(QString value, bool shell) {
	if (shell) {
		value.replace(u"'"_q, u"'\\''"_q);
	} else {
		value.replace(u"'"_q, u"''"_q);
	}
	return '\'' + value + '\'';
}

[[nodiscard]] bool WriteScript(const QString &path, const QString &text) {
	auto file = QFile(path);
	if (!file.open(QIODevice::WriteOnly | QIODevice::Truncate)) {
		return false;
	}
	file.write(text.toUtf8());
	file.close();
	return true;
}

constexpr auto kMaxAttempts = 2;
constexpr auto kSpaceFactor = 6;
constexpr auto kCleanAge = 15 * 60;

[[nodiscard]] QString UpdatesFolder() {
#ifdef Q_OS_LINUX
	return QStandardPaths::writableLocation(QStandardPaths::CacheLocation)
		+ u"/exDesktop/update"_q;
#else
	return QDir::tempPath() + u"/exDesktop/update"_q;
#endif
}

void CleanUpdates(const QString &keep = QString()) {
	const auto now = QDateTime::currentDateTime();
	const auto list = QDir(UpdatesFolder()).entryInfoList(
		QDir::Dirs | QDir::NoDotAndDotDot | QDir::NoSymLinks);
	for (const auto &info : list) {
		if (QUuid(u"{"_q + info.fileName() + u"}"_q).isNull()
			|| info.absoluteFilePath() == keep
			|| info.lastModified().secsTo(now) < kCleanAge) {
			continue;
		}
		QDir(info.absoluteFilePath()).removeRecursively();
	}
}

[[nodiscard]] int Attempts(const QString &version) {
	return (Exd::String(u"exd_update_attempt"_q) == version)
		? Exd::Int(u"exd_update_attempts"_q)
		: 0;
}

void AddAttempt(const QString &version) {
	const auto count = Attempts(version) + 1;
	auto &config = Exd::Config::Instance();
	config.setString(u"exd_update_attempt"_q, version);
	config.setInt(u"exd_update_attempts"_q, count);
	config.saveNow();
}

[[nodiscard]] bool StartReplace(const QString &archive) {
	const auto folder = QFileInfo(archive).absolutePath();
	const auto stage = folder + u"/stage"_q;
	const auto target = TargetPath();
	const auto pid = QString::number(QCoreApplication::applicationPid());
	switch (CurrentKind()) {
	case Kind::Portable: {
		const auto exe = QCoreApplication::applicationFilePath();
		const auto own = QFileInfo(exe).fileName();
		const auto renamed = own.compare(
			u"Telegram.exe"_q,
			Qt::CaseInsensitive) != 0;
		const auto script = folder + u"/update.ps1"_q;
		const auto text = QStringList{
			u"Wait-Process -Id "_q + pid + u" -ErrorAction SilentlyContinue"_q,
			u"$stage = "_q + Quoted(QDir::toNativeSeparators(stage), false),
			u"Expand-Archive -LiteralPath "_q
				+ Quoted(QDir::toNativeSeparators(archive), false)
				+ u" -DestinationPath $stage -Force"_q,
			u"$src = $stage"_q,
			u"$inner = @(Get-ChildItem -LiteralPath $stage)"_q,
			u"if ($inner.Count -eq 1 -and $inner[0].PSIsContainer) "
				"{ $src = $inner[0].FullName }"_q,
			u"robocopy $src "_q
				+ Quoted(QDir::toNativeSeparators(target), false)
				+ (renamed ? u" /XF Telegram.exe"_q : QString())
				+ u" /E /R:20 /W:1 /NFL /NDL /NJH /NJS | Out-Null"_q,
			(renamed
				? (u"Copy-Item -LiteralPath "
					"(Join-Path $src 'Telegram.exe') -Destination "_q
					+ Quoted(QDir::toNativeSeparators(exe), false)
					+ u" -Force"_q)
				: QString()),
			u"Remove-Item -LiteralPath $stage -Recurse -Force "
				"-ErrorAction SilentlyContinue"_q,
			u"Remove-Item -LiteralPath "_q
				+ Quoted(QDir::toNativeSeparators(archive), false)
				+ u" -Force -ErrorAction SilentlyContinue"_q,
			u"Start-Process -FilePath "_q
				+ Quoted(QDir::toNativeSeparators(exe), false),
		}.join(u"\r\n"_q);
		return WriteScript(script, text)
			&& QProcess::startDetached(u"powershell"_q, {
				u"-NoProfile"_q,
				u"-ExecutionPolicy"_q,
				u"Bypass"_q,
				u"-WindowStyle"_q,
				u"Hidden"_q,
				u"-File"_q,
				QDir::toNativeSeparators(script),
			});
	}
	case Kind::Linux: {
		const auto wrapper = target + u"/exDesktop"_q;
		const auto script = folder + u"/update.sh"_q;
		const auto text = QStringList{
			u"while kill -0 "_q + pid + u" 2>/dev/null; do sleep 1; done"_q,
			u"STAGE="_q + Quoted(stage, true),
			u"mkdir -p \"$STAGE\" || exit 1"_q,
			u"tar -xzf "_q + Quoted(archive, true)
				+ u" -C \"$STAGE\" || exit 1"_q,
			u"SRC=\"$STAGE/exDesktop\""_q,
			u"test -x \"$SRC/exDesktop\" && test -x \"$SRC/exDesktop-bin\" || exit 1"_q,
			u"echo "_q + Quoted(Instance().version.mid(1), true)
				+ u" > \"$SRC/.exdesktop-version\" || exit 1"_q,
			u"cp -Rf \"$SRC\"/. "_q + Quoted(target, true) + u"/ || exit 1"_q,
			u"nohup "_q + Quoted(wrapper, true)
				+ u" >/dev/null 2>&1 &"_q,
		}.join('\n') + '\n';
		return WriteScript(script, text)
			&& QProcess::startDetached(u"/bin/sh"_q, { script });
	}
	case Kind::Mac: {
		const auto old = target + u".old"_q;
		const auto script = folder + u"/update.sh"_q;
		const auto text = QStringList{
			u"while kill -0 "_q + pid + u" 2>/dev/null; do sleep 1; done"_q,
			u"STAGE="_q + Quoted(stage, true),
			u"TARGET="_q + Quoted(target, true),
			u"OLD="_q + Quoted(old, true),
			u"mkdir -p \"$STAGE\" || exit 1"_q,
			u"ditto -x -k "_q + Quoted(archive, true)
				+ u" \"$STAGE\" || exit 1"_q,
			u"APP=$(find \"$STAGE\" -maxdepth 1 -name '*.app' | head -n 1)"_q,
			u"[ -n \"$APP\" ] || exit 1"_q,
			u"rm -rf \"$OLD\""_q,
			u"mv \"$TARGET\" \"$OLD\" || exit 1"_q,
			u"if ditto \"$APP\" \"$TARGET\"; then rm -rf \"$OLD\"; "
				"else rm -rf \"$TARGET\"; mv \"$OLD\" \"$TARGET\"; fi"_q,
			u"xattr -dr com.apple.quarantine \"$TARGET\" 2>/dev/null"_q,
			u"open \"$TARGET\""_q,
		}.join('\n') + '\n';
		return WriteScript(script, text)
			&& QProcess::startDetached(u"/bin/sh"_q, { script });
	}
	case Kind::Setup:
	case Kind::None: break;
	}
	return false;
}

void RunInstaller(const QString &path) {
	Instance().downloading = true;
	Verify(path, [=](bool ok) {
		Instance().downloading = false;
		Instance().installAfterDownload = false;
		if (!ok) {
			QFile::remove(path);
			Instance().cache.path = QString();
			Instance().progress = -1.;
			return;
		}
		const auto started = (CurrentKind() == Kind::Setup)
			? QProcess::startDetached(path, {
				u"/SILENT"_q,
				u"/SUPPRESSMSGBOXES"_q,
				u"/NORESTART"_q,
				u"/CLOSEAPPLICATIONS"_q,
				u"/RESTARTAPPLICATIONS"_q,
			})
			: StartReplace(path);
		if (started) {
			AddAttempt(Instance().version);
			Core::Quit();
		}
	});
}

void Download(bool install) {
	auto &state = Instance();
	if (!Installable()) {
		return;
	}
	state.installAfterDownload = state.installAfterDownload || install;
	if (state.downloading) {
		return;
	}
	const auto revision = state.cache.revision;
	const auto verified = [=](const QString &path) {
		Verify(path, [=](bool ok) {
			auto &state = Instance();
			state.downloading = false;
			if (!ok) {
				state.cache.path.clear();
				state.installAfterDownload = false;
				state.progress = -1.;
				QFile::remove(path);
				return;
			}
			state.cache.path = path;
			state.progress = 1.;
			if (state.installAfterDownload && state.cache.current(revision)) {
				RunInstaller(path);
			}
		});
	};
	if (!state.cache.path.isEmpty() && QFile::exists(state.cache.path)) {
		state.downloading = true;
		verified(state.cache.path);
		return;
	}
	CleanUpdates();
	QDir().mkpath(UpdatesFolder());
	const auto storage = QStorageInfo(UpdatesFolder());
	if (storage.isValid()
		&& storage.bytesAvailable() < kSpaceFactor * state.cache.file.size) {
		state.progress = -1.;
		return;
	}
	const auto folder = UpdatesFolder()
		+ '/'
		+ QUuid::createUuid().toString(QUuid::WithoutBraces);
	QDir().mkpath(folder);
	const auto path = folder + '/' + state.cache.file.name;
	const auto file = std::make_shared<QFile>(path);
	if (!file->open(QIODevice::WriteOnly)) {
		state.progress = -1.;
		return;
	}
	state.downloading = true;
	state.progress = 0.;
	if (!state.manager) {
		state.manager = new QNetworkAccessManager(qApp);
	}
	auto request = QNetworkRequest(QUrl(state.cache.file.url));
	request.setRawHeader("User-Agent", "exDesktop");
#ifdef Q_OS_LINUX
	request.setAttribute(QNetworkRequest::RedirectPolicyAttribute,
		QNetworkRequest::UserVerifiedRedirectPolicy);
	request.setMaximumRedirectsAllowed(1);
	request.setTransferTimeout(60000);
#else
	request.setAttribute(QNetworkRequest::RedirectPolicyAttribute,
		QNetworkRequest::NoLessSafeRedirectPolicy);
#endif
	const auto reply = state.manager->get(request);
	state.downloadReply = reply;
#ifdef Q_OS_LINUX
	QObject::connect(reply, &QNetworkReply::redirected, [=](const QUrl &url) {
		if (LinuxRelease::AssetRedirect(url)) {
			reply->redirectAllowed();
		} else {
			reply->abort();
		}
	});
#endif
	QObject::connect(reply, &QNetworkReply::readyRead, [=] {
		file->write(reply->readAll());
	});
	QObject::connect(reply, &QNetworkReply::downloadProgress, [=](
			qint64 received,
			qint64 total) {
		if (total > 0 && Instance().cache.current(revision)) {
			Instance().progress = std::clamp(
				float64(received) / float64(total),
				0.,
				0.99);
		}
	});
	QObject::connect(reply, &QNetworkReply::finished, [=] {
		reply->deleteLater();
		auto &state = Instance();
		if (!state.cache.current(revision)) {
			file->close();
			QFile::remove(path);
			return;
		}
		file->write(reply->readAll());
		file->close();
		state.downloadReply.clear();
		auto ok = (reply->error() == QNetworkReply::NoError);
#ifdef Q_OS_LINUX
		ok = ok && (reply->attribute(QNetworkRequest::HttpStatusCodeAttribute).toInt() == 200)
			&& (file->size() == state.cache.file.size);
#endif
		if (!ok) {
			state.downloading = false;
			state.installAfterDownload = false;
			state.progress = -1.;
			QFile::remove(path);
			return;
		}
		verified(path);
	});
}

void Apply(const QJsonObject &object, Fn<void(CheckResult)> done) {
	const auto tag = object.value(u"tag_name"_q).toString();
	if (tag.isEmpty() || object.value(u"draft"_q).toBool()) {
		if (done) {
			done(CheckResult::Failed);
		}
		return;
	}
	auto &state = Instance();
	state.version = tag;
	state.notes = object.value(u"body"_q).toString();
	state.published = QDateTime::fromString(
		object.value(u"published_at"_q).toString(),
		Qt::ISODate).toLocalTime();
	state.prerelease = object.value(u"prerelease"_q).toBool();
	const auto page = object.value(u"html_url"_q).toString();
	state.url = page.startsWith(ReleasesUrl() + '/')
		? page
		: QString();
	auto file = UpdateFile();
	for (const auto &asset : object.value(u"assets"_q).toArray()) {
		const auto info = asset.toObject();
		const auto name = info.value(u"name"_q).toString();
		const auto url = info.value(u"browser_download_url"_q).toString();
		const auto digest = info.value(u"digest"_q).toString();
		if (AssetMatches(name)
			&& !name.contains('/')
			&& !name.contains('\\')
			&& url.startsWith(ReleasesUrl() + u"/download/"_q)
			&& digest.startsWith(u"sha256:"_q)) {
			file = {
				.tag = tag,
				.url = url,
				.name = name,
				.digest = digest.mid(7).toLower(),
				.size = info.value(u"size"_q).toInteger(),
			};
			break;
		}
	}
	SelectFile(file);
	state.newer = (Parse(tag) > Current());
	state.available = state.newer
		&& (Exd::String(u"exd_update_skip"_q) != tag);
	if (state.available.current()) {
		const auto mode = Exd::Int(u"auto_update"_q);
		if ((mode == 0 || mode == 1) && Attempts(tag) < kMaxAttempts) {
			Download(mode == 0);
		}
	}
	if (done) {
		done(state.newer ? CheckResult::Available : CheckResult::Latest);
	}
}

#ifdef Q_OS_LINUX
void Check(Fn<void(CheckResult)> done = nullptr) {
	auto &state = Instance();
	if (!state.manager) {
		state.manager = new QNetworkAccessManager(qApp);
	}
	const auto id = ++state.checkId;
	const auto beta = Exd::Bool(u"exd_update_beta"_q);
	auto request = QNetworkRequest(QUrl(LinuxRelease::Api));
	request.setRawHeader("Accept", "application/vnd.github+json");
	request.setRawHeader("User-Agent", "exDesktop");
	request.setAttribute(QNetworkRequest::RedirectPolicyAttribute,
		QNetworkRequest::ManualRedirectPolicy);
	request.setTransferTimeout(10000);
	const auto reply = state.manager->get(request);
	QObject::connect(reply, &QNetworkReply::finished, [=] {
		reply->deleteLater();
		auto &state = Instance();
		if (id != state.checkId) {
			if (done) {
				done(CheckResult::Failed);
			}
			return;
		}
		const auto release = (reply->error() == QNetworkReply::NoError
				&& CurrentKind() == Kind::Linux
				&& beta == Exd::Bool(u"exd_update_beta"_q))
			? LinuxRelease::Select(
				reply->attribute(QNetworkRequest::HttpStatusCodeAttribute).toInt(),
				reply->readAll(),
				beta,
				LinuxRelease::Packaged(TargetPath()))
			: QJsonObject();
		if (release.isEmpty()) {
			state.newer = false;
			SelectFile({});
			state.prerelease = false;
			state.published = {};
			state.url.clear();
			state.version.clear();
			state.notes.clear();
			state.available = false;
		}
		Apply(release, done);
	});
}
#else
void CheckApi(Fn<void(CheckResult)> done) {
	auto &state = Instance();
	if (!state.manager) {
		state.manager = new QNetworkAccessManager(qApp);
	}
	const auto beta = Exd::Bool(u"exd_update_beta"_q);
	auto request = QNetworkRequest(QUrl(beta
		? u"https://api.github.com/repos/metawka/exDesktop/releases?per_page=10"_q
		: u"https://api.github.com/repos/metawka/exDesktop/releases/latest"_q));
	request.setRawHeader("Accept", "application/vnd.github+json");
	request.setRawHeader("User-Agent", "exDesktop");
	const auto reply = state.manager->get(request);
	QObject::connect(reply, &QNetworkReply::finished, [=] {
		reply->deleteLater();
		if (reply->error() != QNetworkReply::NoError) {
			if (done) {
				done(CheckResult::Failed);
			}
			return;
		}
		const auto document = QJsonDocument::fromJson(reply->readAll());
		if (!beta) {
			Apply(document.object(), done);
			return;
		}
		for (const auto &item : document.array()) {
			const auto object = item.toObject();
			if (!object.value(u"draft"_q).toBool()) {
				Apply(object, done);
				return;
			}
		}
		if (done) {
			done(CheckResult::Failed);
		}
	});
}

void Check(Fn<void(CheckResult)> done = nullptr) {
	auto &state = Instance();
	if (!state.manager) {
		state.manager = new QNetworkAccessManager(qApp);
	}
	const auto beta = Exd::Bool(u"exd_update_beta"_q);
	auto request = QNetworkRequest(QUrl(
		u"https://raw.githubusercontent.com/metawka/exDesktop/main/"_q
		+ (beta ? u"latest-beta.json"_q : u"latest.json"_q)));
	request.setRawHeader("User-Agent", "exDesktop");
	request.setAttribute(
		QNetworkRequest::CacheLoadControlAttribute,
		QNetworkRequest::AlwaysNetwork);
	request.setTransferTimeout(10000);
	const auto reply = state.manager->get(request);
	QObject::connect(reply, &QNetworkReply::finished, [=] {
		reply->deleteLater();
		const auto object = (reply->error() == QNetworkReply::NoError)
			? QJsonDocument::fromJson(reply->readAll()).object()
			: QJsonObject();
		if (object.value(u"tag_name"_q).toString().isEmpty()) {
			CheckApi(done);
			return;
		}
		Apply(object, done);
	});
}

#endif // Q_OS_LINUX

} // namespace

void Start() {
	auto &state = Instance();
	if (state.timer) {
		return;
	}
	crl::async([] { CleanUpdates(); });
	state.timer = std::make_unique<base::Timer>([] {
		Check();
		Instance().timer->callOnce(kCheckInterval);
	});
	state.timer->callOnce(kFirstCheckDelay);
}

void CheckNow(Fn<void(CheckResult)> done) {
	Check(std::move(done));
}

int Build() {
	return kExdBuild;
}

int BaseVersion() {
	return kExdBaseNumber;
}

QString VersionText() {
	return QString::fromLatin1(kExdBase)
		+ '.'
		+ QString::number(kExdBuild)
		+ QString::fromLatin1(kExdSuffix);
}

rpl::producer<bool> AvailableValue() {
	return Instance().available.value();
}

QString AvailableVersion() {
	return Instance().version;
}

void Install() {
	auto &state = Instance();
	if (Installable()) {
		Download(true);
	} else {
		OpenRelease();
	}
}

Release LatestRelease() {
	const auto &state = Instance();
	const auto installable = Installable();
	return {
		.version = state.version,
		.notes = state.notes,
		.published = state.published,
		.prerelease = state.prerelease,
		.newer = state.newer,
		.installable = installable,
		.size = (CurrentKind() == Kind::Linux && !installable) ? 0 : state.cache.file.size,
	};
}

rpl::producer<float64> ProgressValue() {
	return Instance().progress.value();
}

void Skip() {
	auto &state = Instance();
	Exd::Config::Instance().setString(u"exd_update_skip"_q, state.version);
	state.available = false;
}

void OpenAllReleases() {
	UrlClickHandler::Open(ReleasesUrl());
}

void OpenRelease() {
	const auto &url = Instance().url;
	UrlClickHandler::Open(url.isEmpty()
		? ReleasesUrl() + u"/latest"_q
		: url);
}

} // namespace Exd::Update
