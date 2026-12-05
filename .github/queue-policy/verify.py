"""Verify source integrity from an organization-selected policy checkout."""
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import inventory
import transition
import subject


class Reads(subject.API):
    def get(self, path):
        if re.fullmatch(re.escape(subject.TARGET) + r"/git/(?:trees|blobs|commits)/[0-9a-f]{40}", path):
            return self.immutable(path)
        return super().get(path)

    @lru_cache(maxsize=128)
    def immutable(self, path):
        return super().get(path)

    def queue(self):
        result = subprocess.run(["gh", "api", "--hostname", "github.com", "graphql", "--input", "-"],
                                input=json.dumps({"query": QUEUE}).encode(), check=True,
                                capture_output=True, timeout=30)
        data = json.loads(result.stdout)
        require("errors" not in data, "native queue could not be verified")
        return data["data"]["repository"]


QUEUE = """query InstallationQueue {
  repository(owner:"EffortlessMetrics", name:"perl-lsp-swarm") {
    id databaseId mergeQueue(branch:"main") {
      id configuration { maximumEntriesToBuild minimumEntriesToMerge maximumEntriesToMerge mergeMethod mergingStrategy }
      entries(first:1) { totalCount pageInfo { hasNextPage } nodes {
        id position state baseCommit { oid } headCommit { oid } pullRequest {
          id number headRefOid baseRefOid isDraft state headRepository { id }
          isInMergeQueue mergeQueueEntry { id mergeQueue { id } }
        }
      } }
    }
  }
}"""


def require(ok, reason):
    if not ok:
        raise ValueError("Policy source NOT_PROVEN: " + reason)


def install_entry(api, s, install):
    """Allow only the one reviewed installation PR in an otherwise empty queue."""
    repo = api.queue()
    queue = repo["mergeQueue"]
    require(repo["databaseId"] == subject.PRODUCT_ID and queue and queue["id"], "no verified product queue")
    config = queue["configuration"]
    require(all(type(config[k]) is int and config[k] == 1 for k in
                ("maximumEntriesToBuild", "minimumEntriesToMerge", "maximumEntriesToMerge"))
            and config["mergeMethod"] == "SQUASH" and config["mergingStrategy"] == "ALLGREEN",
            "installation requires the reviewed singleton queue")
    con = queue["entries"]
    require(type(con["totalCount"]) is int and con["totalCount"] == len(con["nodes"]) == 1
            and con["pageInfo"]["hasNextPage"] is False, "ambiguous installation group")
    entry = con["nodes"][0]
    pr = entry["pullRequest"]
    n, h, b = install["number"], install["head"], install["base"]
    require(s["ref"] == f"refs/heads/gh-readonly-queue/main/pr-{n}-{b}", "queue ref names a different PR or base")
    require(type(entry["position"]) is int and entry["position"] == 1 and entry["id"]
            and entry["state"] in {"AWAITING_CHECKS", "MERGEABLE", "LOCKED"}
            and entry["baseCommit"]["oid"] == b and entry["headCommit"]["oid"] == s["head"]
            and type(pr["number"]) is int and pr["number"] == n and pr["id"] == install["pr_node_id"]
            and pr["headRefOid"] == h and pr["baseRefOid"] == b and pr["headRepository"]["id"] == repo["id"]
            and pr["state"] == "OPEN" and pr["isDraft"] is False and pr["isInMergeQueue"] is True
            and pr["mergeQueueEntry"]["id"] == entry["id"] and pr["mergeQueueEntry"]["mergeQueue"]["id"] == queue["id"],
            "native group is not the reviewed installation member")
    p = subject.ref_oid(api, f"refs/pull/{n}/merge")
    require(subject.ref_oid(api, f"refs/pull/{n}/head") == h and p == install["preview"],
            "installation PR head or preview moved")
    preview = subject.commit(api, subject.TARGET, p)
    require([r["sha"] for r in preview["parents"]] == [b, h] and preview["tree"]["sha"] == install["tree"],
            "installation preview was not built from the reviewed inputs")
    return entry["id"]


