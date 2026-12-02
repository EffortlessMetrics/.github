"""Exercise the independent workflow, closed generations and exact transition."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import inventory
import subject
import verify
import test_subject as native

ROOT = Path(__file__).resolve().parents[2]
B, H, P, G = native.B, native.H, native.P, native.G


def add_tree(f, commits, marker):
    rows = [(b"controls", "040000", marker * 40)]
    tree = inventory.tree_oid(rows)
    f.rows[subject.TARGET + "/git/trees/" + tree] = {"sha":tree,"truncated":False,"tree":[
        {"path":"controls","mode":"040000","sha":marker*40,"type":"tree"}]}
    for sha in commits:
        f.rows[subject.TARGET + "/git/commits/" + sha]["tree"] = {"sha":tree}
    return tree


def fixture(directory, phase, transition=False):
    f = native.Fixture(directory, phase)
    # The controlled provider supplies both native phases' immutable commits and
    # PR refs, even on the G job which does not have a PR event payload.
    for sha, ps in ((B,[]),(H,[B]),(P,[B,H]),(G,[B])):
        f.rows[subject.TARGET + "/git/commits/" + sha] = {"sha":sha,"parents":[{"sha":p} for p in ps]}
    for ref, sha in ((f"refs/pull/{native.N}/head",H),(f"refs/pull/{native.N}/merge",P)):
        f.rows[f.ref_path(ref)]={"ref":ref,"object":{"type":"commit","sha":sha}}
    f.rows[subject.TARGET + f"/pulls/{native.N}"]["node_id"] = "PR_fixture"
    tree = add_tree(f,[B,H,P,G],"1")
    old = add_tree(f,[B],"2") if transition else tree
    install = {"base":B,"base_tree":old,"head":H,"preview":P,"tree":tree,"number":native.N,"pr_node_id":"PR_fixture"}
    policy = {"schema":1,"product_id":subject.PRODUCT_ID,"steady_generation":inventory.fingerprint(f,H),
              "installation":install if transition else None}
    entry = {"id":"entry","position":1,"state":"AWAITING_CHECKS","baseCommit":{"oid":B},"headCommit":{"oid":G},
             "pullRequest":{"number":native.N,"id":"PR_fixture","headRefOid":H,"baseRefOid":B,"headRepository":{"id":"R"},
                            "state":"OPEN","isDraft":False,"isInMergeQueue":True,
                            "mergeQueueEntry":{"id":"entry","mergeQueue":{"id":"Q"}}}}
    con = {"totalCount":1,"nodes":[entry],"pageInfo":{"hasNextPage":False}}
    conf = {"maximumEntriesToBuild":1,"minimumEntriesToMerge":1,"maximumEntriesToMerge":1,
            "mergeMethod":"SQUASH","mergingStrategy":"ALLGREEN"}
    f.queue_data = {"databaseId":subject.PRODUCT_ID,"id":"R","mergeQueue":{"id":"Q","configuration":conf,"entries":con}}
    f.queue = lambda: copy.deepcopy(f.queue_data)
    return f, policy


class Policy(unittest.TestCase):
    def setup_case(self, phase="pull_request", transition=False):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return fixture(directory.name,phase,transition)

    def evaluate(self, f, policy):
        return verify.verify(f,policy,f.event,f.env,f.root)

    def test_both_phase_receipts_keep_policy_and_preview_or_group_separate(self):
        for phase, rev in (("pull_request",P),("merge_group",G)):
            f,policy=self.setup_case(phase)
            self.assertEqual(self.evaluate(f,policy), dict(result="source_verified",policy=f.q,
                             subject=f"{phase}:{rev}:{native.RID}:{native.ATTEMPT}",mode="steady"))
            self.assertNotIn(f.q,(B,H,P,G))

    def test_each_checked_tree_can_independently_deny_source(self):
        for phase,shas in (("pull_request",(B,H,P)),("merge_group",(B,G))):
            for sha in shas:
                f,policy=self.setup_case(phase)
                add_tree(f,[sha],"3")
                with self.subTest(phase=phase,rev=sha),self.assertRaisesRegex(ValueError,"differs"):
                    self.evaluate(f,policy)

    def test_transition_accepts_only_the_named_installation_in_either_phase(self):
        for phase in ("pull_request","merge_group"):
            f,policy=self.setup_case(phase,True)
            self.assertTrue(self.evaluate(f,policy)["mode"].startswith("installation_"))
            for key, value in (("number",native.N+1),("pr_node_id","PR_other"),("preview","e"*40),("tree","1"*40)):
                bad=copy.deepcopy(policy);bad["installation"][key]=value
                with self.subTest(phase=phase,key=key),self.assertRaises((ValueError,KeyError)):
                    self.evaluate(f,bad)
            for key in ("base", "base_tree", "head"):
                bad=copy.deepcopy(policy);bad["installation"][key]="e"*40
                with self.subTest(phase=phase,key=key),self.assertRaises((ValueError,KeyError)):
                    self.evaluate(f,bad)
            policy["installation"]=None
            with self.assertRaisesRegex(ValueError,"differs"):
                self.evaluate(f,policy)

    def test_identical_group_tree_without_the_installed_member_and_entry_refuses(self):
        f,policy=self.setup_case("merge_group",True)
        con=f.queue_data["mergeQueue"]["entries"]
        entry=con["nodes"][0]
        for obj,mutate in ((con,{"totalCount":2}),(entry,{"headCommit":{"oid":H}}),
                           (entry["pullRequest"],{"id":"PR_sibling"}),(con,{"pageInfo":{"hasNextPage":True}})):
            with patch.dict(obj,mutate),self.assertRaises(ValueError): self.evaluate(f,policy)
        second=copy.deepcopy(f.queue_data)
        replacement=second["mergeQueue"]["entries"]["nodes"][0]
        replacement["id"]=replacement["pullRequest"]["mergeQueueEntry"]["id"]="replacement"
        with patch.object(f,"queue",side_effect=[f.queue_data,second]),self.assertRaisesRegex(ValueError,"changed"):
            self.evaluate(f,policy)

    def test_no_blanket_transition_on_different_source_or_regenerated_preview(self):
        f,policy=self.setup_case(transition=True)
        add_tree(f,[H,P],"4")
        with self.assertRaisesRegex(ValueError,"reviewed successor"):
            self.evaluate(f,policy)

    def test_workflow_fails_closed_when_a_step_or_binding_is_missing(self):
        import yaml
        workflow=yaml.safe_load((ROOT/subject.WORKFLOW).read_bytes())
        self.assertEqual(workflow[True],["pull_request","merge_group"])
        job=workflow["jobs"]["verify-source"]
        self.assertEqual(job["runs-on"],"ubuntu-24.04")
        self.assertEqual(set(workflow["permissions"].values()),{"read"})
        self.assertNotIn("env",job)
        first,checkout,command,final=job["steps"]
        self.assertEqual(checkout["with"]["repository"],subject.POLICY)
        self.assertEqual(checkout["with"]["ref"],"${{ job.workflow_sha }}")
        self.assertFalse(checkout["with"]["persist-credentials"])
        self.assertEqual(command["run"],"python3 -IB .github/queue-policy/verify.py")
        self.assertEqual(command["working-directory"],checkout["with"]["path"])
        self.assertEqual(final["if"],"always()")
        for phase in ("pull_request","merge_group"):
            f,policy=self.setup_case(phase)
            result=self.evaluate(f,policy)
            env={**os.environ,**f.env,"IDENTITY":"success","CHECKOUT":"success","VERIFIED":"success",
                 "RESULT":result["result"],"SUBJECT":result["subject"],"REVISION":result["policy"]}
            self.assertEqual(subprocess.run(["bash","-c",first["run"]],env=env).returncode,0)
            for change in ({},{"IDENTITY":"skipped"},{"CHECKOUT":"cancelled"},{"VERIFIED":"failure"},
                           {"REVISION":G},{"SUBJECT":""},{"RESULT":"success"}):
                with self.subTest(phase=phase,change=change):
                    self.assertEqual(subprocess.run(["bash","-c",final["run"]],env={**env,**change}).returncode==0, not change)
