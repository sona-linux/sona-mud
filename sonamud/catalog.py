"""Official soundpack catalog, auto-detection, online search, and on-demand cache."""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from . import github_pack
from .github_pack import GithubPackSource, PackUpdate
from .soundpack import SoundpackInfo, discover_soundpack, import_soundpack, soundpacks_dir

USER_AGENT = "Sona-MUD/1.0 (+https://github.com/chasecichorz/Sona)"


@dataclass(frozen=True)
class OfficialSoundpack:
    world_id: str
    title: str
    url: str
    archive_name: str
    size_hint: str
    description: str
    hosts: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    manifest_url: str = ""
    manifest_package: str = ""
    on_demand_base: str = ""
    client_hint: str = "MUSHclient"
    # Kept in a GitHub repository: installed file by file, and checked for
    # updates each time the game is connected (github_pack.py).
    github: Optional[GithubPackSource] = None


@dataclass
class SoundpackCandidate:
    title: str
    author: str
    description: str
    client_hint: str
    url: str
    archive_name: str
    size_hint: str = ""
    homepage: str = ""
    source: str = "github"
    score: int = 0
    world_id: str = ""
    subdirectory: str = ""


OFFICIAL_SOUNDPACKS: dict[str, OfficialSoundpack] = {
    "prometheus": OfficialSoundpack(
        world_id="prometheus",
        title="Prometheus: The Eternal Wars (Official MUSHclient Soundpack)",
        url="https://github.com/stickbear2015/prometheus/archive/refs/heads/main.zip",
        archive_name="prometheus-soundpack.zip",
        size_hint="about 150 MB",
        description=(
            "Official Prometheus MUSHclient soundpack with all triggers, aliases, Lua scripts, "
            "and OGG/WAV audio, from stickbear2015/prometheus on GitHub. Sona MUD checks for "
            "a newer build each time you connect, and spupdate updates it."
        ),
        hosts=("prometheus-enterprises.com",),
        keywords=("prometheus", "eternal wars"),
        client_hint="MUSHclient",
        # The MUSHclient folder is prometheus/ in the repository, and its sounds are
        # kept with Git LFS (github_pack.py handles both). A copy an older Sona MUD
        # unpacked from the zip above is taken on by its Prometheus.xml.
        github=GithubPackSource(
            repo="stickbear2015/prometheus",
            branch="main",
            prefix="prometheus/",
            marker="prometheus/worlds/plugins/Prometheus.xml",
        ),
    ),
    "cosmic-rage": OfficialSoundpack(
        world_id="cosmic-rage",
        title="Cosmic Rage (Official Nathan Tech OGG Soundpack)",
        url="https://nathantech.net/files/sounds-ogg.zip",
        archive_name="cosmic-rage-sounds-ogg.zip",
        size_hint="about 310 MB",
        description="Official Cosmic Rage OGG soundpack from Nathan Tech. Sona MUD also handles Cosmic Rage's $sphook protocol and can fetch missing sounds on demand.",
        hosts=("cosmicrage.nathantech.net", "cosmicrage.earth"),
        keywords=("cosmic rage", "cosmicrage"),
        manifest_url="https://nathantech.net/moo/sp_backend.php",
        manifest_package="sounds-ogg",
        on_demand_base="https://nathantech.net/moo/sp_backend.php?format=ogg&file=",
        client_hint="Cosmic Rage $sphook",
    ),
    "alter-aeon": OfficialSoundpack(
        world_id="alter-aeon",
        title="Alter Aeon (Official MUSH-Z Lite Soundpack)",
        url="https://www.alteraeon.com/downloads/mushclient/mush-z-lite.exe",
        archive_name="mush-z-lite.exe",
        size_hint="about 160 MB",
        description="Official Alter Aeon MUSH-Z Lite installer with triggers, Lua scripts, and sound effects, unpacked natively on Linux.",
        hosts=("alteraeon.com",),
        keywords=("alter aeon", "alteraeon", "mush-z"),
        client_hint="MUSH-Z / MUSHclient",
    ),
    "miriani": OfficialSoundpack(
        world_id="miriani",
        title="Miriani (miriani-next MUSHclient Soundpack)",
        url="https://github.com/distantorigin/miriani-next/archive/refs/heads/main.zip",
        archive_name="miriani-next.zip",
        size_hint="GitHub archive",
        description="Community MUSHclient soundpack for Miriani (toastsoft.net).",
        hosts=("toastsoft.net", "miriani.org"),
        keywords=("miriani",),
        client_hint="MUSHclient",
    ),
    "star-conquest": OfficialSoundpack(
        world_id="star-conquest",
        title="Star Conquest (MUSHclient Soundpack)",
        url="https://github.com/AreiaAard/StarCon_Soundpack/archive/refs/heads/main.zip",
        archive_name="star-conquest-soundpack.zip",
        size_hint="GitHub archive",
        description="Community MUSHclient soundpack for Star Conquest (squidsoft.net).",
        hosts=("squidsoft.net",),
        keywords=("star conquest", "starcon"),
        client_hint="MUSHclient",
    ),
    "starfall-frontier": OfficialSoundpack(
        world_id="starfall-frontier",
        title="Starfall Frontier (Official Frontier MOO Soundpack)",
        url="https://github.com/jlvp1998/frontier-soundpack",
        archive_name="",
        size_hint="about 330 MB",
        description=(
            "Official Starfall Frontier sounds, music and soundpack scripts from "
            "jlvp1998/frontier-soundpack on GitHub. Sona MUD downloads just the game's "
            "files, and checks for new sounds each time you connect."
        ),
        hosts=("adultlife.chrisduffley.com",),
        keywords=("starfall", "frontier moo"),
        client_hint="MUSHclient",
        github=GithubPackSource(
            repo="jlvp1998/frontier-soundpack",
            branch="main",
            paths=("worlds/frontier/", "worlds/plugins/frontier_soundpack.xml"),
            version_file="updater/installed.txt",
        ),
    ),
    "aardwolf": OfficialSoundpack(
        world_id="aardwolf",
        title="Aardwolf (Community MUSHclient Soundpack)",
        url="https://github.com/hudmond/aard_soundpack/archive/refs/heads/master.zip",
        archive_name="aardwolf-soundpack.zip",
        size_hint="GitHub archive",
        description="Community soundpack for Aardwolf MUD (aardmud.org).",
        hosts=("aardmud.org",),
        keywords=("aardwolf",),
        client_hint="MUSHclient",
    ),
}