def evaluate(api, s, policy):
    require(set(policy) == {"schema", "product_id", "steady_generation", "installation"}
            and type(policy["schema"]) is int and policy["schema"] in (1, 2) and policy["product_id"] == subject.PRODUCT_ID
            and re.fullmatch("[0-9a-f]{64}", policy["steady_generation"]), "invalid protected manifest")
    install = policy["installation"]
    if policy["schema"] == 2:
        edge = transition.coordinates(api, s, install, policy["steady_generation"])
        if edge is not None:
            mode, member = edge
            transition.original_checks(api)
            entry = install_entry(api, s, member) if s["phase"] == "merge_group" else ""
            return mode, (member, entry)
        require(s["phase"] == "merge_group", "ordinary PR has no independent source receipt")
    elif install is not None:
        require(set(install) == {"base", "base_tree", "number", "pr_node_id", "head", "preview", "tree"}
                and all(subject.oid(install[k]) for k in ("base", "base_tree", "head", "preview", "tree"))
                and len({install["base"], install["head"], install["preview"]}) == 3
                and subject.number(install["number"]) and isinstance(install["pr_node_id"], str)
                and bool(install["pr_node_id"]), "incomplete exact installation manifest")
        if s["base"] == install["base"]:
            require(s["trees"]["base"] == install["base_tree"] and s["trees"]["head"] == install["tree"]
                    and subject.commit(api, subject.TARGET, install["head"])["tree"]["sha"] == install["tree"]
                    and inventory.fingerprint(api, install["head"]) == policy["steady_generation"],
                    "installation does not produce the reviewed successor")
            if s["phase"] == "pull_request":
                pr = api.get(f"{subject.TARGET}/pulls/{install['number']}")
                require(pr["node_id"] == install["pr_node_id"] and pr["head"]["repo"]["id"] == subject.PRODUCT_ID
                        and s["number"] == install["number"] and s["head"] == install["head"]
                        and s["preview"] == install["preview"] and s["trees"]["preview"] == install["tree"],
                        "different installation PR, head or tested preview")
                return "installation_pr", pr["node_id"]
            require(s["phase"] == "merge_group", "unknown phase")
            return "installation_group", install_entry(api, s, install)
    require(s["phase"] in {"pull_request", "merge_group"}, "unknown phase")
    base = inventory.snapshot(api, s["base"])
    head = inventory.snapshot(api, s["head"])
    require(base.generation == head.generation == policy["steady_generation"],
            "product source differs from the reviewed generation")
    # The generation permits the original or any one valid sentence. Once a
    # sentence is present on the verified base, its actual blob is immutable.
    require(base.note_blob == inventory.DOC_BLOB or head.note_blob == base.note_blob,
            "landed field note was removed or replaced")
    if s["phase"] == "pull_request":
        preview = inventory.snapshot(api, s["preview"])
        require(preview.generation == policy["steady_generation"],
                "product source differs from the reviewed generation")
        require(preview.note_blob == head.note_blob, "preview field note differs from the admitted head")
    if policy["schema"] == 2:
        member = transition.steady_member(api, s)
        return "steady", (member, install_entry(api, s, member))
    return "steady", ""


def verify(api, policy, event, env, checkout):
    before = subject.resolve(api, event, env, checkout)
    decision = evaluate(api, before, policy)
    after = subject.resolve(api, event, env, checkout)
    require(after == before, "subject or policy changed during verification")
    if decision[0] == "installation_group":
        require(install_entry(api, after, policy["installation"]) == decision[1], "installation queue entry changed")
    if decision[0] in ("forward", "rollback"):
        require(before["run_attempt"] == 1 and (
            before["phase"] == "merge_group" or event["action"] == "opened"
        ), "transition requires a fresh opening or group attempt")
    if policy["schema"] == 2:
        require(evaluate(api, after, policy) == decision, "transition subject or membership changed")
    revision = before["preview"] if before["phase"] == "pull_request" else before["head"]
    stamp = f"{before['phase']}:{revision}:{before['run_id']}:{before['run_attempt']}"
    return {"result": "source_verified", "policy": before["policy_sha"], "subject": stamp, "mode": decision[0]}


def main():
    env = os.environ
    policy = json.loads((ROOT / ".github/queue-policy/manifest.json").read_bytes())
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_bytes())
    result = verify(Reads(), policy, event, env, ROOT)
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        for key, value in result.items():
            print(f"{key}={value}", file=out)


if __name__ == "__main__":
    main()
