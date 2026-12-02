"""The defining repository must never allocate its own product policy job."""
from pathlib import Path
import unittest

import yaml


class Placement(unittest.TestCase):
    def test_every_job_skips_source_repository_before_allocation(self):
        workflow = Path(__file__).resolve().parents[1] / "workflows/perl-lsp-queue-source.yml"
        jobs = yaml.safe_load(workflow.read_text())["jobs"]
        self.assertEqual(set(jobs), {"verify-source"})
        self.assertEqual(jobs["verify-source"]["if"], "github.repository_id != '1176803099'")
