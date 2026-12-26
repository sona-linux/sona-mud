"""Soundpacks kept in a GitHub repository: install only the files a game needs,
check for new versions when connecting, and download only what changed.

A repository like jlvp1998/frontier-soundpack holds a whole Windows MUSHclient
folder; the game's sounds and scripts are only part of it. GitHub lists every
file of a commit with its git "blob" fingerprint, so:

- installing downloads the chosen paths file by file, checks each file's
  fingerprint, and skips files that are already there and right (so a cut-off
  download goes on where it stopped);
- an update compares the newest commit's list with the one recorded at the
  last install, and downloads only new and changed files;
- the commit installed is written to the pack's own version file
  (updater/installed.txt for Frontier), which its script tells the game;
- a pack may sit in a folder of its repository (Prometheus keeps its
  MUSHclient folder in prometheus/): its files go straight into the
  pack's own folder;
- sounds kept with Git LFS are only a small "pointer" in GitHub's list
  and raw files: the real file comes from GitHub's LFS address, and is
  checked against the pointer's SHA-256 fingerprint. A pointer is never
  written in place of a sound.

Nothing outside the pack's folder is written, and only files Sona MUD
installed itself are ever removed.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

USER_AGENT = "Sona-MUD/1.0 (+https://github.com/chasecichorz/Sona)"
MANIFEST_NAME = ".sona-mud-github.json"
# GitHub's addresses. Tests point these at a stand-in on this computer.
API_BASE = os.environ.get("SONA_MUD_GITHUB_API", "https://api.github.com")
RAW_BASE = os.environ.get("SONA_MUD_GITHUB_RAW", "https://raw.githubusercontent.com")
LFS_BASE = os.environ.get("SONA_MUD_GITHUB_LFS", "https://media.githubusercontent.com/media")
# Git LFS pointers are small text files that start like this.
_LFS_HEAD = b"version https://git-lfs.github.com/spec/v1"
_LFS_MAX = 1024

ProgressFn = Callable[[str, int, str], None]


@dataclass(frozen=True)
class GithubPackSource:
    """Where a soundpack lives on GitHub, and which of its files a game needs."""

    repo: str  # "owner/name"
    branch: str = "main"
    # Folders (ending in "/") or single files to install, relative to the repository.
    paths: tuple[str, ...] = ()
    # The pack's own record of the commit it has (written after each install/update),
    # relative to the pack's folder.
    version_file: str = ""
    # The repository folder that holds the pack (ending in "/"): its files go
    # straight into the pack's folder, without this part of their path.
    prefix: str = ""
    # A file (repository path) that shows a folder holds this pack when Sona MUD
    # did not install it file by file (an older Sona MUD unpacked GitHub's zip).
    # Such a pack is taken on: its first check compares every file, and no file
    # of it is ever removed, because Sona MUD has no record of installing them.
    marker: str = ""

    def wants(self, path: str) -> bool:
        if self.prefix and not path.startswith(self.prefix):
            return False
        if not self.paths:
            return True
        return any(path == p or (p.endswith("/") and path.startswith(p)) for p in self.paths)

    def local(self, path: str) -> str:
        """Where a repository file goes, relative to the pack's folder."""
        if self.prefix and path.startswith(self.prefix):
            return path[len(self.prefix):]
        return path


@dataclass
class PackUpdate:
    """What an update would change (from check_for_update)."""

    current: str
    latest: str
    changed: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    download_bytes: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def file_count(self) -> int:
        return len(self.changed) + len(self.removed)


class PackError(RuntimeError):
    """A problem with a GitHub soundpack, already said in plain words."""


# ------------------------------------------------------------------ plain words
def explain_error(exc: BaseException) -> str:
    """One plain sentence saying why a soundpack download, import or update failed."""
    if isinstance(exc, PackError):
        return str(exc)
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (403, 429):
            return ("GitHub's hourly limit for this internet address was reached. "
                    "Try again in an hour.")
        if exc.code == 404:
            return "The soundpack was not found at its address (error 404). It may have moved."
        if exc.code >= 500:
            return f"The download server had a problem (error {exc.code}). Try again later."
        return f"The download server refused the request (error {exc.code})."
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return "The download server took too long to answer. Check the internet connection and try again."
        if isinstance(reason, socket.gaierror):
            return "The download server could not be found. Check the internet connection."
        return f"Could not reach the download server ({reason}). Check the internet connection."
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "The download stopped answering. Check the internet connection and try again."
    if isinstance(exc, zipfile.BadZipFile):
        return "The downloaded file is damaged or is not a soundpack archive."
    if isinstance(exc, FileNotFoundError):
        return f"The file was not found: {exc.filename or exc}."
    if isinstance(exc, PermissionError):
        return f"Sona MUD may not write there: {exc.filename or exc}."
    if isinstance(exc, OSError) and exc.errno == 28:
        return "There is not enough free disk space for the soundpack."
    if isinstance(exc, ValueError):
        return str(exc)
    return f"{type(exc).__name__}: {exc}"


