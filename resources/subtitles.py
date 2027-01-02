import hashlib
import io
import zipfile

from concurrent.futures import ThreadPoolExecutor
lazy from collections.abc import Iterable
lazy from pathlib import Path

import orjson
lazy import urllib3

from utils.errors import CharlotteError
from utils.logger import log
from utils.paths import app_root
from utils.strings import translate
from utils.version import __version__
lazy from utils.http import RETRIES
lazy from utils.reporter import Reporter


MIRROR = "DimbreathBot/AnimeGameData"
PARALLEL_DOWNLOADS = 8

BASENAME_FIXES = {
    "Cs_4131904_HaiDaoChuXian_Boy": "Cs_Activity_4001103_Summertime_Boy",
    "Cs_4131904_HaiDaoChuXian_Girl": "Cs_Activity_4001103_Summertime_Girl",
    "Cs_200211_WanYeXianVideo": "Cs_DQAQ200211_WanYeXianVideo",
    "Cs_MD_EQ4002802_WinterCampAlbedoConfront": "Cs_MD_EQ4002802_WinterCampAlbedoConfront_Boy",
}


def subtitle_dir() -> Path:
    return app_root() / "Subtitle"


def subtitle_path(name: str, lang: str) -> Path:
    return subtitle_dir() / lang / f"{name}_{lang}.srt"


def local_subtitle_path(stem: str, lang: str) -> Path | None:
    stem = BASENAME_FIXES.get(stem, stem)
    # Also looks for the name without _Boy or _Girl, which is used when both videos share a
    # subtitle.
    shared = stem.removesuffix("_Boy").removesuffix("_Girl")
    for name in (stem, shared):
        path = subtitle_path(name, lang)
        if path.exists():
            return path
    return None


def sync_marker() -> Path:
    # Delete this file to force subtitle re-sync.
    return subtitle_dir() / ".sync.json"


def stored_commit() -> str:
    try:
        marker = orjson.loads(sync_marker().read_text())
    except OSError, ValueError:
        return ""
    return marker.get("commit", "")


def write_commit(commit: str) -> None:
    try:
        sync_marker().write_bytes(orjson.dumps({"commit": commit}))
    except OSError as e:
        log.warning(translate("SUBTITLE_MARKER_FAILED", error=e))


def is_subtitle(rel: str) -> bool:
    # Rejects paths that lead outside the cache. Backslashes are rejected too since Windows also
    # treats them as separators.
    if "\\" in rel or ".." in rel.split("/"):
        return False
    return rel.startswith("Subtitle/") and rel.endswith(".srt")


def blob_sha(path: Path) -> str | None:
    # Git identifies a file by the SHA-1 of a short header and the file's bytes. We compute it to
    # tell whether a cached file matches the one in the mirror.
    try:
        data = path.read_bytes()
    except OSError:
        return None
    header = b"blob %d\x00" % len(data)
    return hashlib.sha1(header + data).hexdigest()


def fetch(http: urllib3.PoolManager, url: str, timeout: float = 10.0) -> bytes:
    try:
        response = http.request("GET", url, timeout=timeout)
    except urllib3.exceptions.HTTPError as e:
        raise CharlotteError(str(e)) from e
    if response.status != 200:
        raise CharlotteError(f"HTTP {response.status}")
    return response.data


def gitlab_commit(http: urllib3.PoolManager) -> str:
    url = (
        "https://gitlab.com/api/v4/projects/Dimbreath%2Fanimegamedata2/repository/commits"
        "?path=Subtitle&ref_name=main&per_page=1"
    )
    data = fetch(http, url)
    try:
        return orjson.loads(data)[0]["id"]
    except ValueError, KeyError, IndexError:
        raise CharlotteError(translate("SUBTITLE_RESPONSE_UNKNOWN")) from None


def gitlab_archive(http: urllib3.PoolManager) -> dict[str, bytes]:
    url = (
        "https://gitlab.com/Dimbreath/animegamedata2/-/archive/main/"
        "animegamedata2-main.zip?path=Subtitle"
    )
    data = fetch(http, url, timeout=120.0)
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise CharlotteError(translate("SUBTITLE_ARCHIVE_INVALID")) from e

    files = {}
    with archive:
        for name in archive.namelist():
            # Drops the first folder of animegamedata2-main-Subtitle/Subtitle/<LANG>/<file>.srt to
            # put the file under the app's Subtitle/.
            _, _, rel = name.partition("/")
            if is_subtitle(rel):
                files[rel] = archive.read(name)
    return files


