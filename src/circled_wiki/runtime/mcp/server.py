"""Minimal stdio JSON-RPC MCP adapter for Knowledge Service and Workflow tools."""

import base64
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from circled_wiki.config.paths import project_root
from circled_wiki.config.settings import load_settings
from circled_wiki.core.publisher import PublishError
from circled_wiki.core.service import KnowledgeService


TOOLS = [
    {"name": "search_knowledge", "description": "Search knowledge Bundles and Evidence Records.", "inputSchema": {"type": "object", "required": ["query"], "properties": {"query": {"type": "string"}, "filters": {"type": "object"}}}},
    {"name": "read_bundle", "description": "Read one Bundle with frontmatter and Markdown body.", "inputSchema": {"type": "object", "required": ["bundle_id"], "properties": {"bundle_id": {"type": "string"}}}},
    {"name": "prepare_context", "description": "Create a source-preserving context package for a task.", "inputSchema": {"type": "object", "required": ["task_description"], "properties": {"task_description": {"type": "string"}, "bundle_ids": {"type": "array", "items": {"type": "string"}}}}},
    {"name": "propose_update", "description": "Create a non-writing Evidence-based curation proposal.", "inputSchema": {"type": "object", "required": ["evidence_id"], "properties": {"evidence_id": {"type": "string"}}}},
    {"name": "propose_bundle_reclassification", "description": "Read-only proposal for an explicit Bundle type/domain/path reclassification.", "inputSchema": {"type": "object", "required": ["bundle_id", "domain", "bundle_type"], "properties": {"bundle_id": {"type": "string"}, "domain": {"type": "string"}, "bundle_type": {"type": "string"}}}},
    {"name": "propose_pending", "description": "Batch pending non-restricted Evidence into non-writing curation proposals.", "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100}}}},
    {"name": "capture_conversation", "description": "Create and validate a pending Inbox conversation from collected content. A collection Agent may call this directly, or hand the same inputs to the Wiki Agent for proxy execution.", "inputSchema": {"type": "object", "required": ["content", "provider", "title", "why_collected", "intended_use", "idempotency_key"], "properties": {"content": {"type": "string", "minLength": 1}, "provider": {"type": "string"}, "title": {"type": "string"}, "why_collected": {"type": "string"}, "intended_use": {"type": "array", "minItems": 1, "items": {"type": "string"}}, "idempotency_key": {"type": "string"}, "thread_ref": {"type": "string"}, "turn_from": {"type": "integer", "minimum": 0}, "turn_to": {"type": "integer", "minimum": 0}, "artifacts": {"type": "array", "items": {"type": "object"}}}}},
    {"name": "capture_document", "description": "Create and validate a pending Inbox document from collected source content and provenance. A collection Agent may call this directly, or hand the same inputs to the Wiki Agent for proxy execution.", "inputSchema": {"type": "object", "required": ["content", "provider", "title", "why_collected", "intended_use", "idempotency_key"], "properties": {"content": {"type": "string", "minLength": 1}, "provider": {"type": "string"}, "title": {"type": "string"}, "why_collected": {"type": "string"}, "intended_use": {"type": "array", "minItems": 1, "items": {"type": "string"}}, "idempotency_key": {"type": "string"}, "source_url": {"type": "string"}, "source_locator": {"type": "string"}, "captured_from": {"type": "string", "enum": ["api", "webhook", "manual", "upload", "sync"], "default": "sync"}}}},
    {"name": "capture_file", "description": "Create and validate a versioned pending Inbox file envelope while preserving the original payload. A collection Agent may call this directly, or hand the same v1 input to the Wiki Agent for proxy execution.", "inputSchema": {"type": "object", "required": ["payload_base64", "original_filename", "provider", "title", "why_collected", "intended_use", "idempotency_key"], "properties": {"contract_version": {"type": "string", "enum": ["v1"], "default": "v1"}, "payload_base64": {"type": "string", "minLength": 1}, "original_filename": {"type": "string"}, "provider": {"type": "string"}, "title": {"type": "string"}, "why_collected": {"type": "string"}, "intended_use": {"type": "array", "minItems": 1, "items": {"type": "string"}}, "idempotency_key": {"type": "string"}, "source_url": {"type": "string"}, "source_locator": {"type": "string"}, "captured_from": {"type": "string", "enum": ["api", "webhook", "manual", "upload", "sync"], "default": "upload"}}}},
    {"name": "inspect_inbox", "description": "Read-only validation of pending conversation, document, and file Inbox items against the inspection gate.", "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100}}}},
    {"name": "record_inbox_pii_scan", "description": "Attach a low-level external scanner result as a compatibility input. It never resolves the integrated Data Protection Review or creates the final data_protection_receipt; call review_data_protection for the single acceptance Receipt.", "inputSchema": {"type": "object", "required": ["intake_id", "scanner", "scanner_version", "result", "reviewed_by", "receipt"], "properties": {"intake_id": {"type": "string"}, "scanner": {"type": "string"}, "scanner_version": {"type": "string"}, "result": {"type": "string", "enum": ["passed", "masked", "needs_review"]}, "reviewed_by": {"type": "string"}, "receipt": {"type": "string"}, "scanned_at": {"type": "string", "format": "date-time"}}}},
    {"name": "list_inbox_review_queue", "description": "List exceptional Inbox contract tasks that are awaiting a user-only decision. Agent reprocessing work is not included in this view.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "quarantine_inbox_item", "description": "Move a classifier-confirmed non-business Inbox item to reversible quarantine. It is excluded from Evidence and Curation until a later batch decision.", "inputSchema": {"type": "object", "required": ["intake_id", "classifier", "rule_version", "reason"], "properties": {"intake_id": {"type": "string"}, "classifier": {"type": "string"}, "rule_version": {"type": "string"}, "reason": {"type": "string"}}}},
    {"name": "list_inbox_disposals", "description": "List quarantined Inbox items that await a batch recover-or-dispose decision without returning source content.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "decide_inbox_disposal", "description": "Recover one quarantined Inbox item or dispose its original while retaining a minimal decision receipt.", "inputSchema": {"type": "object", "required": ["intake_id", "decision", "actor"], "properties": {"intake_id": {"type": "string"}, "decision": {"type": "string", "enum": ["recover", "dispose"]}, "actor": {"type": "string"}}}},
    {"name": "review_data_protection", "description": "Run the integrated PII Scan and Agent sensitivity review. Mask Agent-identified restricted text findings, retain permitted business contact context, and record a safe receipt without retaining finding values.", "inputSchema": {"type": "object", "required": ["intake_id", "actor", "context", "checks", "rationale"], "properties": {"intake_id": {"type": "string"}, "actor": {"type": "string"}, "context": {"type": "string"}, "checks": {"type": "array", "minItems": 4, "maxItems": 4, "items": {"type": "string"}}, "rationale": {"type": "string", "minLength": 1}, "findings": {"type": "array", "items": {"type": "object", "required": ["category", "value"], "properties": {"category": {"type": "string"}, "value": {"type": "string", "minLength": 1}}}}}}},
    {"name": "request_inbox_sensitivity_decision", "description": "Move an unresolved sensitivity inspection to awaiting_user without copying the source. Record the exact question, blocked step, missing procedure, safe next action, facts, and hypotheses.", "inputSchema": {"type": "object", "required": ["intake_id", "actor", "question", "missing_procedure", "safe_next_action", "facts", "hypotheses"], "properties": {"intake_id": {"type": "string"}, "actor": {"type": "string"}, "question": {"type": "string", "minLength": 1}, "missing_procedure": {"type": "string", "minLength": 1}, "safe_next_action": {"type": "string", "minLength": 1}, "facts": {"type": "array", "items": {"type": "string"}}, "hypotheses": {"type": "array", "items": {"type": "string"}}, "reopen_reason": {"type": "string", "minLength": 1, "description": "Explicit correction reason to reopen a completed Inbox review and invalidate its receipt."}}}},
    {"name": "accept_inbox", "description": "Record an identified inspector acceptance for one pending Inbox item that passes all gates.", "inputSchema": {"type": "object", "required": ["intake_id", "actor"], "properties": {"intake_id": {"type": "string"}, "actor": {"type": "string"}}}},
    {"name": "accept_ready_inbox", "description": "In one bounded traversal, accept every pending Inbox item that already passes all inspection gates. It never resolves sensitivity or PII review items.", "inputSchema": {"type": "object", "required": ["actor"], "properties": {"actor": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100}}}},
    {"name": "reconcile_inbox", "description": "Use the installed Inbox contract to advance ready pending items through acceptance and accepted items through Evidence ingestion. It never infers sensitivity or PII review decisions.", "inputSchema": {"type": "object", "required": ["actor"], "properties": {"actor": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100}}}},
    {"name": "reconcile_curation", "description": "Use the installed Curation contract to run configured analysis, durable no_bundle decisions, and Review Queue creation results. It never approves meaning changes or applies revisions.", "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100}}}},
    {"name": "ingest_accepted", "description": "Convert accepted Inbox items to Evidence without performing curation.", "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100}}}},
    {"name": "create_draft_bundle", "description": "Create a tagged policy, guide, decision, spec, reference, or report Draft from one Evidence item. Manual and runbook Drafts require pre-creation curation review. This tool cannot activate a Bundle.", "inputSchema": {"type": "object", "required": ["domain", "slug", "title", "bundle_type", "summary", "evidence_id", "body", "actor", "tags"], "properties": {"domain": {"type": "string"}, "slug": {"type": "string"}, "title": {"type": "string"}, "bundle_type": {"type": "string", "enum": ["policy", "guide", "decision", "spec", "reference", "report"]}, "summary": {"type": "string"}, "evidence_id": {"type": "string"}, "body": {"type": "string"}, "actor": {"type": "string"}, "tags": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}}}}},
    {"name": "list_curation_candidates", "description": "List Draft Bundle candidates that need or have recorded review. Active knowledge is excluded.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_pending_promotions", "description": "List approved Draft Bundles that still require a separate Owner and Security-gated promotion. It is read-only.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_curation_reviews", "description": "List Git-tracked Curation review cards. Evidence originals are not returned.", "inputSchema": {"type": "object", "properties": {"include_resolved": {"type": "boolean", "default": False}}}},
    {"name": "list_curation_queue", "description": "List pending per-Evidence work items. A blocked item also exposes its safe reason and next_action; Evidence content is never copied into the queue.", "inputSchema": {"type": "object", "properties": {"include_resolved": {"type": "boolean", "default": False}}}},
    {"name": "submit_curation_output", "description": "Apply Agent-authored CurationOutput without an adapter through the same proposal, taxonomy, security, revision and review Gates. Requires a pending Queue item.", "inputSchema": {"type": "object", "required": ["evidence_id", "output", "generated_by", "curation_receipt"], "properties": {"evidence_id": {"type": "string"}, "output": {"type": "object"}, "generated_by": {"type": "string"}, "curation_receipt": {"type": "string"}}}},
    {"name": "refresh_curation_queue", "description": "Repair pending workspace/task/curation_reconciliation contract tasks by scanning Evidence, Review cards, and Bundle references.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "decide_curation_review", "description": "Apply a reviewer decision. A successful new-Draft approval records required provenance in the Bundle, then removes the consumed Review card.", "inputSchema": {"type": "object", "required": ["review_id", "action", "actor"], "properties": {"review_id": {"type": "string"}, "action": {"type": "string", "enum": ["approve", "no_bundle", "needs_changes", "needs_review"]}, "actor": {"type": "string"}, "note": {"type": "string"}}}},
    {"name": "apply_approved_curation_update", "description": "Apply exactly one approved, checksum- and revision-bound update review to its existing Bundle, then remove the consumed Review card.", "inputSchema": {"type": "object", "required": ["review_id", "actor"], "properties": {"review_id": {"type": "string"}, "actor": {"type": "string"}}}},
    {"name": "create_curation_review", "description": "Create a checksum-bound manual or runbook review card from an explicit validated curation proposal.", "inputSchema": {"type": "object", "required": ["evidence_id", "output", "generated_by", "curation_receipt"], "properties": {"evidence_id": {"type": "string"}, "output": {"type": "object"}, "generated_by": {"type": "string"}, "curation_receipt": {"type": "string"}}}},
    {"name": "review_curation_candidate", "description": "Record needs-changes, approval, rejection, or merge of a Draft candidate. Approval remains Draft until a separate Active-publication Gate passes.", "inputSchema": {"type": "object", "required": ["bundle_id", "action", "actor"], "properties": {"bundle_id": {"type": "string"}, "action": {"type": "string", "enum": ["needs_changes", "approve", "reject", "merge"]}, "actor": {"type": "string"}, "note": {"type": "string"}, "merged_into": {"type": "string"}}}},
    {"name": "promote_curation_candidate", "description": "Promote an approved Draft with a Security receipt, or automatically promote a pending/approved policy, guide, decision, spec, reference, or report through the RB-CUR-006 Gate. Runbook and manual promotion requires the configured knowledge-owner.", "inputSchema": {"type": "object", "required": ["bundle_id", "actor", "security_receipt"], "properties": {"bundle_id": {"type": "string"}, "actor": {"type": "string"}, "security_receipt": {"type": "string"}, "automated": {"type": "boolean", "default": False}}}},
    {"name": "apply_bundle_revision", "description": "Apply a validated Bundle revision using optimistic concurrency. Evidence is read-only and referenced only from the Bundle.", "inputSchema": {"type": "object", "required": ["bundle_id", "expected_revision", "frontmatter", "body", "actor"], "properties": {"bundle_id": {"type": "string"}, "expected_revision": {"type": "integer", "minimum": 1}, "frontmatter": {"type": "object"}, "body": {"type": "string"}, "actor": {"type": "string"}}}},
    {"name": "apply_bundle_reclassification", "description": "Apply an acknowledged, impact-scoped Bundle type/domain/path move with revision protection and audit history.", "inputSchema": {"type": "object", "required": ["bundle_id", "expected_revision", "domain", "bundle_type", "actor", "rationale", "approval_notification_id"], "properties": {"bundle_id": {"type": "string"}, "expected_revision": {"type": "integer", "minimum": 1}, "domain": {"type": "string"}, "bundle_type": {"type": "string"}, "actor": {"type": "string"}, "rationale": {"type": "string", "minLength": 1}, "approval_notification_id": {"type": "string", "minLength": 1}}}},
    {"name": "publish_changes", "description": "Validate and automatically Git commit knowledge changes.", "inputSchema": {"type": "object", "required": ["commit_message"], "properties": {"commit_message": {"type": "string"}}}},
    {"name": "push_committed_changes", "description": "Push the current committed HEAD only when installation remote/branch allowlist enables it.", "inputSchema": {"type": "object", "required": ["commit"], "properties": {"commit": {"type": "string"}}}},
    {"name": "resume_pending_push", "description": "Before starting a new workflow stage, retry the failed processing-actor transition or terminal Push recorded as publication_pending.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "audit_hardcoded_install_values", "description": "Report configured organization, owner, and absolute path values embedded in source or Agent rules.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "curation_backlog_metrics", "description": "Return read-only Evidence-to-Bundle conversion and curation candidate backlog metrics.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "run_configured_curation", "description": "Run the installation-configured external Curator adapter for one Evidence item; disabled adapters return a non-writing needs_review proposal.", "inputSchema": {"type": "object", "required": ["evidence_id"], "properties": {"evidence_id": {"type": "string"}}}},
    {"name": "run_configured_curation_batch", "description": "Run a bounded configured Curator batch and return created, blocked, failed, and needs-review counts without inventing token or cost data.", "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100}}}},
    {"name": "validate_result", "description": "Validate managed Knowledge documents.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "backfill_evidence_links", "description": "Dry-run or apply a validated backfill of Obsidian Evidence file links from durable Evidence URIs.", "inputSchema": {"type": "object", "properties": {"apply": {"type": "boolean", "default": False}}}},
    {"name": "migrate_document_ids", "description": "Dry-run or apply the atomic legacy URI to organization-and-filename ID migration.", "inputSchema": {"type": "object", "properties": {"apply": {"type": "boolean", "default": False}}}},
    {"name": "find_workflow", "description": "Find active executable Runbooks for a user request.", "inputSchema": {"type": "object", "required": ["request"], "properties": {"request": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 20}}}},
    {"name": "prepare_task", "description": "Create a Runtime Task snapshot from an active Runbook's Workflow Definition.", "inputSchema": {"type": "object", "required": ["workflow_id", "request"], "properties": {"workflow_id": {"type": "string"}, "request": {"type": "string"}, "inputs": {"type": "object"}}}},
    {"name": "prepare_runbook_refresh", "description": "Create a Runbook Refresh Task for an expired or explicitly requested review.", "inputSchema": {"type": "object", "required": ["workflow_id", "request", "requested_by"], "properties": {"workflow_id": {"type": "string"}, "request": {"type": "string"}, "requested_by": {"type": "string"}, "reason": {"type": "string", "enum": ["expired", "user_requested", "user_reference", "owner_requested", "source_change", "outcome_signal", "security_or_compliance"]}}}},
    {"name": "submit_runbook_reference", "description": "Submit user-provided Evidence as a candidate for a Runbook Refresh review.", "inputSchema": {"type": "object", "required": ["workflow_id", "evidence_id", "submitted_by", "note"], "properties": {"workflow_id": {"type": "string"}, "evidence_id": {"type": "string"}, "submitted_by": {"type": "string"}, "note": {"type": "string"}}}},
    {"name": "record_reference_assessment", "description": "Record an independently verified assessment of candidate Runbook Evidence.", "inputSchema": {"type": "object", "required": ["task_id", "evidence_id", "authority", "recency", "applicability", "corroboration", "disposition", "rationale", "assessed_by", "verified_by"], "properties": {"task_id": {"type": "string"}, "evidence_id": {"type": "string"}, "authority": {"type": "string", "enum": ["primary", "official_secondary", "internal_experience", "informal"]}, "recency": {"type": "string", "enum": ["newer", "same_period", "older", "unknown"]}, "applicability": {"type": "string", "enum": ["full", "partial", "out_of_scope"]}, "corroboration": {"type": "string", "enum": ["corroborated", "single_source", "conflicting"]}, "disposition": {"type": "string", "enum": ["accept", "partial_accept", "reject", "needs_more_evidence"]}, "rationale": {"type": "string"}, "assessed_by": {"type": "string"}, "verified_by": {"type": "string"}, "conflicts": {"type": "array", "items": {"type": "string"}}}}},
    {"name": "confirm_runbook_revision", "description": "Confirm a validated official Runbook revision before completing Refresh publication.", "inputSchema": {"type": "object", "required": ["task_id", "revision_ref"], "properties": {"task_id": {"type": "string"}, "revision_ref": {"type": "string"}}}},
    {"name": "audit_knowledge", "description": "Run a read-only governance audit over Bundles, Evidence, links, freshness, and open Tasks.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_knowledge_inventory", "description": "List a derived knowledge inventory from Bundle Frontmatter.", "inputSchema": {"type": "object", "properties": {"domain": {"type": "string"}, "document_type": {"type": "string"}, "status": {"type": "string"}, "owner": {"type": "string"}, "freshness_state": {"type": "string", "enum": ["valid", "expired", "unknown"]}}}},
    {"name": "validate_claim_support", "description": "Validate claim-level Evidence support labels before using an Agent answer.", "inputSchema": {"type": "object", "required": ["claims"], "properties": {"claims": {"type": "array", "items": {"type": "object"}}}}},
    {"name": "measure_runbook_effectiveness", "description": "Derive Runbook outcome metrics by knowledge revision.", "inputSchema": {"type": "object", "required": ["workflow_id"], "properties": {"workflow_id": {"type": "string"}}}},
    {"name": "get_task", "description": "Read a runtime task without changing official knowledge.", "inputSchema": {"type": "object", "required": ["task_id"], "properties": {"task_id": {"type": "string"}}}},
    {"name": "update_task_inputs", "description": "Supply missing inputs to an existing runtime Task.", "inputSchema": {"type": "object", "required": ["task_id", "inputs"], "properties": {"task_id": {"type": "string"}, "inputs": {"type": "object"}}}},
    {"name": "record_task_step", "description": "Record ordered Workflow progress. For approval decisions, actor must be an authenticated human identity allowlisted by the Step approvers or Runbook owners; this local API validates the allowlist but does not authenticate the string.", "inputSchema": {"type": "object", "required": ["task_id", "step_id", "status", "result", "actor"], "properties": {"task_id": {"type": "string"}, "step_id": {"type": "string"}, "status": {"type": "string", "enum": ["completed", "failed", "needs_review", "approved", "rejected"]}, "result": {"type": "string"}, "actor": {"type": "string"}}}},
    {"name": "record_refresh_decision", "description": "Record an Evidence-backed update, no-change, or insufficient-evidence Refresh decision.", "inputSchema": {"type": "object", "required": ["task_id", "decision", "rationale", "evidence_ids", "actor"], "properties": {"task_id": {"type": "string"}, "decision": {"type": "string", "enum": ["update_required", "no_change", "insufficient_evidence"]}, "rationale": {"type": "string"}, "evidence_ids": {"type": "array", "minItems": 1, "items": {"type": "string"}}, "actor": {"type": "string"}}}},
    {"name": "record_outcome", "description": "Record a terminal task outcome as a pending Inbox item for human review, Evidence conversion, and curation.", "inputSchema": {"type": "object", "required": ["task_id", "status", "summary"], "properties": {"task_id": {"type": "string"}, "status": {"type": "string", "enum": ["completed", "failed", "needs_review"]}, "summary": {"type": "string"}, "feedback": {"type": "string"}, "learnings": {"type": "array", "items": {"type": "string"}}, "artifacts": {"type": "array", "items": {"type": "object"}}, "decisions": {"type": "array", "items": {"type": "object"}}, "action_items": {"type": "array", "items": {"type": "object"}}, "open_questions": {"type": "array", "items": {"type": "object"}}}}},
]

READ_ONLY_TOOLS = {
    "search_knowledge", "read_bundle", "prepare_context", "propose_update", "propose_bundle_reclassification", "propose_pending", "inspect_inbox", "list_inbox_review_queue", "list_inbox_disposals", "list_curation_candidates", "list_pending_promotions", "list_curation_reviews", "list_curation_queue",
    "validate_result", "find_workflow", "audit_knowledge", "list_knowledge_inventory", "audit_hardcoded_install_values", "curation_backlog_metrics",
    "validate_claim_support", "measure_runbook_effectiveness", "get_task",
}


def available_tools(access_mode: Optional[str] = None) -> list[Dict[str, Any]]:
    """Expose mutation tools only in an explicitly configured local operator process."""
    mode = access_mode or os.environ.get("KNOWLEDGE_MCP_MODE", "read_only")
    if mode not in {"read_only", "operator"}:
        mode = "read_only"
    return TOOLS if mode == "operator" else [tool for tool in TOOLS if tool["name"] in READ_ONLY_TOOLS]


def handle_request(
    request: Dict[str, Any], service: KnowledgeService, access_mode: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """Handle one JSON-RPC message; notifications deliberately return no response."""
    method = request.get("method")
    request_id = request.get("id")
    if method == "notifications/initialized":
        return None
    if method == "initialize":
        organization_id = load_settings(service.knowledge_root.parent).organization_id
        result: Dict[str, Any] = {"protocolVersion": request.get("params", {}).get("protocolVersion", "2024-11-05"), "capabilities": {"tools": {}}, "serverInfo": {"name": f"{organization_id}-knowledge", "version": "0.1.0"}}
    elif method == "tools/list":
        result = {"tools": available_tools(access_mode)}
    elif method == "tools/call":
        params = request.get("params", {})
        name, arguments = params.get("name"), params.get("arguments", {})
        try:
            allowed = {tool["name"] for tool in available_tools(access_mode)}
            if name not in allowed:
                raise ValueError(f"tool is not available in the current MCP access mode: {name}")
            if name == "search_knowledge": content = service.search_knowledge(arguments["query"], arguments.get("filters"))
            elif name == "read_bundle": content = service.read_bundle(arguments["bundle_id"])
            elif name == "prepare_context": content = service.prepare_context(arguments["task_description"], arguments.get("bundle_ids"))
            elif name == "propose_update": content = service.propose_update(arguments["evidence_id"])
            elif name == "propose_pending": content = service.propose_pending(arguments.get("limit", 100))
            elif name == "backfill_evidence_links": content = service.backfill_evidence_links(apply=arguments.get("apply", False))
            elif name == "migrate_document_ids": content = service.migrate_document_ids(apply=arguments.get("apply", False))
            elif name == "capture_conversation": content = service.capture_conversation(
                arguments["content"], arguments["provider"],
                title=arguments["title"], why_collected=arguments["why_collected"],
                intended_use=arguments["intended_use"],
                idempotency_key=arguments["idempotency_key"],
                thread_ref=arguments.get("thread_ref"),
                turn_from=arguments.get("turn_from"), turn_to=arguments.get("turn_to"),
                artifacts=arguments.get("artifacts"),
            )
            elif name == "capture_document": content = service.capture_document(
                arguments["content"], arguments["provider"],
                title=arguments["title"], why_collected=arguments["why_collected"],
                intended_use=arguments["intended_use"], idempotency_key=arguments["idempotency_key"],
                source_url=arguments.get("source_url"), source_locator=arguments.get("source_locator"),
                captured_from=arguments.get("captured_from", "sync"),
            )
            elif name == "capture_file": content = service.capture_file(
                base64.b64decode(arguments["payload_base64"], validate=True),
                arguments["original_filename"], arguments["provider"],
                title=arguments["title"], why_collected=arguments["why_collected"],
                intended_use=arguments["intended_use"], idempotency_key=arguments["idempotency_key"],
                source_url=arguments.get("source_url"), source_locator=arguments.get("source_locator"),
                captured_from=arguments.get("captured_from", "upload"),
            )
            elif name == "inspect_inbox": content = service.inspect_inbox(arguments.get("limit", 100))
            elif name == "list_inbox_review_queue": content = service.list_inbox_review_queue()
            elif name == "quarantine_inbox_item": content = service.quarantine_inbox_item(
                arguments["intake_id"], classifier=arguments["classifier"],
                rule_version=arguments["rule_version"], reason=arguments["reason"],
            )
            elif name == "list_inbox_disposals": content = service.list_inbox_disposals()
            elif name == "decide_inbox_disposal": content = service.decide_inbox_disposal(
                arguments["intake_id"], decision=arguments["decision"], actor=arguments["actor"],
            )
            elif name == "record_inbox_pii_scan": content = service.record_inbox_pii_scan(
                arguments["intake_id"], scanner=arguments["scanner"],
                scanner_version=arguments["scanner_version"], result=arguments["result"],
                reviewed_by=arguments["reviewed_by"], receipt=arguments["receipt"],
                scanned_at=arguments.get("scanned_at"),
            )
            elif name == "review_data_protection": content = service.review_data_protection(
                arguments["intake_id"], arguments["actor"], context=arguments["context"],
                checks=arguments["checks"], rationale=arguments["rationale"],
                findings=arguments.get("findings"),
            )
            elif name == "request_inbox_sensitivity_decision": content = service.request_inbox_sensitivity_decision(
                arguments["intake_id"], arguments["actor"], question=arguments["question"],
                missing_procedure=arguments["missing_procedure"], safe_next_action=arguments["safe_next_action"],
                facts=arguments["facts"], hypotheses=arguments["hypotheses"],
                reopen_reason=arguments.get("reopen_reason"),
            )
            elif name == "accept_inbox": content = service.accept_inbox(arguments["intake_id"], arguments["actor"])
            elif name == "accept_ready_inbox": content = service.accept_ready_inbox(arguments["actor"], arguments.get("limit", 100))
            elif name == "reconcile_inbox": content = service.reconcile_inbox(arguments["actor"], arguments.get("limit", 100))
            elif name == "reconcile_curation": content = service.reconcile_curation(arguments.get("limit", 100))
            elif name == "ingest_accepted": content = service.ingest_accepted(arguments.get("limit", 100))
            elif name == "create_draft_bundle": content = service.create_draft_bundle(
                domain=arguments["domain"], slug=arguments["slug"],
                title=arguments["title"], bundle_type=arguments["bundle_type"],
                summary=arguments["summary"], evidence_id=arguments["evidence_id"],
                body=arguments["body"], actor=arguments["actor"], tags=arguments["tags"],
            )
            elif name == "propose_bundle_reclassification": content = service.propose_bundle_reclassification(
                arguments["bundle_id"], domain=arguments["domain"], bundle_type=arguments["bundle_type"],
            )
            elif name == "list_curation_candidates": content = service.list_curation_candidates()
            elif name == "list_pending_promotions": content = service.list_pending_promotions()
            elif name == "list_curation_reviews": content = service.list_curation_reviews(include_resolved=arguments.get("include_resolved", False))
            elif name == "list_curation_queue": content = service.list_curation_queue(include_resolved=arguments.get("include_resolved", False))
            elif name == "refresh_curation_queue": content = service.refresh_curation_queue()
            elif name == "decide_curation_review": content = service.decide_curation_review(
                arguments["review_id"], action=arguments["action"], actor=arguments["actor"], note=arguments.get("note", ""),
            )
            elif name == "apply_approved_curation_update": content = service.apply_approved_curation_update(
                arguments["review_id"], actor=arguments["actor"],
            )
            elif name == "submit_curation_output": content = service.submit_curation_output(arguments["evidence_id"], arguments["output"], generated_by=arguments["generated_by"], curation_receipt=arguments["curation_receipt"])
            elif name == "create_curation_review": content = service.create_curation_review(arguments["evidence_id"], arguments["output"], generated_by=arguments["generated_by"], curation_receipt=arguments["curation_receipt"])
            elif name == "review_curation_candidate": content = service.review_curation_candidate(
                arguments["bundle_id"], action=arguments["action"], actor=arguments["actor"],
                note=arguments.get("note", ""), merged_into=arguments.get("merged_into"),
            )
            elif name == "promote_curation_candidate": content = service.promote_curation_candidate(
                arguments["bundle_id"], actor=arguments["actor"], security_receipt=arguments["security_receipt"],
                automated=bool(arguments.get("automated", False)),
            )
            elif name == "apply_bundle_revision": content = service.apply_bundle_revision(
                arguments["bundle_id"], expected_revision=arguments["expected_revision"],
                frontmatter=arguments["frontmatter"], body=arguments["body"],
                actor=arguments["actor"],
            )
            elif name == "apply_bundle_reclassification": content = service.apply_bundle_reclassification(
                arguments["bundle_id"], expected_revision=arguments["expected_revision"],
                domain=arguments["domain"], bundle_type=arguments["bundle_type"],
                actor=arguments["actor"], rationale=arguments["rationale"],
                approval_notification_id=arguments["approval_notification_id"],
            )
            elif name == "publish_changes": content = service.publish_changes(arguments["commit_message"])
            elif name == "push_committed_changes": content = service.push_committed_changes(arguments["commit"])
            elif name == "resume_pending_push": content = service.resume_pending_push()
            elif name == "audit_hardcoded_install_values": content = service.audit_hardcoded_install_values()
            elif name == "curation_backlog_metrics": content = service.curation_backlog_metrics()
            elif name == "run_configured_curation": content = service.run_configured_curation(arguments["evidence_id"])
            elif name == "run_configured_curation_batch": content = service.run_configured_curation_batch(arguments.get("limit", 100))
            elif name == "validate_result": content = service.validate_result()
            elif name == "find_workflow": content = service.find_workflow(arguments["request"], arguments.get("limit", 5))
            elif name == "prepare_task": content = service.prepare_task(arguments["workflow_id"], arguments["request"], arguments.get("inputs"))
            elif name == "prepare_runbook_refresh": content = service.prepare_runbook_refresh(
                arguments["workflow_id"],
                arguments["request"],
                requested_by=arguments["requested_by"],
                reason=arguments.get("reason", "user_requested"),
            )
            elif name == "submit_runbook_reference": content = service.submit_runbook_reference(
                arguments["workflow_id"],
                arguments["evidence_id"],
                submitted_by=arguments["submitted_by"],
                note=arguments["note"],
            )
            elif name == "record_reference_assessment": content = service.record_reference_assessment(
                arguments["task_id"], evidence_id=arguments["evidence_id"],
                authority=arguments["authority"], recency=arguments["recency"],
                applicability=arguments["applicability"], corroboration=arguments["corroboration"],
                disposition=arguments["disposition"], rationale=arguments["rationale"],
                assessed_by=arguments["assessed_by"], verified_by=arguments["verified_by"],
                conflicts=arguments.get("conflicts"),
            )
            elif name == "confirm_runbook_revision": content = service.confirm_runbook_revision(
                arguments["task_id"], revision_ref=arguments["revision_ref"]
            )
            elif name == "audit_knowledge": content = service.audit_knowledge()
            elif name == "list_knowledge_inventory": content = service.list_knowledge_inventory(
                domain=arguments.get("domain"), document_type=arguments.get("document_type"),
                status=arguments.get("status"), owner=arguments.get("owner"),
                freshness_state=arguments.get("freshness_state"),
            )
            elif name == "validate_claim_support": content = service.validate_claim_support(arguments["claims"])
            elif name == "measure_runbook_effectiveness": content = service.measure_runbook_effectiveness(arguments["workflow_id"])
            elif name == "get_task": content = service.get_task(arguments["task_id"])
            elif name == "update_task_inputs": content = service.update_task_inputs(arguments["task_id"], arguments["inputs"])
            elif name == "record_task_step": content = service.record_task_step(
                arguments["task_id"],
                arguments["step_id"],
                status=arguments["status"],
                result=arguments["result"],
                actor=arguments["actor"],
            )
            elif name == "record_refresh_decision": content = service.record_refresh_decision(
                arguments["task_id"],
                decision=arguments["decision"],
                rationale=arguments["rationale"],
                evidence_ids=arguments["evidence_ids"],
                actor=arguments["actor"],
            )
            elif name == "record_outcome": content = service.record_outcome(
                arguments["task_id"],
                status=arguments["status"],
                summary=arguments["summary"],
                feedback=arguments.get("feedback", ""),
                learnings=arguments.get("learnings"),
                artifacts=arguments.get("artifacts"),
                decisions=arguments.get("decisions"),
                action_items=arguments.get("action_items"),
                open_questions=arguments.get("open_questions"),
            )
            else: raise ValueError(f"unknown tool: {name}")
            result = {"content": [{"type": "text", "text": json.dumps(content, ensure_ascii=False)}]}
        except (KeyError, OSError, PublishError, TypeError, ValueError) as error:
            result = {"content": [{"type": "text", "text": str(error)}], "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def main() -> int:
    service = KnowledgeService(project_root() / "knowledge")
    for line in sys.stdin:
        try:
            response = handle_request(json.loads(line), service)
        except json.JSONDecodeError as error:
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(error)}}
        if response is not None:
            print(json.dumps(response, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
