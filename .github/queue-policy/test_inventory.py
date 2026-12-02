"""Exercise the exact policy through immutable Git-object reads."""
import base64
import copy
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import inventory


class GitObjects:
    """Local read-only stand-in for the product Git Data REST API."""
    def __init__(self, repo):
        self.repo = repo
        self.reads = []

    def git(self, *args):
        return subprocess.check_output(["git", "--git-dir=" + str(self.repo), *args])

    def get(self, path):
        prefix = inventory.PREFIX + "/git/"
        assert path.startswith(prefix)
        kind, sha = path[len(prefix):].split("/")
        inventory.oid(sha)
        self.reads.append((kind, sha))
        if kind == "commits":
            assert self.git("cat-file", "-t", sha) == b"commit\n"
            return {"sha": sha, "tree": {"sha": self.git("rev-parse", sha + "^{tree}").decode().strip()}}
        if kind == "trees":
            assert self.git("cat-file", "-t", sha) == b"tree\n"
            rows = []
            for line in self.git("ls-tree", "-z", "-l", sha).split(b"\0"):
                if not line:
                    continue
                meta, path = line.split(b"\t", 1)
                mode, typ, obj, size = meta.decode().split()
                row = dict(path=path.decode(), mode=mode, type=typ, sha=obj)
                if typ == "blob":
                    row["size"] = int(size)
                rows.append(row)
            return {"sha": sha, "truncated": False, "tree": rows}
        if kind == "blobs":
            blob = self.git("cat-file", "blob", sha)
            return {"sha": sha, "size": len(blob), "encoding": "base64",
                    "content": base64.b64encode(blob).decode()}
        raise AssertionError(path)