def github_commit(http: urllib3.PoolManager) -> str:
    url = f"https://api.github.com/repos/{MIRROR}/commits?path=Subtitle&sha=main&per_page=1"
    data = fetch(http, url)
    try:
        return orjson.loads(data)[0]["sha"]
    except ValueError, KeyError, IndexError:
        raise CharlotteError(translate("SUBTITLE_RESPONSE_UNKNOWN")) from None


def github_changes(http: urllib3.PoolManager, commit: str) -> list[str]:
    url = f"https://api.github.com/repos/{MIRROR}/git/trees/{commit}:Subtitle?recursive=1"
    data = fetch(http, url)
    try:
        entries = orjson.loads(data)["tree"]
    except ValueError, KeyError:
        raise CharlotteError(translate("SUBTITLE_RESPONSE_UNKNOWN")) from None

    changed = []
    for entry in entries:
        rel = f"Subtitle/{entry['path']}"
        if entry["type"] != "blob" or not is_subtitle(rel):
            continue
        if blob_sha(app_root() / rel) != entry["sha"]:
            changed.append(rel)
    return changed


def write_subtitles(
    files: Iterable[tuple[str, bytes]], count: int, commit: str, reporter: Reporter
) -> None:
    try:
        with reporter.task("subtitles", count, unit="file") as task:
            for rel, data in files:
                # The next checkpoint of the pipeline reports the cancel.
                if reporter.cancel_requested():
                    return
                target = app_root() / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                task.advance()
    except OSError as e:
        log.warning(translate("SUBTITLE_WRITE_FAILED", error=e))
        return

    write_commit(commit)
    log.info(translate("SUBTITLES_SYNCED", count=count, path=subtitle_dir()))


def sync_from_gitlab(http: urllib3.PoolManager, commit: str, reporter: Reporter) -> None:
    if commit == stored_commit():
        return

    log.info(translate("SUBTITLE_UPDATE_FOUND", source="GitLab"))
    files = gitlab_archive(http)
    if not files:
        log.warning(translate("SUBTITLE_ARCHIVE_EMPTY"))
        return
    write_subtitles(files.items(), len(files), commit, reporter)


def sync_from_github(http: urllib3.PoolManager, reporter: Reporter) -> None:
    commit = github_commit(http)
    if commit == stored_commit():
        return

    log.info(translate("SUBTITLE_UPDATE_FOUND", source="GitHub"))
    changed = github_changes(http, commit)

    def download(rel: str) -> bytes:
        return fetch(http, f"https://raw.githubusercontent.com/{MIRROR}/{commit}/{rel}")

    # Queues a few downloads at a time so that the sync stops quickly after a cancel or a failed
    # write. The executor waits for all queued files before it closes.
    with ThreadPoolExecutor(PARALLEL_DOWNLOADS) as executor:
        downloads = executor.map(download, changed, buffersize=PARALLEL_DOWNLOADS)
        write_subtitles(zip(changed, downloads, strict=True), len(changed), commit, reporter)


class SubtitleSync:
    """Updates the local cache when the upstream commit for Subtitle/ differs from the one in
    Subtitle/.sync.json. The GitHub mirror is used when GitLab fails.

    Asks GitLab for its commit on a thread right away so that the first file can start without
    waiting for the answer. The rest runs in `finish` on the main thread, where progress and cancels
    are handled."""

    def __init__(self, reporter: Reporter):
        self.reporter = reporter
        self.finished = False
        self.http = urllib3.PoolManager(
            maxsize=PARALLEL_DOWNLOADS,
            retries=RETRIES,
            headers={"User-Agent": f"charlotte/{__version__}"},
        )
        executor = ThreadPoolExecutor(max_workers=1)
        self.commit = executor.submit(gitlab_commit, self.http)
        executor.shutdown(wait=False)

    def finish(self) -> None:
        """Brings the cache up to date, which has to happen before a file's subtitles are read. Only
        the first call in a run does anything."""
        if self.finished:
            return
        self.finished = True

        try:
            sync_from_gitlab(self.http, self.commit.result(), self.reporter)
            return
        except CharlotteError as e:
            log.warning(translate("SUBTITLE_TRYING_MIRROR", error=e))

        try:
            sync_from_github(self.http, self.reporter)
        except CharlotteError as e:
            log.warning(translate("SUBTITLE_SYNC_SKIPPED", error=e))