def get_official_soundpack(world_id: str) -> Optional[OfficialSoundpack]:
    return OFFICIAL_SOUNDPACKS.get((world_id or "").strip().lower())


def match_official_soundpack(
    world_id: str = "",
    name: str = "",
    host: str = "",
) -> Optional[OfficialSoundpack]:
    """Auto-detect an official/known soundpack by world ID, hostname, or game name."""
    wid = (world_id or "").strip().lower()
    if wid in OFFICIAL_SOUNDPACKS:
        return OFFICIAL_SOUNDPACKS[wid]

    clean_host = (host or "").strip().lower()
    clean_name = (name or "").strip().lower()

    if clean_host:
        for spec in OFFICIAL_SOUNDPACKS.values():
            for h in spec.hosts:
                if clean_host == h or clean_host.endswith("." + h):
                    return spec

    if clean_name:
        for spec in OFFICIAL_SOUNDPACKS.values():
            for kw in spec.keywords:
                if kw in clean_name:
                    return spec

    return None


def _candidate_from_official(spec: OfficialSoundpack) -> SoundpackCandidate:
    return SoundpackCandidate(
        title=spec.title,
        author="Official / Curated",
        description=spec.description,
        client_hint=spec.client_hint,
        url=spec.url,
        archive_name=spec.archive_name,
        size_hint=spec.size_hint,
        homepage=spec.url,
        source="official",
        score=200,
        world_id=spec.world_id,
        subdirectory="sounds" if spec.world_id == "cosmic-rage" else "",
    )


def _classify_and_score_repo(
    item: dict,
    query_tokens: list[str],
    host_stem: str = "",
) -> tuple[str, int]:
    full_name = str(item.get("full_name") or "")
    name = str(item.get("name") or "")
    desc = str(item.get("description") or "")
    topics = " ".join(str(t) for t in (item.get("topics") or []))
    blob = f"{full_name} {name} {desc} {topics}".lower()

    score = 0
    if "soundpack" in blob or "sound pack" in blob or "sounds" in blob:
        score += 20

    client_hint = "Soundpack"
    if any(k in blob for k in ("mushclient", "mush-z", "mushz", "mush client")):
        client_hint = "MUSHclient / MUSH-Z"
        score += 35
    elif "vipmud" in blob or "vip mud" in blob or "vip-mud" in blob:
        client_hint = "VIPMud (sounds usable)"
        score += 5
    elif "mudlet" in blob:
        client_hint = "Mudlet (sounds usable)"
        score += 8
    elif any(k in blob for k in ("tintin", "tt++")):
        client_hint = "TinTin++ (sounds usable)"
        score += 2

    # Reward matching the requested game name tokens
    for tok in query_tokens:
        if len(tok) >= 3 and tok in blob:
            score += 12
    if host_stem and len(host_stem) >= 3 and host_stem in blob:
        score += 15

    # Small boost for active/starred repos
    stars = int(item.get("stargazers_count") or 0)
    score += min(15, stars * 2)

    return client_hint, score