class Inventory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q")
        self.d = self.root.joinpath(*inventory.DOC_DIR, inventory.DOC_FILE)
        self.original = b"An historical field note.\n"
        self.d.parent.mkdir(parents=True)
        self.d.write_bytes(self.original)
        self.files = [".github/workflows/ci.yml", ".github/actions/check/action.yml",
                      ".cargo/config.toml", ".ci/gate.yaml", "Cargo.lock", "Cargo.toml",
                      "crates/parser/build.rs", "crates/parser/src/lib.rs",
                      "crates/parser/tests/grammar.rs", "xtask/src/main.rs",
                      "scripts/ci/check.py", "docs/policy/gates.md"]
        for f in self.files:
            p = self.root / f
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("initial\n")
        self.enterContext(mock.patch.object(inventory, "DOC_BYTES", len(self.original)))
        self.enterContext(mock.patch.object(inventory, "DOC_BLOB", inventory.git_oid(b"blob", self.original)))
        self.api = GitObjects(self.root / ".git")
        self.base = self.commit()
        self.fingerprint = inventory.fingerprint(self.api, self.base)
        self.assertEqual(4, len(self.api.reads))
        self.assertEqual(64, len(self.fingerprint))

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args])

    def commit(self):
        self.git("add", "-A")
        self.git("-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD").decode().strip()

    def reset(self):
        self.git("reset", "-q", "--hard", self.base)
        self.git("clean", "-qfd")

    def test_only_approved_prose_format_is_ignored(self):
        self.d.write_bytes(self.original + b"\nThe queue canary records a second observation.\n")
        self.api.reads.clear()
        self.assertEqual(self.fingerprint, inventory.fingerprint(self.api, self.commit()))
        self.assertEqual(5, len(self.api.reads))
        for value in (self.original + b"\n~~~\nexample\n~~~\n", self.original + b"\n# Policy\n",
                      self.original + b"\nA line with a [link](README.md).\n",
                      self.original + b"\n" + b"A" * 500 + b".\n",
                      self.original.replace(b"historical", b"different") + b"\nThe queue canary ran.\n"):
            with self.subTest(value=value[:60]):
                self.d.write_bytes(value)
                self.assertNotEqual(self.fingerprint, inventory.fingerprint(self.api, self.commit()))

    def test_unknown_nested_and_existing_producer_changes_are_bound(self):
        for path in self.files + ["README.md", ".github/workflows/previously-unknown.yml",
                                  "new-runner-policy.toml", "docs/writeups/unreviewed.md",
                                  "crates/parser/tests/new_target.rs", ".github/queue-policy/inventory.py"]:
            with self.subTest(path=path):
                self.reset()
                p = self.root / path
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("different\n")
                self.assertNotEqual(self.fingerprint, inventory.fingerprint(self.api, self.commit()))

    def test_add_remove_rename_and_file_modes(self):
        for kind in ("remove", "rename", "executable", "symlink", "replaced-directory"):
            with self.subTest(kind=kind):
                self.reset()
                if kind == "rename":
                    self.d.rename(self.d.with_suffix(".txt"))
                elif kind == "executable":
                    self.d.chmod(0o755)
                elif kind == "replaced-directory":
                    self.d.unlink()
                    self.d.parent.rmdir()
                    self.d.parent.symlink_to("../../foo")
                else:
                    self.d.unlink()
                    if kind == "symlink":
                        self.d.symlink_to("other")
                self.assertNotEqual(self.fingerprint, inventory.fingerprint(self.api, self.commit()))
        self.reset()
        (self.root / self.files[0]).chmod(0o755)
        self.assertNotEqual(self.fingerprint, inventory.fingerprint(self.api, self.commit()))

    def test_untrusted_or_incomplete_object_response_refuses(self):
        self.d.write_bytes(self.original + b"\nValid canary prose.\n")
        head = self.commit()
        for fault in ("commit-sha", "tree-sha", "truncated", "missing-row", "duplicate", "type", "name", "bad-size",
                      "blob-sha", "corrupt-blob", "missing-truncation-flag", "huge-list", "bad-encoding"):
            with self.subTest(fault=fault):
                api = mock.Mock()
                def get(path):
                    r = copy.deepcopy(self.api.get(path))
                    if "/commits/" in path and fault == "commit-sha":
                        r["sha"] = self.base
                    if "/trees/" in path:
                        if fault == "tree-sha":
                            r["sha"] = "e" * 40
                        if fault == "truncated":
                            r["truncated"] = True
                        if fault == "missing-truncation-flag":
                            del r["truncated"]
                        if fault == "missing-row":
                            r["tree"].pop()
                        if fault == "duplicate":
                            r["tree"].append(r["tree"][0])
                        if fault == "type":
                            r["tree"][0]["type"] = "unexpected"
                        if fault == "name":
                            r["tree"][0]["path"] = "../foreign"
                        if fault == "huge-list":
                            r["tree"] *= inventory.MAX_ENTRIES + 1
                        if fault == "bad-size":
                            for entry in r["tree"]:
                                if entry["path"] == inventory.DOC_FILE:
                                    entry.pop("size")
                    if "/blobs/" in path:
                        if fault == "blob-sha":
                            r["sha"] = "a" * 40
                        if fault == "corrupt-blob":
                            r["content"] = base64.b64encode(b"x"*r["size"]).decode()
                        if fault == "bad-encoding":
                            r["content"] = "!!!"
                    return r
                api.get.side_effect = get
                with self.assertRaises(ValueError):
                    inventory.fingerprint(api, head)

    def test_only_full_nonzero_sha_is_read(self):
        for subject in ("main", "HEAD~", "0"*40, "a"*39, "a"*40+"/trees", None):
            api = mock.Mock()
            with self.assertRaises(ValueError):
                inventory.fingerprint(api, subject)
            api.get.assert_not_called()

    def test_no_cross_verifier_cache(self):
        api = mock.Mock()
        api.get.side_effect = RuntimeError("object unreadable")
        with self.assertRaisesRegex(RuntimeError, "unreadable"):
            inventory.fingerprint(api, self.base)


if __name__ == "__main__":
    unittest.main()
