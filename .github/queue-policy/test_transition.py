"""Check both directions against immutable Git-style trees and mutable provider coordinates."""
from copy import deepcopy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import inventory
import subject
import transition
import verify
from test_verify import add_tree, fixture
from test_subject import B, H, P, G, N


class Bridge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.f, self.policy = fixture(self.tmp.name, "merge_group", True)
        old = self.policy["installation"]
        self.pin = {k: old[k] for k in ("base", "base_tree", "head", "tree")}
        self.policy.update(schema=2, installation=self.pin)
        self.current = self.f.rows[subject.TARGET + f"/pulls/{N}"]
        for side in ("head", "base"):
            self.current[side]["repo"]["full_name"] = subject.PRODUCT
        self.current.update(merged=False)
        self.current["head"]["ref"] = transition.branch_for("forward", H)
        self.register(self.current)
        self.s = self.f.resolve()
        self.rule_path = subject.TARGET + "/rules/branches/main"
        self.rule = dict(type="required_status_checks", ruleset_id=16664791, ruleset_source_type="Repository",
                         ruleset_source=subject.PRODUCT, parameters=dict(strict_required_status_checks_policy=False,
                         do_not_enforce_on_create=False, required_status_checks=[
                             dict(context=c, integration_id=15368) for c in sorted(transition.FIVE)]))
        self.f.rows[self.rule_path] = [self.rule]

    def test_original_five_cannot_be_replaced_by_another_layer_or_an_unpinned_issuer(self):
        # Stronger/additional requirements coexist with the original five.
        self.rule["parameters"]["strict_required_status_checks_policy"] = True
        self.rule["parameters"]["required_status_checks"].append(dict(context="another required check"))
        self.f.rows[self.rule_path].append(dict(type="required_status_checks", ruleset_id=7,
                ruleset_source_type="Organization", ruleset_source="EffortlessMetrics",
                parameters=deepcopy(self.rule["parameters"])))
        self.assertEqual(verify.evaluate(self.f,self.s,self.policy)[0], "forward")
        for change in (dict(context="replacement"), dict(integration_id=None), dict(integration_id=-1),
                       dict(integration_id=42), dict(integration_id="15368")):
            check = self.rule["parameters"]["required_status_checks"][0]
            with self.subTest(change=change), patch.dict(check, change), self.assertRaises(ValueError):
                verify.evaluate(self.f,self.s,self.policy)
        for changes in (dict(ruleset_id=8), dict(ruleset_source="Other/repo"), dict(ruleset_source_type="Organization")):
            with patch.dict(self.rule, changes), self.assertRaises(ValueError):
                verify.evaluate(self.f,self.s,self.policy)
        with patch.dict(self.rule["parameters"], do_not_enforce_on_create=True), self.assertRaises(ValueError):
            verify.evaluate(self.f,self.s,self.policy)
        with patch.dict(self.f.rows,{self.rule_path:[self.rule]*30}), self.assertRaisesRegex(ValueError,"incomplete"):
            verify.evaluate(self.f,self.s,self.policy)


    def register(self, pr):
        branch = pr["head"]["ref"]
        url = f"{subject.TARGET}/pulls?state=all&base=main&head=EffortlessMetrics%3A{branch.replace('/', '%2F')}&per_page=2"
        self.f.rows[url] = [dict(number=pr["number"], node_id=pr["node_id"])]
        self.f.rows[subject.TARGET + f"/pulls/{pr['number']}"] = pr
        return url

    def test_exact_forward_requires_current_digest_pr_and_named_singleton(self):
        mode, info = verify.evaluate(self.f, self.s, self.policy)
        self.assertEqual((mode, info[0]["number"]), ("forward", N))
        for change in (dict(ref=self.s["ref"]+"a"), dict(trees={**self.s["trees"], "head":self.pin["base_tree"]})):
            with self.subTest(change=change), self.assertRaises(ValueError):
                verify.evaluate(self.f, {**self.s, **change}, self.policy)
        url = self.register(self.current)
        with patch.dict(self.f.rows, {url:self.f.rows[url]*2}), self.assertRaisesRegex(ValueError, "one historical"):
            verify.evaluate(self.f, self.s, self.policy)
        with patch.dict(self.current["head"], ref="different"), self.assertRaisesRegex(ValueError, "wrong transition PR"):
            verify.evaluate(self.f, self.s, self.policy)
        pr = dict(self.s, phase="pull_request", head=H, preview=P, number=N,
                  trees={**self.s["trees"], "preview":self.pin["tree"]})
        self.assertEqual(verify.evaluate(self.f, pr, self.policy)[0], "forward")
        with self.assertRaisesRegex(ValueError, "wrong transition PR"):
            verify.evaluate(self.f, {**pr, "number":N+1}, self.policy)

    def commit(self, oid, parent, tree):
        self.f.rows[f"{subject.TARGET}/git/commits/{oid}"] = dict(sha=oid, tree=dict(sha=tree), parents=[dict(sha=parent)])

    def inverse_fixture(self):
        landed = "e" * 40
        self.commit(landed, B, self.pin["tree"])
        self.current.update(state="closed", merged=True, merged_at="2026-12-05T00:00:00Z", merge_commit_sha=landed)
        r, tree = transition.inverse(self.f, landed, self.pin, self.policy["steady_generation"])
        # Git itself must reproduce the canonical raw object.
        raw = transition.rollback_bytes(landed, self.pin["base_tree"])
        git_sha = subprocess.check_output(["git","hash-object","-t","commit","--stdin"],input=raw).decode().strip()
        self.assertEqual(r, git_sha)
        self.assertEqual(tree, self.pin["base_tree"])
        return landed, r, tree

    def test_inverse_requires_landed_protected_pr_and_canonical_head(self):
        landed, r, tree = self.inverse_fixture()
        n = N+1
        rollback = deepcopy(self.current)
        rollback.update(state="open", draft=False, merged=False, merge_commit_sha=P, number=n, node_id="PR_rollback")
        rollback["head"].update(sha=r, ref=transition.branch_for("rollback",r))
        rollback["base"]["sha"] = landed
        self.register(rollback)
        self.commit(r, landed, tree)
        self.commit(P, landed, tree)
        self.f.rows[f"{subject.TARGET}/git/commits/{P}"]["parents"].append(dict(sha=r))
        for suffix, oid in (("head",r), ("merge",P)):
            ref = f"refs/pull/{n}/{suffix}"
            self.f.rows[self.f.ref_path(ref)] = dict(ref=ref, object=dict(type="commit", sha=oid))
        s = dict(phase="pull_request", base=landed, number=n, head=r, preview=P,
                 trees=dict(base=self.pin["tree"], head=tree, preview=tree))
        self.assertEqual(verify.evaluate(self.f, s, self.policy)[0], "rollback")
        for change in (dict(head=H), dict(preview=G)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                verify.evaluate(self.f,{**s, **change},self.policy)
        with patch.dict(self.current, merge_commit_sha=G), self.assertRaisesRegex(ValueError, "wrong protected squash"):
            verify.evaluate(self.f, s, self.policy)

    def test_post_canary_target_preserves_only_the_landed_note(self):
        landed, _, _ = self.inverse_fixture()
        note_landing, note_head = "8"*40, "9"*40
        # Build both old and new note paths as content-addressed trees, alongside a fixed sibling.
        def note_tree(blob):
            node = ("100644", blob)
            for i, name in enumerate(reversed((*inventory.DOC_DIR, inventory.DOC_FILE))):
                rows = [(name.encode(), *node), (b"other", "100644", f"{i+1}"*40)]
                t = inventory.tree_oid(rows)
                entries = [dict(path=k.decode(), mode=m, type=inventory.KINDS[m], sha=v) for k,m,v in rows]
                self.f.rows[f"{subject.TARGET}/git/trees/{t}"] = dict(sha=t,truncated=False,tree=entries)
                node = ("040000",t)
            return node[1]
        self.pin["base_tree"] = note_tree(inventory.DOC_BLOB)
        new_note = "1"*40
        target = note_tree(new_note)
        landed_tree = "2"*40
        self.commit(note_landing, landed, landed_tree)
        self.commit(note_head, landed, landed_tree)
        note = deepcopy(self.current)
        note.update(number=N+1, node_id="PR_note", merge_commit_sha=note_landing)
        note["head"].update(sha=note_head,ref="field-note")
        note["base"]["sha"] = landed
        self.f.rows[f"{subject.TARGET}/pulls/{N+1}"] = note
        self.f.rows[f"{subject.TARGET}/commits/{note_landing}/pulls?per_page=2"] = [note]
        generation = self.policy["steady_generation"]
        with patch.object(inventory, "snapshot", return_value=inventory.Snapshot(generation,new_note)):
            r,t = transition.inverse(self.f,note_landing,self.pin,generation)
            self.assertEqual(t,target)
            self.assertNotEqual(t,self.pin["base_tree"])
            self.assertNotEqual(r,inventory.git_oid(b"commit",transition.rollback_bytes(note_landing,self.pin["base_tree"])))
            with patch.dict(note, merged=False), self.assertRaises(ValueError):
                transition.inverse(self.f,note_landing,self.pin,generation)

    def test_steady_group_still_needs_exact_member_and_ordinary_pr_has_no_receipt(self):
        steady = dict(self.pin, base="f"*40)
        self.policy["installation"] = steady
        add_tree(self.f,[B,H,P,G],"1")
        self.s["trees"]["base"] = self.s["trees"]["head"]
        self.assertEqual(verify.evaluate(self.f,self.s,self.policy)[0], "steady")
        with self.assertRaisesRegex(ValueError,"native queue member ref"):
            verify.evaluate(self.f,{**self.s,"ref":self.s["ref"]+"x"},self.policy)
        with patch.dict(self.current, draft=True), self.assertRaisesRegex(ValueError,"steady queue member"):
            verify.evaluate(self.f,self.s,self.policy)
        with self.assertRaisesRegex(ValueError,"ordinary PR"):
            verify.evaluate(self.f,{**self.s,"phase":"pull_request"},self.policy)

    @staticmethod
    def waiting_successor():
        return dict(id="second", position=2, state="QUEUED", baseCommit=None, headCommit=None,
                       pullRequest=dict(number=N+1, id="PR_second", isInMergeQueue=True,
                                        mergeQueueEntry=dict(id="second", mergeQueue=dict(id="Q"))))

    def test_waiting_successor_can_arrive_during_steady_receipt(self):
        self.policy["installation"] = dict(self.pin, base="f"*40)
        add_tree(self.f, [B, H, P, G], "1")
        initial = self.f.queue_data
        queued = deepcopy(initial)
        connection = queued["mergeQueue"]["entries"]
        first = connection["nodes"][0]
        waiting = self.waiting_successor()
        connection.update(totalCount=2, nodes=[first, waiting])

        def receipt():
            return verify.verify(self.f, self.policy, self.f.event, self.f.env, self.f.root)

        with patch.object(self.f, "queue", side_effect=[initial, queued]):
            result = receipt()
        self.assertEqual(result["result"], "source_verified")
        self.assertEqual(result["subject"], f"merge_group:{G}:{self.s['run_id']}:{self.s['run_attempt']}")
        self.assertEqual(result["mode"], "steady")

        for component, change in ((waiting, dict(headCommit=dict(oid=G))), (waiting, dict(state="AWAITING_CHECKS")),
                                  (waiting, dict(position=1)), (waiting, dict(baseCommit=dict(oid=B))),
                                  (waiting["pullRequest"], dict(number=N)), (first, dict(headCommit=dict(oid=H))),
                                  (connection, dict(totalCount=3)), (connection["pageInfo"], dict(hasNextPage=True))):
            with self.subTest(change=change), patch.dict(component, change), patch.object(
                self.f, "queue", side_effect=[initial, queued]
            ), self.assertRaises(ValueError):
                receipt()

        with patch.dict(first, id="replacement"), patch.dict(first["pullRequest"]["mergeQueueEntry"], id="replacement"), patch.object(
            self.f, "queue", side_effect=[initial, queued]
        ), self.assertRaisesRegex(ValueError, "membership changed"):
            receipt()

    def test_transition_rejects_waiting_successor(self):
        connection = self.f.queue_data["mergeQueue"]["entries"]
        connection["nodes"].append(self.waiting_successor())
        connection["totalCount"] = 2
        with self.assertRaisesRegex(ValueError, "otherwise empty queue"):
            verify.evaluate(self.f, self.s, self.policy)