def _extract_host_stem(host: str) -> str:
    h = (host or "").strip().lower()
    if not h:
        return ""
    parts = [p for p in h.split(".") if p and p not in ("www", "mud", "moo", "play", "com", "net", "org", "earth", "io")]
    return parts[0] if parts else ""


def search_soundpacks_online(
    query: str,
    host: str = "",
    api_base: str = "https://api.github.com",
    timeout: float = 12.0,
) -> tuple[list[SoundpackCandidate], Optional[str]]:
    """Auto-detect curated soundpacks and search GitHub for soundpacks for any MUD."""
    clean_q = re.sub(r"[^a-zA-Z0-9\s._-]+", " ", (query or "")).strip()
    host_stem = _extract_host_stem(host)
    if not clean_q and host_stem:
        clean_q = host_stem

    results: list[SoundpackCandidate] = []
    seen_urls: set[str] = set()

    # 1. Check built-in curated catalog first
    matched = match_official_soundpack(name=clean_q, host=host)
    if matched is not None:
        cand = _candidate_from_official(matched)
        results.append(cand)
        seen_urls.add(cand.url.lower())

    if not clean_q:
        return results, None

    # 2. Search GitHub public repositories
    queries = [f"{clean_q} soundpack"]
    if len(clean_q.split()) <= 3:
        queries.append(f"{clean_q} mushclient")
    if host_stem and host_stem not in clean_q.lower():
        queries.append(f"{host_stem} soundpack")

    query_tokens = [t.lower() for t in re.split(r"[\s_-]+", clean_q) if t]
    seen_repos: set[str] = set()
    warning: Optional[str] = None
    base = api_base.rstrip("/")

    for q in queries:
        url = f"{base}/search/repositories?per_page=8&sort=updated&q={urllib.parse.quote(q)}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/vnd.github+json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 429):
                warning = (
                    "GitHub's hourly search limit was reached for this internet address. "
                    "Curated matches are still shown; try searching again in a few minutes."
                )
                break
            warning = f"Online search returned HTTP {exc.code}."
            continue
        except Exception as exc:
            warning = f"Could not reach GitHub search: {exc}"
            break

        for item in data.get("items", []):
            if not isinstance(item, dict):
                continue
            full_name = str(item.get("full_name") or "").strip()
            if not full_name or full_name.lower() in seen_repos:
                continue
            seen_repos.add(full_name.lower())

            branch = str(item.get("default_branch") or "main").strip() or "main"
            dl_url = f"https://github.com/{full_name}/archive/refs/heads/{branch}.zip"
            if dl_url.lower() in seen_urls:
                continue

            client_hint, score = _classify_and_score_repo(item, query_tokens, host_stem)
            # Require at least one relevance signal (game name or soundpack/mushclient match)
            if score < 20:
                continue

            owner = ""
            if isinstance(item.get("owner"), dict):
                owner = str(item["owner"].get("login") or "")
            if not owner and "/" in full_name:
                owner = full_name.split("/", 1)[0]

            repo_name = str(item.get("name") or full_name)
            desc = str(item.get("description") or "").strip() or "No description provided."
            size_kb = int(item.get("size") or 0)
            size_hint = f"about {size_kb / 1024:.1f} MB" if size_kb >= 1024 else (f"{size_kb} KB" if size_kb > 0 else "GitHub zip")
            slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", repo_name).strip("-") or "soundpack"

            seen_urls.add(dl_url.lower())
            results.append(
                SoundpackCandidate(
                    title=full_name,
                    author=owner,
                    description=desc,
                    client_hint=client_hint,
                    url=dl_url,
                    archive_name=f"{slug}.zip",
                    size_hint=size_hint,
                    homepage=str(item.get("html_url") or f"https://github.com/{full_name}"),
                    source="github",
                    score=score,
                )
            )

    results.sort(key=lambda c: (-c.score, c.title.lower()))
    return results[:15], warning