# ------------------------------------------------------------------ helpers
def git_blob_sha(path: Path) -> str:
    """The git blob fingerprint of a file, as GitHub lists it."""
    h = hashlib.sha1()
    h.update(b"blob %d\0" % path.stat().st_size)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def blob_sha_of(data: bytes) -> str:
    """The git blob fingerprint of some bytes."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _safe_target(root: Path, rel: str) -> Path:
    clean = rel.replace("\\", "/")
    parts = clean.split("/")
    if not clean or clean.startswith("/") or ".." in parts or any(p == "" for p in parts):
        raise PackError(f"The soundpack lists a file with an unsafe name: {rel!r}")
    target = (root / clean).resolve()
    if not str(target).startswith(str(root.resolve()) + os.sep):
        raise PackError(f"The soundpack lists a file outside its folder: {rel!r}")
    return target


def _lfs_pointer(data: bytes) -> Optional[tuple[str, int]]:
    """(SHA-256, size) if data is a Git LFS pointer, else None."""
    if len(data) > _LFS_MAX or not data.startswith(_LFS_HEAD):
        return None
    oid, size = "", -1
    for line in data.decode("ascii", errors="replace").splitlines():
        if line.startswith("oid sha256:"):
            oid = line[len("oid sha256:"):].strip()
        elif line.startswith("size "):
            try:
                size = int(line[len("size "):].strip())
            except ValueError:
                return None
    if len(oid) != 64 or not all(c in "0123456789abcdef" for c in oid) or size < 0:
        return None
    return oid, size


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _raw_url(raw_base: str, src: GithubPackSource, commit: str, path: str) -> str:
    return f"{raw_base.rstrip('/')}/{src.repo}/{commit}/{urllib.parse.quote(path)}"


def _get(url: str, timeout: float, accept: str = "application/vnd.github+json") -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _get_json(url: str, timeout: float):
    try:
        return json.loads(_get(url, timeout).decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        raise PackError("GitHub sent an answer Sona MUD could not read.") from exc


def latest_commit(src: GithubPackSource, api_base: str = API_BASE, timeout: float = 10.0) -> str:
    """The newest commit on the pack's branch (one small GitHub API request)."""
    url = f"{api_base.rstrip('/')}/repos/{src.repo}/commits/{urllib.parse.quote(src.branch)}"
    sha = _get(url, timeout, accept="application/vnd.github.sha").decode("ascii", errors="replace").strip()
    if len(sha) < 7 or not all(c in "0123456789abcdef" for c in sha):
        raise PackError("GitHub did not say which version of the soundpack is the newest.")
    return sha


def remote_files(src: GithubPackSource, commit: str, api_base: str = API_BASE,
                 timeout: float = 30.0) -> dict[str, tuple[str, int]]:
    """{path: (blob sha, size)} of the pack's wanted files at a commit."""
    url = f"{api_base.rstrip('/')}/repos/{src.repo}/git/trees/{commit}?recursive=1"
    data = _get_json(url, timeout)
    if data.get("truncated"):
        raise PackError("GitHub's file list for this soundpack is too long to read in one go.")
    out: dict[str, tuple[str, int]] = {}
    for item in data.get("tree", []):
        if item.get("type") != "blob":
            continue
        path = str(item.get("path") or "")
        if path and src.wants(path):
            out[path] = (str(item.get("sha") or ""), int(item.get("size") or 0))
    if not out:
        raise PackError("The soundpack's repository has none of the files this game needs.")
    return out


def change_notes(src: GithubPackSource, old: str, new: str, api_base: str = API_BASE,
                 timeout: float = 10.0, limit: int = 5) -> list[str]:
    """First lines of the commit messages between two versions (newest first)."""
    if not old:
        return []
    url = f"{api_base.rstrip('/')}/repos/{src.repo}/compare/{old}...{new}"
    try:
        data = _get_json(url, timeout)
    except Exception:
        return []
    msgs = []
    for c in reversed(data.get("commits", [])):
        first = str(((c.get("commit") or {}).get("message") or "")).strip().splitlines()
        if first and first[0].strip():
            msgs.append(first[0].strip())
        if len(msgs) >= limit:
            break
    return msgs


