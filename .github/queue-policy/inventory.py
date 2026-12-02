"""Fingerprint every product-tree entry, with one narrow exception for canary prose.

Only this protected policy supplies the exception. Unknown files, production code,
tests, workflow pins, helpers, build scripts, configuration and file modes retain
their Git identities. Changed producers require independent exact-generation review.
"""
import base64
import hashlib
import re
from typing import NamedTuple

PREFIX = "/repos/EffortlessMetrics/perl-lsp-swarm"
GENERATION = b"perl-lsp-producer-inventory.v1\0"
DOC_DIR = ("docs", "writeups")
DOC_FILE = "2026-06-slow-stochastic-compiler-field-notes.md"
DOC_BYTES = 15569
DOC_BLOB = "cd29e1af71fc1c3e34e5dc02750ccbb0165a361e"
# This policy permits appending just one plain-text sentence, with no Markdown
# directives, links, code fences, indentation, paths or multiline program text.
NOTE = re.compile(rb"\n[A-Z][A-Za-z0-9 ,'-]{0,398}[.?!]\n")
MAX_NOTE_BYTES = 402
MAX_ENTRIES = 1024
KINDS = {"040000": "tree", "100644": "blob", "100755": "blob", "120000": "blob", "160000": "commit"}


def require(condition, reason):
    if not condition:
        raise ValueError("unproven producer inventory: " + reason)


def oid(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value)
            and value != "0" * 40, "immutable Git SHA required")
    return value


def git_oid(kind, data):
    return hashlib.sha1(kind + b" " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()


def tree_oid(rows):
    # Git sorts a directory as if its name ended with '/', not NUL.
    ordered = sorted(rows, key=lambda row: row[0] + (b"/" if row[1] == "040000" else b"\0"))
    raw = b"".join(mode.lstrip("0").encode("ascii") + b" " + name + b"\0" + bytes.fromhex(sha)
                   for name, mode, sha in ordered)
    return git_oid(b"tree", raw)


def read_tree(api, sha):
    response = api.get(f"{PREFIX}/git/trees/{sha}")
    require(isinstance(response, dict) and response.get("sha") == sha and response.get("truncated") is False,
            "wrong or incomplete tree")
    entries = response.get("tree")
    require(isinstance(entries, list) and len(entries) <= MAX_ENTRIES, "tree listing unavailable or oversized")
    rows = []
    names = set()
    for entry in entries:
        require(isinstance(entry, dict), "invalid tree entry")
        name, mode = entry.get("path"), entry.get("mode")
        require(isinstance(name, str) and name not in ("", ".", "..") and "/" not in name and "\0" not in name,
                "invalid nonrecursive tree entry name")
        encoded = name.encode("utf-8", errors="strict")
        require(len(encoded) <= 255 and encoded not in names, "oversized or duplicate name")
        require(isinstance(mode, str) and mode in KINDS and KINDS[mode] == entry.get("type"), "invalid Git mode/type")
        rows.append((encoded, mode, oid(entry.get("sha"))))
        names.add(encoded)
    require(tree_oid(rows) == sha, "tree entries do not reproduce the requested Git identity")
    return entries, rows


def prose_blob(api, entry):
    sha = entry["sha"]
    if sha == DOC_BLOB:
        return sha
    size = entry.get("size")
    require(type(size) is int and size >= 0, "unknown canary blob size")
    if not DOC_BYTES < size <= DOC_BYTES + MAX_NOTE_BYTES:
        return sha
    blob = api.get(f"{PREFIX}/git/blobs/{sha}")
    require(isinstance(blob, dict) and blob.get("sha") == sha and blob.get("encoding") == "base64"
            and type(blob.get("size")) is int and blob["size"] == size and isinstance(blob.get("content"), str)
            and len(blob["content"]) <= 2 * size, "incomplete canary blob")
    value = base64.b64decode(blob["content"].replace("\n", ""), validate=True)
    require(len(value) == size and git_oid(b"blob", value) == sha, "canary bytes do not match Git identity")
    if git_oid(b"blob", value[:DOC_BYTES]) == DOC_BLOB and NOTE.fullmatch(value[DOC_BYTES:]):
        return DOC_BLOB
    return sha


class Snapshot(NamedTuple):
    generation: str
    note_blob: str | None


def projected_tree(api, tree, depth):
    entries, rows = read_tree(api, tree)
    note_blob = None
    for index, entry in enumerate(entries):
        name, mode, sha = rows[index]
        if depth < len(DOC_DIR) and entry["path"] == DOC_DIR[depth] and mode == "040000":
            sha, note_blob = projected_tree(api, sha, depth + 1)
        elif depth == len(DOC_DIR) and entry["path"] == DOC_FILE and mode == "100644":
            note_blob = sha
            sha = prose_blob(api, entry)
        rows[index] = name, mode, sha
    return tree_oid(rows), note_blob


def snapshot(api, commit):
    """Read the normalized generation and actual field-note blob in one traversal.

    Reads at most one commit, three nonrecursive trees and one bounded blob.
    """
    oid(commit)
    data = api.get(f"{PREFIX}/git/commits/{commit}")
    require(isinstance(data, dict) and data.get("sha") == commit and isinstance(data.get("tree"), dict),
            "commit/tree identity unavailable")
    tree, note_blob = projected_tree(api, oid(data["tree"].get("sha")), 0)
    return Snapshot(hashlib.sha256(GENERATION + bytes.fromhex(tree)).hexdigest(), note_blob)


def fingerprint(api, commit):
    """The protected manifest's versioned inventory digest for one exact commit."""
    return snapshot(api, commit).generation
