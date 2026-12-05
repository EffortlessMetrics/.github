"""The first-opening job selector must agree with the independently reviewed manifest."""
from pathlib import Path
import json
import unittest

import yaml


class Placement(unittest.TestCase):
    def test_product_and_pinned_opening_are_selected_before_allocation(self):
        root = Path(__file__).resolve().parents[1]
        workflow = yaml.safe_load((root / "workflows/perl-lsp-queue-source.yml").read_text())
        self.assertEqual(set(workflow["jobs"]), {"verify-source"})
        gate = workflow["jobs"]["verify-source"]["if"]
        pin = json.loads((root / "queue-policy/manifest.json").read_bytes())["installation"]
        for context, value in [
            ("repository", "EffortlessMetrics/perl-lsp-swarm"), ("repository_id", "1244101844"),
            ("event_name", "merge_group"), ("event_name", "pull_request"),
            ("event.action", "opened"), ("run_attempt", "1"),
            ("event.pull_request.base.ref", "main"), ("event.pull_request.base.sha", pin["base"]),
            ("event.pull_request.head.sha", pin["head"]),
        ]:
            self.assertIn(f"github.{context} == '{value}'", gate)
        self.assertIn("github.event.pull_request.draft == false", gate)
        for prefix in ("bootstrap", "rollback"):
            self.assertIn(f"format('codex/19326-native-queue-{prefix}-{{0}}', github.event.pull_request.head.sha)", gate)
        for action in ("synchronize", "ready_for_review", "reopened"):
            self.assertNotIn(action, gate)