def read_manifest(root: Path) -> dict:
    try:
        return json.loads((Path(root) / MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def is_github_pack(root: Path, src: GithubPackSource) -> bool:
    man = read_manifest(root)
    if man:
        return man.get("repo") == src.repo
    # Not installed file by file, but holds this pack (see GithubPackSource.marker).
    if not src.marker:
        return False
    try:
        return _safe_target(Path(root), src.local(src.marker)).is_file()
    except PackError:
        return False


def _write_manifest(root: Path, src: GithubPackSource, commit: str, files: dict[str, tuple[str, int]]) -> None:
    data = {
        "repo": src.repo,
        "branch": src.branch,
        "commit": commit,
        "files": {p: s for p, (s, _n) in sorted(files.items())},
    }
    tmp = Path(root) / (MANIFEST_NAME + ".part")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, Path(root) / MANIFEST_NAME)
    if src.version_file:
        vf = _safe_target(Path(root), src.local(src.version_file))
        vf.parent.mkdir(parents=True, exist_ok=True)
        vf.write_text(commit + "\n", encoding="utf-8")


# ------------------------------------------------------------------ download
def _save(url: str, part: Path, timeout: float) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(part, "wb") as out:
        while True:
            chunk = resp.read(1 << 16)
            if not chunk:
                break
            out.write(chunk)


def _download_file(src: GithubPackSource, commit: str, path: str, sha: str, root: Path,
                   raw_base: str, timeout: float, lfs_base: str = LFS_BASE) -> int:
    target = _safe_target(root, src.local(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    url = _raw_url(raw_base, src, commit, path)
    part = target.with_name(target.name + ".part")
    last: Optional[BaseException] = None
    for _attempt in range(3):
        try:
            _save(url, part, timeout)
            got = git_blob_sha(part)
            if sha and got != sha:
                raise PackError(f"{path} arrived damaged (its fingerprint did not match).")
            pointer = _lfs_pointer(part.read_bytes()) if part.stat().st_size <= _LFS_MAX else None
            if pointer is not None:
                # Only a Git LFS pointer: the real file is at GitHub's LFS address.
                oid, size = pointer
                _save(f"{lfs_base.rstrip('/')}/{src.repo}/{commit}/{urllib.parse.quote(path)}",
                      part, timeout)
                if part.stat().st_size != size or _sha256(part) != oid:
                    raise PackError(f"{path} arrived damaged (its fingerprint did not match).")
            os.replace(part, target)
            return target.stat().st_size
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code in (403, 404, 429):
                break
        except (OSError, PackError) as exc:
            last = exc
            if isinstance(exc, OSError) and exc.errno == 28:
                break
        finally:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
    assert last is not None
    raise last


def _size(n: int) -> str:
    if n >= 1048576:
        return f"{n / 1048576:.0f} MB"
    return f"{max(1, round(n / 1024))} KB"


def _already_here(src: GithubPackSource, commit: str, path: str, sha: str, size: int, root: Path,
                  raw_base: str, timeout: float) -> bool:
    """True if the pack's folder already has this file as it is at commit. For a
    file GitHub lists as small (maybe a Git LFS pointer), the pointer is fetched
    and the file here is checked against its SHA-256 fingerprint."""
    target = _safe_target(root, src.local(path))
    if not target.is_file():
        return False
    if target.stat().st_size == size and git_blob_sha(target) == sha:
        return True
    if size > _LFS_MAX:
        return False
    try:
        data = _get(_raw_url(raw_base, src, commit, path), timeout, accept="*/*")
    except Exception:
        return False
    if sha and blob_sha_of(data) != sha:
        return False
    pointer = _lfs_pointer(data)
    if pointer is None:
        return False
    oid, real_size = pointer
    return target.stat().st_size == real_size and _sha256(target) == oid


def _missing(src: GithubPackSource, commit: str, files: dict[str, tuple[str, int]], root: Path,
             raw_base: str, timeout: float, workers: int = 8) -> dict[str, tuple[str, int]]:
    """Those of files that the pack's folder does not have yet."""
    out: dict[str, tuple[str, int]] = {}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = {pool.submit(_already_here, src, commit, p, s, n, root, raw_base, timeout): p
                for p, (s, n) in files.items()}
        for fut in as_completed(futs):
            p = futs[fut]
            if not fut.result():
                out[p] = files[p]
    return out


def _fetch(src: GithubPackSource, commit: str, todo: dict[str, tuple[str, int]], root: Path,
           report: ProgressFn, raw_base: str, timeout: float, workers: int, verb: str,
           lfs_base: str = LFS_BASE) -> None:
    total = sum(n for _s, n in todo.values()) or 1
    done_bytes = 0
    done_files = 0
    last_pct = -1
    lock = threading.Lock()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = {pool.submit(_download_file, src, commit, p, s, root, raw_base, timeout, lfs_base): p
                for p, (s, _n) in todo.items()}
        try:
            for fut in as_completed(futs):
                n = fut.result()
                with lock:
                    done_bytes += n
                    done_files += 1
                    pct = min(99, done_bytes * 100 // total)
                    if pct // 10 != last_pct // 10:
                        last_pct = pct
                        report("download", pct,
                               f"{verb} {done_files} of {len(todo)} files, "
                               f"{_size(done_bytes)} of {_size(total)} ({pct}%).")
        except BaseException:
            for f in futs:
                f.cancel()
            raise


def install(src: GithubPackSource, root: Path, on_progress: Optional[ProgressFn] = None,
            api_base: str = API_BASE, raw_base: str = RAW_BASE, timeout: float = 60.0,
            workers: int = 8, lfs_base: str = LFS_BASE) -> str:
    """Install (or finish installing) the pack into root. Returns the commit installed."""
    def report(stage: str, pct: int, msg: str) -> None:
        if on_progress:
            try:
                on_progress(stage, pct, msg)
            except Exception:
                pass

    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    report("check", 0, f"Asking GitHub for the newest {src.repo} soundpack...")
    commit = latest_commit(src, api_base)
    files = remote_files(src, commit, api_base)
    todo = _missing(src, commit, files, root, raw_base, timeout, workers)
    have = len(files) - len(todo)
    if have:
        report("download", 0, f"{have} of {len(files)} files are already here; downloading the other {len(todo)}.")
    if todo:
        _fetch(src, commit, todo, root, report, raw_base, timeout, workers, "Downloaded", lfs_base)
    _write_manifest(root, src, commit, files)
    report("done", 100, f"Soundpack installed: {len(files)} files (version {commit[:7]}).")
    return commit


def check_for_update(src: GithubPackSource, root: Path, api_base: str = API_BASE,
                     timeout: float = 10.0, raw_base: str = RAW_BASE,
                     lfs_base: str = LFS_BASE) -> Optional[PackUpdate]:
    """None when the installed pack is the newest; otherwise what would change."""
    man = read_manifest(root)
    current = str(man.get("commit") or "")
    latest = latest_commit(src, api_base, timeout)
    if current == latest:
        return None
    files = remote_files(src, latest, api_base, max(timeout, 20.0))
    old: dict[str, str] = dict(man.get("files") or {})
    # An older Sona MUD or a manual copy may already have the file.
    unsure = {p: v for p, v in files.items() if old.get(p) != v[0]}
    missing = _missing(src, latest, unsure, Path(root), raw_base, max(timeout, 20.0))
    changed = sorted(missing)
    # Git LFS files are listed by their pointer's size; the real size is not known yet.
    size = sum(n for _s, n in missing.values())
    removed = sorted(p for p in old if p not in files)
    if not changed and not removed:
        # Newer commit, but nothing this game uses changed: just remember it.
        _write_manifest(Path(root), src, latest, files)
        return None
    return PackUpdate(current=current, latest=latest, changed=sorted(changed), removed=removed,
                      download_bytes=size, notes=change_notes(src, current, latest, api_base, timeout))


def apply_update(src: GithubPackSource, root: Path, update: PackUpdate,
                 on_progress: Optional[ProgressFn] = None, api_base: str = API_BASE,
                 raw_base: str = RAW_BASE, timeout: float = 60.0, workers: int = 8,
                 lfs_base: str = LFS_BASE) -> str:
    """Download the new and changed files, remove the ones the pack dropped."""
    def report(stage: str, pct: int, msg: str) -> None:
        if on_progress:
            try:
                on_progress(stage, pct, msg)
            except Exception:
                pass

    root = Path(root)
    files = remote_files(src, update.latest, api_base)
    todo = {p: files[p] for p in update.changed if p in files}
    if todo:
        _fetch(src, update.latest, todo, root, report, raw_base, timeout, workers, "Updated", lfs_base)
    for path in update.removed:
        # Only files the manifest says Sona MUD installed are ever removed.
        try:
            _safe_target(root, src.local(path)).unlink(missing_ok=True)
        except OSError:
            pass
    _write_manifest(root, src, update.latest, files)
    report("done", 100, f"Soundpack updated to version {update.latest[:7]}: "
                        f"{len(todo)} new or changed files, {len(update.removed)} removed.")
    return update.latest
