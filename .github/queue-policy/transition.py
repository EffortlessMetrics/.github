"""Bind a reviewed pair of source trees to a live native installation or its exact inverse."""
import hashlib
import re
from urllib.parse import urlencode

import inventory
import subject


def require(ok, reason):
    subject.require(ok, reason)


FIVE = frozenset((
    "Compile All Targets (bit-rot guard)", "Conflict marker check", "validate-title",
    "Perl LSP Rust Small Result", "ripr+ New Gap Gate",
))


def original_checks(api):
    # GitHub returns active rules across all layers. Only the reviewed repository
    # rule can establish this floor. All additional GitHub requirements still apply.
    rows = api.get(subject.TARGET + "/rules/branches/main")
    require(isinstance(rows, list) and len(rows) < 30, "incomplete effective main rules")
    matches = [rule for rule in rows if rule["type"] == "required_status_checks"
               and rule["ruleset_id"] == 16664791 and rule["ruleset_source_type"] == "Repository"
               and rule["ruleset_source"] == subject.PRODUCT]
    require(len(matches) == 1, "missing or ambiguous original status-check rule")
    params = matches[0]["parameters"]
    require(set(params) == {"strict_required_status_checks_policy", "do_not_enforce_on_create", "required_status_checks"}
            and type(params["strict_required_status_checks_policy"]) is bool
            and params["do_not_enforce_on_create"] is False, "unknown or weaker status-check policy")
    checks = params["required_status_checks"]
    require(isinstance(checks, list), "incomplete required status checks")
    selected = []
    for check in checks:
        if check["context"] in FIVE:
            require(type(check.get("integration_id")) is int and check["integration_id"] == 15368,
                    "wrong original required check issuer")
            selected.append(check["context"])
    require(len(selected) == len(FIVE) and set(selected) == FIVE, "missing or ambiguous original five checks")


def branch_for(mode, head):
    prefix = "bootstrap" if mode == "forward" else "rollback"
    return f"codex/19326-native-queue-{prefix}-{head}"


def unique_pr(api, branch):
    query = urlencode(dict(state="all", base="main", head=f"EffortlessMetrics:{branch}", per_page=2))
    matches = api.get(f"{subject.TARGET}/pulls?{query}")
    require(isinstance(matches, list) and len(matches) == 1, "digest branch must have one historical PR")
    return product_pr(api, matches[0], branch)


def product_pr(api, row, branch=None):
    n = row["number"]
    require(subject.number(n), "invalid PR number")
    pr = api.get(f"{subject.TARGET}/pulls/{n}")
    require(pr["number"] == n and isinstance(pr["node_id"], str) and pr["node_id"]
            and pr["node_id"] == row["node_id"] and pr["base"]["ref"] == "main"
            and all(pr[k]["repo"]["id"] == subject.PRODUCT_ID and
                    pr[k]["repo"]["full_name"] == subject.PRODUCT for k in ("base", "head"))
            and (branch is None or pr["head"]["ref"] == branch), "wrong transition PR or repository")
    return pr


def revert_tree(api, old_tree, note_blob, depth=0):
    """Rebuild only the old field note's ancestors. All siblings retain their Git identities."""
    entries, rows = inventory.read_tree(api, old_tree)
    path = (*inventory.DOC_DIR, inventory.DOC_FILE)
    for i, entry in enumerate(entries):
        if entry["path"] != path[depth]:
            continue
        name, mode, sha = rows[i]
        if depth < len(path) - 1:
            require(mode == "040000", "wrong rollback note directory")
            replacement = revert_tree(api, sha, note_blob, depth + 1)
        else:
            require(mode == "100644" and sha == inventory.DOC_BLOB, "wrong original rollback note")
            replacement = note_blob
        rows[i] = name, mode, replacement
        return inventory.tree_oid(rows)
    raise ValueError("original rollback note missing")


def rollback_bytes(base, tree):
    """Canonical unsigned commit object. Protected PR approvals remain independently required."""
    require(subject.oid(base) and subject.oid(tree), "invalid rollback parent or tree")
    author = "Queue rollback <rollback@example.invalid> 946684800 +0000"
    return (f"tree {tree}\nparent {base}\nauthor {author}\ncommitter {author}\n\n"
            "Restore the reviewed pre-install queue sources\n").encode("ascii")


def merged(pr, landing, prior):
    require(pr["state"] == "closed" and pr["merged"] is True and pr["merged_at"]
            and pr["merge_commit_sha"] == landing and pr["base"]["sha"] == prior,
            "wrong protected squash landing")