def _resolve_download_url(spec: OfficialSoundpack, timeout: float = 15.0) -> str:
    """If the spec uses a JSON manifest (like Cosmic Rage), resolve the latest URL."""
    if not spec.manifest_url or not spec.manifest_package:
        return spec.url
    try:
        req = urllib.request.Request(spec.manifest_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        pkg = data.get("packages", {}).get(spec.manifest_package, {})
        rel_url = pkg.get("url", "")
        if rel_url:
            return urllib.parse.urljoin(spec.manifest_url, rel_url)
    except Exception:
        pass
    return spec.url


def download_soundpack_candidate(
    candidate: SoundpackCandidate,
    world_slug: str,
    dest_base: Optional[Path] = None,
    on_progress: Optional[Callable[[str, int, str], None]] = None,
    url_override: Optional[str] = None,
    timeout: float = 60.0,
) -> SoundpackInfo:
    """Download and extract any official or discovered soundpack candidate."""
    def report(stage: str, pct: int, msg: str) -> None:
        if on_progress is not None:
            try:
                on_progress(stage, pct, msg)
            except Exception:
                pass

    url = url_override or candidate.url
    if not url_override and candidate.world_id:
        spec = get_official_soundpack(candidate.world_id)
        if spec is not None and spec.github is not None:
            return install_github_soundpack(spec, world_slug=world_slug, dest_base=dest_base,
                                            on_progress=on_progress)
        if spec is not None:
            url = _resolve_download_url(spec, timeout=min(timeout, 20.0))

    report("download", 0, f"Downloading {candidate.title}...")

    with tempfile.TemporaryDirectory(prefix="sona-mud-dl-") as td:
        archive_path = Path(td) / (candidate.archive_name or "soundpack.zip")
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            total_hdr = resp.headers.get("Content-Length")
            total = int(total_hdr) if (total_hdr and total_hdr.isdigit()) else 0
            got = 0
            last_pct = -1
            with open(archive_path, "wb") as out:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
                    got += len(chunk)
                    if total > 0:
                        pct = min(99, int(got * 100 / total))
                        if pct != last_pct and (pct % 10 == 0 or pct == 99):
                            last_pct = pct
                            mb_got = got / (1024 * 1024)
                            mb_tot = total / (1024 * 1024)
                            report("download", pct, f"Downloaded {mb_got:.1f} of {mb_tot:.1f} MB ({pct}%).")

        if not archive_path.is_file() or archive_path.stat().st_size == 0:
            raise RuntimeError("Downloaded archive was empty.")

        report("extract", 100, f"Unpacking {candidate.title}...")
        info = import_soundpack(
            archive_path,
            name=world_slug or candidate.world_id or candidate.title,
            dest_base=dest_base or soundpacks_dir(),
            subdirectory=candidate.subdirectory,
        )
        report(
            "done",
            100,
            f"Installed {candidate.title}: {info.sound_count} sounds ready.",
        )
        return info


def _github_pack_root(spec: OfficialSoundpack, world_slug: str = "",
                      dest_base: Optional[Path] = None) -> Path:
    base = dest_base or soundpacks_dir()
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", (world_slug or spec.world_id).strip()).strip("-._").lower()
    return Path(base) / (slug or spec.world_id)


def install_github_soundpack(
    spec: OfficialSoundpack,
    world_slug: str = "",
    dest_base: Optional[Path] = None,
    on_progress: Optional[Callable[[str, int, str], None]] = None,
    api_base: str = github_pack.API_BASE,
    raw_base: str = github_pack.RAW_BASE,
) -> SoundpackInfo:
    """Install a GitHub-kept soundpack (only the files its game needs)."""
    if spec.github is None:
        raise ValueError(f"{spec.title} is not kept on GitHub.")
    root = _github_pack_root(spec, world_slug, dest_base)
    github_pack.install(spec.github, root, on_progress=on_progress, api_base=api_base, raw_base=raw_base)
    info = discover_soundpack(root, name=spec.title)
    if on_progress is not None:
        try:
            on_progress("done", 100, f"Installed {spec.title}: {info.sound_count} sounds ready.")
        except Exception:
            pass
    return info


def github_source_for(world_id: str = "", name: str = "", host: str = "",
                      pack_root: str | Path = "") -> Optional[GithubPackSource]:
    """The GitHub source of the soundpack attached to a world, if it is kept on GitHub
    and was installed by Sona MUD from there (so its updates can be checked)."""
    spec = match_official_soundpack(world_id, name, host)
    if spec is None or spec.github is None or not pack_root:
        return None
    root = Path(pack_root)
    if not root.is_dir() or not github_pack.is_github_pack(root, spec.github):
        return None
    return spec.github


def check_soundpack_update(src: GithubPackSource, pack_root: str | Path,
                           api_base: str = github_pack.API_BASE,
                           timeout: float = 10.0) -> Optional[PackUpdate]:
    """None if the installed pack is the newest; else what an update would change."""
    return github_pack.check_for_update(src, Path(pack_root), api_base=api_base, timeout=timeout)


def apply_soundpack_update(
    src: GithubPackSource,
    pack_root: str | Path,
    update: PackUpdate,
    on_progress: Optional[Callable[[str, int, str], None]] = None,
    api_base: str = github_pack.API_BASE,
    raw_base: str = github_pack.RAW_BASE,
) -> SoundpackInfo:
    github_pack.apply_update(src, Path(pack_root), update, on_progress=on_progress,
                             api_base=api_base, raw_base=raw_base)
    return discover_soundpack(Path(pack_root))


def describe_update(update: PackUpdate) -> str:
    """One plain paragraph saying what a soundpack update brings."""
    parts = []
    if update.changed:
        mb = update.download_bytes / 1048576
        size = f"{mb:.1f} MB" if mb >= 0.1 else "less than 0.1 MB"
        parts.append(f"{len(update.changed)} new or changed files ({size} to download)")
    if update.removed:
        parts.append(f"{len(update.removed)} files removed")
    text = "This update has " + " and ".join(parts) + "."
    if update.notes:
        text += " What changed: " + "; ".join(update.notes) + "."
    return text


def download_official_soundpack(
    world_id: str,
    dest_base: Optional[Path] = None,
    on_progress: Optional[Callable[[str, int, str], None]] = None,
    url_override: Optional[str] = None,
    timeout: float = 60.0,
) -> SoundpackInfo:
    """Download and extract an official soundpack for one of the known worlds."""
    spec = get_official_soundpack(world_id)
    if spec is None:
        raise ValueError(f"No official soundpack catalog entry for world {world_id!r}.")
    cand = _candidate_from_official(spec)
    return download_soundpack_candidate(
        cand,
        world_slug=spec.world_id,
        dest_base=dest_base,
        on_progress=on_progress,
        url_override=url_override,
        timeout=timeout,
    )


class OnDemandSoundFetcher:
    """Fetches and caches individual Cosmic Rage OGG sounds on demand."""

    def __init__(
        self,
        cache_root: Path,
        base_url: str = "https://nathantech.net/moo/sp_backend.php?format=ogg&file=",
        extension: str = ".ogg",
    ):
        self.cache_root = Path(cache_root).expanduser().resolve()
        self.cache_root.mkdir(parents=True, exist_ok=True)
        self.base_url = base_url
        self.extension = extension if extension.startswith(".") else f".{extension}"
        self._in_flight: set[str] = set()
        self._lock = threading.Lock()

    def _safe_rel(self, raw_path: str) -> Optional[str]:
        cleaned = raw_path.strip().replace("\\", "/").lstrip("/")
        if not cleaned or ".." in cleaned.split("/"):
            return None
        if not os.path.splitext(cleaned)[1]:
            cleaned += self.extension
        return cleaned

    def fetch_sync(self, raw_path: str, timeout: float = 15.0) -> Optional[Path]:
        rel = self._safe_rel(raw_path)
        if not rel:
            return None
        dest = (self.cache_root / rel).resolve()
        if not str(dest).startswith(str(self.cache_root) + os.sep):
            return None
        if dest.is_file() and dest.stat().st_size > 0:
            return dest

        url = self.base_url + urllib.parse.quote(rel, safe="/")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
            if not data:
                return None
            tmp.write_bytes(data)
            os.replace(tmp, dest)
            return dest
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return None

    def fetch_async(self, raw_path: str, on_ready: Callable[[Path], None]) -> None:
        rel = self._safe_rel(raw_path)
        if not rel:
            return
        with self._lock:
            if rel in self._in_flight:
                return
            self._in_flight.add(rel)

        def _worker() -> None:
            try:
                path = self.fetch_sync(rel)
                if path is not None:
                    on_ready(path)
            finally:
                with self._lock:
                    self._in_flight.discard(rel)

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
