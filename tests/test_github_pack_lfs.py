"""GitHub soundpacks kept in a subfolder, with sounds in Git LFS (Prometheus).

A stand-in for GitHub runs on this computer; nothing goes on the internet.
Run: python3 -m unittest discover -s tests
"""

import hashlib
import http.server
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sonamud import github_pack  # noqa: E402
from sonamud.github_pack import GithubPackSource  # noqa: E402

REPO = "owner/pack"


def blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def lfs_pointer(data: bytes) -> bytes:
    oid = hashlib.sha256(data).hexdigest()
    return f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {len(data)}\n".encode()


class FakeGithub:
    """Commits: {sha: {repo path: (bytes, is_lfs)}}; 'main' is the newest."""

    def __init__(self):
        self.commits: dict[str, dict[str, tuple[bytes, bool]]] = {}
        self.main = ""
        self.media_requests = 0
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=b""):
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = self.path.split("?")[0]
                api = f"/api/repos/{REPO}/"
                if path == api + "commits/main":
                    return self._send(200, fake.main.encode())
                if path.startswith(api + "git/trees/"):
                    sha = path.rsplit("/", 1)[1]
                    tree = []
                    for p, (data, lfs) in fake.commits[sha].items():
                        stored = lfs_pointer(data) if lfs else data
                        tree.append({"path": p, "type": "blob", "sha": blob_sha(stored), "size": len(stored)})
                    return self._send(200, json.dumps({"tree": tree, "truncated": False}).encode())
                if path.startswith(api + "compare/"):
                    return self._send(200, b'{"commits": []}')
                for kind in ("raw", "media"):
                    pre = f"/{kind}/{REPO}/"
                    if path.startswith(pre):
                        sha, _, rel = path[len(pre):].partition("/")
                        files = fake.commits.get(sha, {})
                        if rel not in files:
                            return self._send(404)
                        data, lfs = files[rel]
                        if kind == "media":
                            fake.media_requests += 1
                            return self._send(200, data)
                        return self._send(200, lfs_pointer(data) if lfs else data)
                return self._send(404)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{self.server.server_port}"
        self.kw = {"api_base": base + "/api", "raw_base": base + "/raw", "lfs_base": base + "/media"}

    def push(self, name: str, files: dict[str, tuple[bytes, bool]]) -> str:
        """Add a commit; returns its (made-up) commit id."""
        sha = hashlib.sha1(name.encode()).hexdigest()
        self.commits[sha] = files
        self.main = sha
        return sha

    def close(self):
        self.server.shutdown()


SRC = GithubPackSource(
    repo=REPO,
    branch="main",
    prefix="pack/",
    marker="pack/worlds/plugins/Pack.xml",
)

SOUND_A = b"OggS real sound A" * 50
SOUND_B1 = b"OggS real sound B, first" * 40
SOUND_B2 = b"OggS real sound B, second" * 40


def commit_1():
    return {
        "README.md": (b"not part of the pack\n", False),
        "pack/worlds/plugins/Pack.xml": (b"<muclient/>\n", False),
        "pack/lua/script.lua": (b"-- version 1\n", False),
        "pack/sounds/a.ogg": (SOUND_A, True),
        "pack/sounds/b.ogg": (SOUND_B1, True),
    }


class GithubPackLfsTest(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGithub()
        self.addCleanup(self.gh.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def zip_style_copy(self, files) -> Path:
        """A pack an older Sona MUD unpacked from GitHub's zip: no manifest."""
        root = self.tmp / "pack-main" / "pack"
        for p, (data, _lfs) in files.items():
            if p.startswith("pack/"):
                t = root / p[len("pack/"):]
                t.parent.mkdir(parents=True, exist_ok=True)
                t.write_bytes(data)
        (root / "Config.txt").write_text("the player's own settings\n")
        return root

    def test_fresh_install_gets_real_sounds_without_the_subfolder(self):
        self.gh.push("c1", commit_1())
        root = self.tmp / "fresh"
        github_pack.install(SRC, root, **self.gh.kw)
        self.assertEqual((root / "sounds" / "a.ogg").read_bytes(), SOUND_A)
        self.assertEqual((root / "lua" / "script.lua").read_bytes(), b"-- version 1\n")
        self.assertFalse((root / "pack").exists())
        self.assertFalse((root / "README.md").exists())
        self.assertTrue(github_pack.is_github_pack(root, SRC))

    def test_zip_copy_is_taken_on_and_updated_without_harm(self):
        files = commit_1()
        root = self.zip_style_copy(files)
        c1 = self.gh.push("c1", files)
        self.assertTrue(github_pack.is_github_pack(root, SRC))
        # Same files as on GitHub: nothing to download, the manifest is written.
        self.assertIsNone(github_pack.check_for_update(SRC, root, **self.gh.kw))
        self.assertEqual(self.gh.media_requests, 0)
        self.assertEqual(github_pack.read_manifest(root).get("commit"), c1)

        new = dict(files)
        new["pack/lua/script.lua"] = (b"-- version 2\n", False)
        new["pack/sounds/b.ogg"] = (SOUND_B2, True)
        self.gh.push("c2", new)
        upd = github_pack.check_for_update(SRC, root, **self.gh.kw)
        self.assertIsNotNone(upd)
        self.assertEqual(sorted(upd.changed), ["pack/lua/script.lua", "pack/sounds/b.ogg"])
        self.assertEqual(upd.removed, [])
        github_pack.apply_update(SRC, root, upd, **self.gh.kw)
        self.assertEqual((root / "lua" / "script.lua").read_bytes(), b"-- version 2\n")
        self.assertEqual((root / "sounds" / "b.ogg").read_bytes(), SOUND_B2)
        self.assertEqual((root / "sounds" / "a.ogg").read_bytes(), SOUND_A)
        self.assertEqual((root / "Config.txt").read_text(), "the player's own settings\n")
        self.assertFalse((root / "pack").exists())
        self.assertIsNone(github_pack.check_for_update(SRC, root, **self.gh.kw))

    def test_taken_on_copy_never_loses_files_github_lacks(self):
        files = commit_1()
        root = self.zip_style_copy(files)
        (root / "logs").mkdir()
        (root / "logs" / "my log.txt").write_text("a log\n")
        smaller = dict(files)
        del smaller["pack/sounds/b.ogg"]
        self.gh.push("c1", smaller)
        upd = github_pack.check_for_update(SRC, root, **self.gh.kw)
        self.assertIsNone(upd)
        self.assertTrue((root / "sounds" / "b.ogg").is_file())
        self.assertTrue((root / "logs" / "my log.txt").is_file())

    def test_a_folder_without_the_marker_is_not_taken_on(self):
        root = self.tmp / "other"
        root.mkdir()
        (root / "something.xml").write_text("<muclient/>")
        self.assertFalse(github_pack.is_github_pack(root, SRC))


if __name__ == "__main__":
    unittest.main()