def inverse(api, base, pin, generation):
    current = subject.commit(api, subject.TARGET, base)
    parents = current["parents"]
    require(len(parents) == 1 and subject.oid(parents[0]["sha"]), "rollback requires a single squash parent")
    prior = parents[0]["sha"]
    target = pin["base_tree"]
    if prior == pin["base"]:
        landed = base
    else:
        # Only one intervening merged note is eligible. Unknown history and unrelated bytes refuse.
        landed = prior
        note = inventory.snapshot(api, base)
        require(note.generation == generation and subject.oid(note.note_blob) and note.note_blob != inventory.DOC_BLOB,
                "intervening landing is not the reviewed single note")
        matches = api.get(f"{subject.TARGET}/commits/{base}/pulls?per_page=2")
        require(isinstance(matches, list) and len(matches) == 1, "ambiguous canary landing")
        pr = product_pr(api, matches[0])
        merged(pr, base, landed)
        require(subject.commit(api, subject.TARGET, pr["head"]["sha"])["tree"]["sha"] == current["tree"]["sha"],
                "canary PR head did not produce the landed note tree")
        target = revert_tree(api, target, note.note_blob)

    installation = subject.commit(api, subject.TARGET, landed)
    require([row["sha"] for row in installation["parents"]] == [pin["base"]]
            and installation["tree"]["sha"] == pin["tree"], "base is not the exact installed squash")
    pr = unique_pr(api, branch_for("forward", pin["head"]))
    merged(pr, landed, pin["base"])
    require(pr["head"]["sha"] == pin["head"], "wrong merged installation head")
    head = inventory.git_oid(b"commit", rollback_bytes(base, target))
    return head, target


def steady_member(api, s):
    ref = re.fullmatch(r"refs/heads/gh-readonly-queue/main/pr-([1-9][0-9]{0,18})-" + s["base"], s["ref"])
    require(ref, "unexpected native queue member ref")
    n = int(ref.group(1))
    pr = api.get(f"{subject.TARGET}/pulls/{n}")
    h = subject.ref_oid(api, f"refs/pull/{n}/head")
    p = subject.ref_oid(api, f"refs/pull/{n}/merge")
    require(pr["number"] == n and isinstance(pr["node_id"], str) and pr["node_id"]
            and pr["state"] == "open" and pr["draft"] is False and pr["merged"] is False
            and pr["base"]["ref"] == "main" and pr["base"]["sha"] == s["base"]
            and pr["head"]["sha"] == h and pr["merge_commit_sha"] == p
            and all(pr[k]["repo"]["id"] == subject.PRODUCT_ID and pr[k]["repo"]["full_name"] == subject.PRODUCT
                    for k in ("base", "head")) and len({s["base"], h, p}) == 3
            and subject.commit(api, subject.TARGET, h)["tree"]["sha"] == s["trees"]["head"],
            "wrong steady queue member or changed candidate tree")
    return dict(base=s["base"], head=h, preview=p, number=n, pr_node_id=pr["node_id"], tree=s["trees"]["head"])


def coordinates(api, s, pin, generation):
    require(isinstance(pin, dict) and set(pin) == {"base", "base_tree", "head", "tree"}
            and all(subject.oid(v) for v in pin.values()) and pin["base"] != pin["head"]
            and pin["base_tree"] != pin["tree"], "invalid exact source transition manifest")
    if s["base"] == pin["base"]:
        mode, head, tree = "forward", pin["head"], pin["tree"]
        require(s["trees"]["base"] == pin["base_tree"], "wrong transition base tree")
    elif s["trees"]["head"] != s["trees"]["base"] and (
            s["trees"]["head"] == pin["base_tree"] or inventory.fingerprint(api, s["head"])
            == hashlib.sha256(inventory.GENERATION + bytes.fromhex(pin["base_tree"])).hexdigest()):
        mode = "rollback"
        head, tree = inverse(api, s["base"], pin, generation)
    else:
        return None

    require(subject.commit(api, subject.TARGET, pin["base"])["tree"]["sha"] == pin["base_tree"]
            and subject.commit(api, subject.TARGET, pin["head"])["tree"]["sha"] == pin["tree"]
            and inventory.fingerprint(api, pin["head"]) == generation, "inconsistent reviewed source objects")
    require(s["trees"]["head"] == tree, "candidate or group differs from exact transition tree")
    pr = unique_pr(api, branch_for(mode, head))
    n = pr["number"]
    preview = subject.ref_oid(api, f"refs/pull/{n}/merge")
    require(subject.ref_oid(api, f"refs/pull/{n}/head") == head
            and pr["state"] == "open" and pr["draft"] is False and pr["merged"] is False
            and pr["base"]["sha"] == s["base"] and pr["head"]["sha"] == head
            and pr["merge_commit_sha"] == preview and len({s["base"], head, preview}) == 3,
            "stale transition candidate or preview")
    candidate = subject.commit(api, subject.TARGET, head)
    tested = subject.commit(api, subject.TARGET, preview)
    require(candidate["tree"]["sha"] == tested["tree"]["sha"] == tree
            and [p["sha"] for p in tested["parents"]] == [s["base"], head], "transition preview mismatch")
    if mode == "rollback":
        require([p["sha"] for p in candidate["parents"]] == [s["base"]], "wrong inverse parent")
    if s["phase"] == "pull_request":
        require(s["number"] == n and s["head"] == head and s["preview"] == preview
                and s["trees"]["preview"] == tree, "wrong transition PR subject")
    else:
        require(s["phase"] == "merge_group", "unknown transition event")
    return mode, dict(base=s["base"], head=head, tree=tree, preview=preview,
                      number=n, pr_node_id=pr["node_id"])
