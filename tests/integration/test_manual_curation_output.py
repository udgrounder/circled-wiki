import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from . import test_bundle_duplicate_reproduction as fixtures
from circled_wiki.core.curation_queue import list_curation_queue
from circled_wiki.core.curation_reviews import list_curation_reviews
from circled_wiki.core.frontmatter import render_markdown
from circled_wiki.core.repository import find_document_by_id
from circled_wiki.core.service import KnowledgeService
from circled_wiki.mcp.server import available_tools, handle_request


class ManualCurationOutputTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.fixture = fixtures.BundleDuplicateReproductionTests()
        self.root = self.fixture._project(temporary.name)
        (self.root.parent / ".circled-wiki/config.yaml").write_text("schema_version: 1\n")
        self.evidence_id = self.fixture._evidence(self.root, "manual", "예약 API 보안 변경", 2026)
        self.service = KnowledgeService(self.root)

    def submit(self, output):
        return self.service.submit_curation_output(
            self.evidence_id, output, generated_by="operator",
            curation_receipt="curation://manual/test",
        )

    def test_disabled_adapter_creates_bundle_and_consumes_queue_without_touching_evidence(self):
        evidence = find_document_by_id(self.root, self.evidence_id)
        before = evidence.path.read_bytes()
        with patch("circled_wiki.core.curation.subprocess.run", wraps=subprocess.run) as adapter:
            result = self.submit(self.fixture._output(self.evidence_id))
        self.assertTrue(all("duplicate-test-adapter" not in call.args[0] for call in adapter.call_args_list))
        self.assertEqual(result["action"], "created")
        bundle = find_document_by_id(self.root, result["bundle_id"])
        self.assertEqual(bundle.frontmatter["extensions"]["curation"]["generated_by"], "operator")
        self.assertEqual(bundle.frontmatter["extensions"]["curation"]["receipt"]["provider"], "manual")
        self.assertEqual(evidence.path.read_bytes(), before)
        self.assertEqual(list_curation_queue(self.root), [])
        with self.assertRaisesRegex(ValueError, "pending"):
            self.submit(self.fixture._output(self.evidence_id))

    def test_disabled_queue_exposes_manual_route_without_mutating_tasks(self):
        directory = self.root.parent / "workspace/task/curation_reconciliation"
        before = {p: p.read_bytes() for p in directory.glob("*.md")}
        item = list_curation_queue(self.root)[0]
        self.assertEqual(item["execution_mode"], "manual_agent")
        self.assertEqual(item["next_action"], "submit_curation_output")
        self.assertEqual(item["manual_next_action"], "propose_update_then_submit_curation_output")
        self.assertEqual(before, {p: p.read_bytes() for p in directory.glob("*.md")})

    def test_manual_no_bundle_consumes_queue_without_bundle_or_review(self):
        result = self.submit({"action": "no_bundle", "evidence_ids": [self.evidence_id], "rationale": "No reusable knowledge.", "recheck_condition": "New facts arrive."})
        self.assertEqual(result["action"], "no_bundle")
        self.assertEqual(list_curation_queue(self.root), [])
        self.assertEqual(list_curation_reviews(self.root), [])

    def test_invalid_or_unauthorized_output_keeps_queue_retryable(self):
        invalid = self.submit({"action": "invalid"})
        self.assertEqual(invalid["reason"], "contract_or_gate_rejected")
        output = self.fixture._output(self.evidence_id)
        output["domain"] = "operations"
        with patch("circled_wiki.core.curation.propose_update", return_value={"blocking_conditions": [], "creation_authorized": False}):
            denied = self.submit(output)
        self.assertEqual(denied["reason"], "taxonomy_creation_not_authorized")
        self.assertEqual(len(list_curation_queue(self.root)), 1)
        self.assertFalse(list((self.root / "bundles").rglob("*.md")))

    def test_blocked_proposal_cannot_consume_work(self):
        with patch("circled_wiki.core.curation.propose_update", return_value={"blocking_conditions": ["security"]}):
            result = self.submit(self.fixture._output(self.evidence_id))
        self.assertEqual(result["reason"], "proposal_blocked")
        self.assertEqual(len(list_curation_queue(self.root)), 1)

    def test_restricted_evidence_is_blocked_before_reading_source_for_every_outcome(self):
        evidence = find_document_by_id(self.root, self.evidence_id)
        data = dict(evidence.frontmatter)
        data["extensions"] = dict(data["extensions"], visibility="restricted")
        evidence.path.write_text(render_markdown(data, evidence.body))
        before = evidence.path.read_bytes()
        for action in ("guide", "manual", "runbook", "no_bundle"):
            with self.subTest(action=action):
                output = self.fixture._output(self.evidence_id)
                output.update(action=action, bundle_type=action, slug="api-security", recheck_condition="New facts arrive.")
                with patch("circled_wiki.core.curation.evidence_original_bytes", side_effect=AssertionError("restricted source must not be read")):
                    result = self.submit(output)
                self.assertEqual(result["reason"], "contract_or_gate_rejected")
                self.assertEqual(len(list_curation_queue(self.root)), 1)
                self.assertEqual(list_curation_reviews(self.root), [])
                self.assertEqual(evidence.path.read_bytes(), before)

    def test_manual_type_keeps_required_review_handoff(self):
        output = self.fixture._output(self.evidence_id)
        output.update(action="manual", bundle_type="manual", slug="api-security")
        with patch("circled_wiki.core.curation.propose_update", return_value={"blocking_conditions": [], "creation_authorized": True, "routing_hints": [{"domain": "engineering", "bundle_type": "manual", "auto_create": True}]}):
            result = self.submit(output)
        self.assertEqual(result["handoff"]["status"], "queued_for_review")
        self.assertEqual(len(list_curation_reviews(self.root)), 1)
        self.assertEqual(list_curation_queue(self.root), [])
        self.assertFalse(list((self.root / "bundles").rglob("*.md")))

    def test_existing_bundle_append_preserves_original_and_checks_base_checksum(self):
        target, self.evidence_id = self.fixture._existing_and_new(self.root)
        before = target.path.read_bytes()
        output = self.fixture._output(self.evidence_id)
        output.update(
            domain="operations", existing_bundle_candidates=[target.frontmatter["id"]],
            update_mode="append", base_body_checksum="sha256:" + "0" * 64,
        )
        rejected = self.submit(output)
        self.assertEqual(rejected["reason"], "contract_or_gate_rejected")
        self.assertEqual(target.path.read_bytes(), before)
        output["base_body_checksum"] = "sha256:" + hashlib.sha256(target.body.encode()).hexdigest()
        result = self.submit(output)
        self.assertEqual(result["action"], "updated")
        updated = find_document_by_id(self.root, target.frontmatter["id"])
        self.assertIn(target.body.strip(), updated.body)
        self.assertIn(output["body"].strip(), updated.body)

    def test_cli_submits_agent_output(self):
        from circled_wiki.cli.__main__ import run_cli

        args = ["circled-wiki", "submit-curation-output",
                "--evidence", self.evidence_id, "--output", json.dumps(self.fixture._output(self.evidence_id)),
                "--generated-by", "operator", "--curation-receipt", "test://manual-cli"]
        with patch("sys.argv", args), patch("circled_wiki.cli.__main__.project_root", return_value=self.root.parent), patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(run_cli(), 0)
        self.assertEqual(json.loads(stdout.getvalue())["action"], "created")

    def test_mcp_requires_operator_access_and_dispatches_output(self):
        self.assertNotIn("submit_curation_output", {tool["name"] for tool in available_tools("read_only")})
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "submit_curation_output", "arguments": {
                "evidence_id": self.evidence_id, "output": self.fixture._output(self.evidence_id),
                "generated_by": "operator", "curation_receipt": "test://manual-mcp",
            }}}
        denied = handle_request(request, self.service, access_mode="read_only")
        self.assertTrue(denied["result"]["isError"])
        response = handle_request(request, self.service, access_mode="operator")
        self.assertFalse(response["result"].get("isError", False))
        self.assertEqual(list_curation_queue(self.root), [])
