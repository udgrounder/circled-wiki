"""Non-destructive installer and upgrader for a Circled Wiki folder."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from circled_wiki.config.settings import (
    DEFAULT_OPERATOR_AGENT,
    DEFAULT_ORGANIZATION_ID,
    DEFAULT_ORGANIZATION_NAME,
    load_settings,
    render_settings,
)
from circled_wiki.config.data_protection import (
    POLICY_PATH,
    load_data_protection_policy,
    render_data_protection_policy,
)
from circled_wiki.config.curation_taxonomy import (
    TAXONOMY_PATH, load_curation_taxonomy, render_curation_taxonomy,
)


CONTROL_PLANE = ".circled-wiki"
MANIFEST_PATH = f"{CONTROL_PLANE}/manifest.json"
BACKUP_ROOT = ".circled-wiki-backups"
AGENT_ENTRYPOINT_PATH = "AGENTS.md"
CLAUDE_ENTRYPOINT_PATH = "CLAUDE.md"
HERMES_ENTRYPOINT_PATH = "HERMES.md"
GITIGNORE_PATH = ".gitignore"
GITIGNORE_TEMPLATE_PATH = f"{CONTROL_PLANE}/templates/.gitignore"
KNOWLEDGE_README_TEMPLATE_PATH = f"{CONTROL_PLANE}/templates/knowledge/README.md"
RUNTIME_ASSET_PREFIX = f"{CONTROL_PLANE}/runtime/circled_wiki/"
OPERATING_RULES_REFERENCE = f"{CONTROL_PLANE}/OPERATING_RULES.md"
AGENT_ROUTER_REFERENCE = f"{CONTROL_PLANE}/AGENT_ROUTER.md"
RUNTIME_PROFILE_ALLOWLIST = (
    "contracts/README.md",
    "contracts/index.yaml",
    "contracts/inbox.yaml",
    "contracts/curation.yaml",
    "README.md",
    "bundle-rebuilding.md",
    "collection-handoff.md",
    "curation-taxonomy.md",
    "evidence-ingest.md",
    "inbox-capture.md",
    "inbox-disposition.md",
    "inbox-inspection.md",
    "inbox-sensitivity-review.md",
    "knowledge-curation.md",
    "knowledge-query.md",
    "publication.md",
    "runtime-upgrade-verification.md",
    "system-observation.md",
    "workflow-execution.md",
)
PRODUCT_PROFILE_NAMES = ("repository-engineering.md", "bootstrap-circled-wiki.md")
LEGACY_PRODUCT_PROFILE_NAMES = (
    "repository-engineering.md",
    "bootstrap-knowledge-os.md",
)
LEGACY_ASSET_PREFIXES = (f"{CONTROL_PLANE}/runtime/knowledge_os/",)
LEGACY_ASSET_PATHS = (
    f"{CONTROL_PLANE}/bin/knowledge-os.py",
    f"{CONTROL_PLANE}/issues/README.md",
    f"{RUNTIME_ASSET_PREFIX}core/preflight.py",
    f"{RUNTIME_ASSET_PREFIX}config/collection_handoff.py",
    f"{CONTROL_PLANE}/schemas/collection-handoff.schema.v1.json",
    f"{CONTROL_PLANE}/templates/collection-handoff.yaml",
    *(f"{CONTROL_PLANE}/agent-rules/{name}" for name in LEGACY_PRODUCT_PROFILE_NAMES),
)
KNOWN_LEGACY_ASSET_CHECKSUMS = {
    # The former Runtime package metadata was shipped without a final newline.
    # It is an identified product artifact, not an installation-local override.
    f"{CONTROL_PLANE}/runtime/pyproject.toml": {
        "sha256:bdf11c7658c6f6e1b33eaaf50b0f2c72f3c587c648603c3b14a0b739ab4c0a76",
    },
    # These reviewed variants introduced the Commit/Push policy now included
    # in the product. Only these exact predecessors can upgrade automatically.
    f"{CONTROL_PLANE}/agent-rules/knowledge-curation.md": {
        "sha256:043c65100e3837f9bf3a49b48dc03630ff1ffb6b60bf772e6b62dafcda450a2d",
    },
    f"{CONTROL_PLANE}/AUTONOMOUS_AGENT_STARTUP.md": {
        "sha256:381f644f77f97edf10214be8efa251472f94034f83226cb7eb5cd093fb3a6e2b",
    },
}
MANAGED_DIRECTORIES = (
    f"{CONTROL_PLANE}/agent-rules", f"{CONTROL_PLANE}/templates", f"{CONTROL_PLANE}/policies",
    f"{CONTROL_PLANE}/contracts", f"{CONTROL_PLANE}/schemas", f"{CONTROL_PLANE}/bin", f"{CONTROL_PLANE}/runtime",
    f"{CONTROL_PLANE}/proposals", f"{CONTROL_PLANE}/history",
)
GITIGNORE_BEGIN = "# BEGIN circled-wiki:generated-artifacts"
GITIGNORE_END = "# END circled-wiki:generated-artifacts"
LEGACY_GITIGNORE_MARKER = "# circled-wiki:generated-artifacts"
RUNTIME_DEPENDENCIES = (
    ("PyYAML>=6.0", "yaml"),
    ("jsonschema>=4.18,<5", "jsonschema"),
)


def _runtime_dependency_report(runtime_python: Optional[str] = None) -> Dict[str, object]:
    """Check the interpreter the installed launcher will use before mutation.

    The installer itself can be invoked from a source checkout with a temporary
    ``PYTHONPATH``.  That does not prove the target's normal ``python3`` can
    import Runtime dependencies, so the probe intentionally removes it.
    """
    executable = runtime_python or shutil.which("python3") or sys.executable
    modules = [module for _, module in RUNTIME_DEPENDENCIES]
    probe = (
        "import importlib.util, json; "
        f"print(json.dumps({{name: importlib.util.find_spec(name) is not None for name in {modules!r}}}))"
    )
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    try:
        result = subprocess.run(
            [executable, "-c", probe],
            capture_output=True,
            check=False,
            env=environment,
            text=True,
        )
        available = json.loads(result.stdout) if result.returncode == 0 else {}
    except (OSError, ValueError, json.JSONDecodeError):
        available = {}
    missing = [requirement for requirement, module in RUNTIME_DEPENDENCIES if not available.get(module)]
    return {
        "python": executable,
        "requirements": [requirement for requirement, _ in RUNTIME_DEPENDENCIES],
        "missing": missing,
        "status": "ready" if not missing else "missing",
    }


def _load_knowledge_readme_template(source_root: Path) -> str:
    """Load the first-install Knowledge README from a managed template."""
    path = source_root / KNOWLEDGE_README_TEMPLATE_PATH
    if not path.is_file():
        raise ValueError(
            f"Circled Wiki Knowledge README template is missing: {KNOWLEDGE_README_TEMPLATE_PATH}"
        )
    return path.read_text(encoding="utf-8")


def _checksum(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def _release_id(assets: Dict[str, str]) -> str:
    """Return a stable version identifier for the installed managed assets."""
    digest = hashlib.sha256()
    for path, checksum in sorted(assets.items()):
        digest.update(path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(checksum.encode("utf-8"))
        digest.update(b"\0")
    return f"v1-{digest.hexdigest()[:12]}"


def _release_history_payload(release: str, assets: Dict[str, str], profiles: List[str], router: Optional[str]) -> Dict[str, object]:
    return {"schema_version": 1, "os_release": release, "assets": assets,
            "runtime_profiles": profiles, "router_checksum": router,
            "pending_proposals": []}


def _agent_entrypoint_reference_block() -> str:
    """Return an append-only, reference-only block for an existing agent file."""
    return """<!-- circled-wiki:agent-bootstrap -->

Refer to `.circled-wiki/AGENT_BOOTSTRAP.md`, `.circled-wiki/AGENT_ROUTER.md`,
and `.circled-wiki/OPERATING_RULES.md`.
"""


def _agent_entrypoint_content() -> str:
    """Return the root shim that makes the OS visible to coding agents."""
    return "# Circled Wiki Agent Entry Point\n\n" + _agent_entrypoint_reference_block()


def _agent_entrypoint_action(path: Path) -> str:
    if not path.exists():
        return "create"
    content = path.read_text(encoding="utf-8")
    if content.startswith("# Circled Wiki Agent Entry Point\n\nThis project uses Circled Wiki."):
        return "replace_legacy_generated_entrypoint"
    if AGENT_ROUTER_REFERENCE in content:
        return "preserve_existing"
    return "append_operating_reference"


def _claude_entrypoint_reference_block() -> str:
    """Return an append-only, reference-only block for Claude."""
    return """<!-- circled-wiki:claude-bootstrap -->

Refer to `.circled-wiki/AGENT_BOOTSTRAP.md`, `.circled-wiki/AGENT_ROUTER.md`,
and `.circled-wiki/OPERATING_RULES.md`.
"""


def _claude_entrypoint_content() -> str:
    return "# Circled Wiki Claude Entry Point\n\n" + _claude_entrypoint_reference_block()


def _claude_entrypoint_action(path: Path) -> str:
    if not path.exists():
        return "create"
    content = path.read_text(encoding="utf-8")
    if AGENT_ROUTER_REFERENCE in content:
        return "preserve_existing"
    return "append_operating_reference"


def _hermes_entrypoint_reference_block() -> str:
    """Return the reference-only block for an autonomous Hermes process."""
    return """<!-- circled-wiki:hermes-bootstrap -->

On startup, read `.circled-wiki/AUTONOMOUS_AGENT_STARTUP.md`,
`.circled-wiki/AGENT_BOOTSTRAP.md`, `.circled-wiki/AGENT_ROUTER.md`,
and `.circled-wiki/OPERATING_RULES.md`.
"""


def _hermes_entrypoint_content() -> str:
    return "# Circled Wiki Hermes Entry Point\n\n" + _hermes_entrypoint_reference_block()


def _hermes_entrypoint_action(path: Path) -> str:
    if not path.exists():
        return "create"
    content = path.read_text(encoding="utf-8")
    if (
        f"{CONTROL_PLANE}/AUTONOMOUS_AGENT_STARTUP.md" in content
        and AGENT_ROUTER_REFERENCE in content
    ):
        return "preserve_existing"
    return "append_operating_reference"


def _load_gitignore_template(source_root: Path) -> tuple[str, List[str]]:
    template = source_root / GITIGNORE_TEMPLATE_PATH
    if not template.is_file():
        raise ValueError(f"Circled Wiki Git ignore template is missing: {GITIGNORE_TEMPLATE_PATH}")
    content = template.read_text(encoding="utf-8")
    region = _gitignore_region(content)
    if content.strip() != region:
        raise ValueError("Circled Wiki Git ignore template must contain only the managed region")
    block = region + "\n"
    patterns = [
        line
        for line in region.splitlines()
        if line and not line.startswith("#")
    ]
    if not patterns:
        raise ValueError("Circled Wiki Git ignore template must contain at least one pattern")
    return block, patterns


def _gitignore_action(path: Path, desired_block: str) -> str:
    if not path.exists():
        return "create"
    content = path.read_text(encoding="utf-8")
    if GITIGNORE_BEGIN in content or GITIGNORE_END in content:
        current = _gitignore_region(content)
        return "preserve_existing" if current == desired_block.rstrip("\n") else "replace_generated_artifacts"
    if LEGACY_GITIGNORE_MARKER in content:
        return "migrate_legacy_generated_artifacts"
    return "append_generated_artifacts"


def _gitignore_region(content: str) -> str:
    if content.count(GITIGNORE_BEGIN) != 1 or content.count(GITIGNORE_END) != 1:
        raise ValueError(".gitignore Circled Wiki managed region markers are incomplete or duplicated")
    start = content.index(GITIGNORE_BEGIN)
    end = content.index(GITIGNORE_END, start) + len(GITIGNORE_END)
    return content[start:end]


def _gitignore_missing_patterns(path: Path, desired_patterns: List[str]) -> List[str]:
    if not path.is_file():
        return list(desired_patterns)
    content = path.read_text(encoding="utf-8")
    if GITIGNORE_BEGIN in content or GITIGNORE_END in content:
        current_lines = set(_gitignore_region(content).splitlines())
    elif LEGACY_GITIGNORE_MARKER in content:
        current_lines = set(_legacy_gitignore_region(content).splitlines())
    else:
        current_lines = set()
    return [pattern for pattern in desired_patterns if pattern not in current_lines]


def _legacy_gitignore_region(content: str) -> str:
    start = content.index(LEGACY_GITIGNORE_MARKER)
    remainder = content[start:]
    end = remainder.find("\n\n")
    return remainder if end == -1 else remainder[:end]


def _render_gitignore(content: str, desired_block: str) -> str:
    if GITIGNORE_BEGIN in content or GITIGNORE_END in content:
        current = _gitignore_region(content)
        return content.replace(current, desired_block.rstrip("\n"), 1)
    if LEGACY_GITIGNORE_MARKER in content:
        current = _legacy_gitignore_region(content)
        return content.replace(current, desired_block.rstrip("\n"), 1)
    prefix = content
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    if prefix and not prefix.endswith("\n\n"):
        prefix += "\n"
    return prefix + desired_block


def _backup_operating_system(target: Path, release: str, control_plane: Path) -> Path:
    """Copy the complete control plane before any upgrade mutation."""
    backup_root = target / BACKUP_ROOT
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    stem = f"{release}-{timestamp}"
    destination = backup_root / stem
    suffix = 2
    while destination.exists():
        destination = backup_root / f"{stem}-{suffix}"
        suffix += 1
    backup_root.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copytree(control_plane, destination, symlinks=True)
    except OSError as error:
        raise RuntimeError(
            "Circled Wiki backup failed; upgrade was stopped before modifying the existing OS"
        ) from error
    return destination


def rollback_control_plane(target: Path, backup_ref: str) -> Dict[str, object]:
    """Restore one reviewed Control Plane backup without touching user-owned planes."""
    target = target.expanduser().resolve()
    backup_root = (target / BACKUP_ROOT).resolve()
    backup = (target / backup_ref).resolve()
    if backup_root not in backup.parents or not backup.is_dir():
        raise ValueError("backup_ref must identify a Control Plane backup below .circled-wiki-backups")
    control_root = target / CONTROL_PLANE
    if not control_root.is_dir():
        raise ValueError("current .circled-wiki Control Plane is missing")
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    displaced = backup_root / f"rollback-displaced-{timestamp}"
    suffix = 2
    while displaced.exists():
        displaced = backup_root / f"rollback-displaced-{timestamp}-{suffix}"
        suffix += 1
    control_root.rename(displaced)
    try:
        shutil.copytree(backup, control_root, symlinks=True)
    except OSError as error:
        if control_root.exists():
            shutil.rmtree(control_root)
        displaced.rename(control_root)
        raise RuntimeError(
            "Control Plane rollback failed; the pre-rollback Control Plane was restored"
        ) from error
    restored_manifest = _load_manifest(target)
    return {
        "target": str(target),
        "restored_backup": backup.as_posix(),
        "displaced_control_plane": displaced.as_posix(),
        "os_release": restored_manifest.get("os_release"),
        "knowledge_action": "preserve",
        "workspace_action": "preserve",
    }


def initialize_operational_workspace(
    target: Path, *, apply: bool = False
) -> Dict[str, object]:
    """Plan or explicitly create only the user-owned Working Plane root."""
    target = target.expanduser().resolve()
    manifest = target / MANIFEST_PATH
    if not manifest.is_file():
        raise ValueError("operational workspace initialization requires a Circled Wiki install")
    workspace = target / "workspace"
    action = "preserve_existing" if workspace.exists() else "create_empty_root"
    if apply and action == "create_empty_root":
        workspace.mkdir(parents=True)
    return {
        "target": str(target),
        "applied": apply,
        "workspace_action": action,
        "path": workspace.as_posix(),
    }


def _source_assets(source_root: Path) -> Dict[str, bytes]:
    """Return portable operating assets; never package user Bundle or Evidence data."""
    operating_rules = source_root / "OPERATING_RULES.md"
    if not operating_rules.is_file():
        operating_rules = source_root / CONTROL_PLANE / "OPERATING_RULES.md"
    assets: Dict[str, bytes] = {
        f"{CONTROL_PLANE}/OPERATING_RULES.md": operating_rules.read_bytes(),
    }
    runtime_profiles = (
        source_root / "agent-rules"
        if (source_root / "agent-rules").is_dir()
        else source_root / CONTROL_PLANE / "agent-rules"
    )
    for filename in RUNTIME_PROFILE_ALLOWLIST:
        source = runtime_profiles / filename
        if source.is_file():
            assets[f"{CONTROL_PLANE}/agent-rules/{filename}"] = source.read_bytes()
    for directory, destination in (
        (source_root / CONTROL_PLANE / "templates", f"{CONTROL_PLANE}/templates"),
        (source_root / CONTROL_PLANE / "policies", f"{CONTROL_PLANE}/policies"),
        (source_root / CONTROL_PLANE / "contracts", f"{CONTROL_PLANE}/contracts"),
        (source_root / CONTROL_PLANE / "schemas", f"{CONTROL_PLANE}/schemas"),
        (source_root / CONTROL_PLANE / "bin", f"{CONTROL_PLANE}/bin"),
    ):
        for source in sorted(directory.rglob("*")):
            if source.is_file() and source.name != ".DS_Store":
                assets[f"{destination}/{source.relative_to(directory).as_posix()}"] = source.read_bytes()
    agent_guide = source_root / CONTROL_PLANE / "AGENT_BOOTSTRAP.md"
    if agent_guide.is_file():
        assets[f"{CONTROL_PLANE}/AGENT_BOOTSTRAP.md"] = agent_guide.read_bytes()
    for filename in ("AGENT_ROUTER.md", "AUTONOMOUS_AGENT_STARTUP.md", "GRAPHIFY.md"):
        source = source_root / CONTROL_PLANE / filename
        if source.is_file():
            assets[f"{CONTROL_PLANE}/{filename}"] = source.read_bytes()
    runtime_source = source_root / "src" / "circled_wiki" / "runtime"
    if not runtime_source.is_dir():
        runtime_source = source_root / CONTROL_PLANE / "runtime" / "circled_wiki"
    if not runtime_source.is_dir():
        raise ValueError("deployable Circled Wiki Runtime source is missing")
    for source in sorted(runtime_source.rglob("*.py")):
        assets[
            f"{CONTROL_PLANE}/runtime/circled_wiki/"
            + source.relative_to(runtime_source).as_posix()
        ] = source.read_bytes()
    runtime_metadata = source_root / CONTROL_PLANE / "runtime" / "pyproject.toml"
    if not runtime_metadata.is_file():
        raise ValueError("deployable Circled Wiki Runtime metadata is missing")
    assets[f"{CONTROL_PLANE}/runtime/pyproject.toml"] = runtime_metadata.read_bytes()
    return assets


def _load_manifest(target: Path) -> Dict[str, object]:
    path = target / MANIFEST_PATH
    if not path.exists():
        return {"schema_version": 1, "assets": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError("Circled Wiki manifest is invalid; repair it before upgrading") from error
    if payload.get("schema_version") != 1 or not isinstance(payload.get("assets"), dict):
        raise ValueError("Circled Wiki manifest schema is unsupported")
    return payload


def bootstrap_circled_wiki(
    target: Path,
    source_root: Path,
    *,
    apply: bool = False,
    organization_id: str = DEFAULT_ORGANIZATION_ID,
    organization_name: str = DEFAULT_ORGANIZATION_NAME,
    operator_agent: str = DEFAULT_OPERATOR_AGENT,
    graphify_enabled: bool = False,
    runtime_python: Optional[str] = None,
) -> Dict[str, object]:
    """Plan or safely apply OS assets at a user-designated project root.

    Upgrades only write below ``.circled-wiki``. The ``knowledge`` data plane and
    user-owned ``workspace`` working plane are never inventoried, moved, modified,
    backed up, or registered as OS-managed assets.
    """
    target, source_root = target.expanduser().resolve(), source_root.resolve()
    if target == source_root or target == source_root / "knowledge" or target in source_root.parents:
        raise ValueError("bootstrap target must be a separate project root outside the source project")
    runtime_dependencies = _runtime_dependency_report(runtime_python)
    if apply and runtime_dependencies["status"] != "ready":
        missing = ", ".join(runtime_dependencies["missing"])
        raise ValueError(
            "runtime dependencies are missing before apply: " + missing
            + "; install them for the target runtime and run the dry-run again"
        )
    control_root = target / CONTROL_PLANE
    manifest_exists = (target / MANIFEST_PATH).exists()
    agent_entrypoint = target / AGENT_ENTRYPOINT_PATH
    agent_entrypoint_action = _agent_entrypoint_action(agent_entrypoint)
    claude_entrypoint = target / CLAUDE_ENTRYPOINT_PATH
    claude_entrypoint_action = _claude_entrypoint_action(claude_entrypoint)
    hermes_entrypoint = target / HERMES_ENTRYPOINT_PATH
    hermes_entrypoint_action = _hermes_entrypoint_action(hermes_entrypoint)
    gitignore = target / GITIGNORE_PATH
    gitignore_block, gitignore_patterns = _load_gitignore_template(source_root)
    gitignore_action = _gitignore_action(gitignore, gitignore_block)
    gitignore_missing_patterns = _gitignore_missing_patterns(gitignore, gitignore_patterns)
    config_path = target / CONTROL_PLANE / "config.yaml"
    configuration_action = "preserve_existing" if config_path.exists() else "create"
    data_protection_path = target / POLICY_PATH
    data_protection_action = "preserve_existing" if data_protection_path.exists() else "create"
    data_protection = render_data_protection_policy(source_root).encode("utf-8")
    taxonomy_path = target / TAXONOMY_PATH
    taxonomy_action = "preserve_existing" if taxonomy_path.exists() else "create"
    taxonomy = render_curation_taxonomy(source_root).encode("utf-8")
    if taxonomy_action == "preserve_existing":
        load_curation_taxonomy(target)
    configured_data_protection = (
        load_data_protection_policy(target)
        if data_protection_action == "preserve_existing" else None
    )
    configuration = render_settings(
        organization_id=organization_id,
        organization_name=organization_name,
        operator_agent=operator_agent,
        graphify_enabled=graphify_enabled,
    ).encode("utf-8")
    configured = load_settings(target) if configuration_action == "preserve_existing" else None
    configuration_report = {
        "organization_id": configured.organization_id if configured else organization_id,
        "organization_name": configured.organization_name if configured else organization_name,
        "operator_agent": configured.operator_agent if configured else operator_agent,
        "graphify_enabled": configured.graphify.enabled if configured else graphify_enabled,
        "data_protection_policy_ref": (
            configured_data_protection.policy_ref if configured_data_protection else "inbox-sensitivity/v1"
        ),
    }
    os_root = target / CONTROL_PLANE
    os_exists = os_root.is_dir() and any(os_root.iterdir())
    knowledge_exists = (target / "knowledge").exists()
    knowledge_action = (
        "preserve" if manifest_exists or knowledge_exists else "create_empty_scaffold"
    )
    create_knowledge_readme = knowledge_action == "create_empty_scaffold"
    knowledge_readme = (
        _load_knowledge_readme_template(source_root) if create_knowledge_readme else None
    )
    workspace_exists = (target / "workspace").exists()
    workspace_action = (
        "preserve"
        if manifest_exists or workspace_exists
        else "create_empty_root"
    )
    manifest = _load_manifest(target)
    previous = manifest["assets"]
    if not isinstance(previous, dict):
        raise ValueError("Circled Wiki manifest assets are invalid")
    actions: List[Dict[str, str]] = []
    if create_knowledge_readme:
        actions.append({"path": "knowledge/README.md", "action": "create"})
    actions.append({"path": POLICY_PATH, "action": data_protection_action})
    actions.append({"path": TAXONOMY_PATH, "action": taxonomy_action})
    pending_proposals: List[Dict[str, str]] = []
    upgrade_issues: List[Dict[str, str]] = []
    next_assets: Dict[str, str] = dict(previous)
    assets = _source_assets(source_root)
    writes: List[tuple[Path, bytes]] = []
    removals: List[Path] = []
    for relative, content in assets.items():
        destination = target / relative
        desired = _checksum(content)
        current = _checksum(destination.read_bytes()) if destination.is_file() else None
        recorded = previous.get(relative)
        if current is None:
            action = "create"; next_assets[relative] = desired
        elif current == desired and recorded == desired:
            action = "unchanged"; next_assets[relative] = desired
        elif current == desired:
            # The installed content already matches the current release. Adopt
            # its checksum even when an older manifest recorded a prior
            # revision; this is how a reviewed proposal becomes resolved.
            action = "adopt"; next_assets[relative] = desired
        elif (
            relative == f"{CONTROL_PLANE}/runtime/pyproject.toml"
            and current == _checksum(content.rstrip(b"\n"))
        ):
            # Runtime metadata is product-managed. A former release omitted
            # only its terminal newline; normalize that exact legacy variant.
            action = "upgrade"; next_assets[relative] = desired
        elif relative.startswith(RUNTIME_ASSET_PREFIX):
            # Runtime modules are product code, never installation-local
            # configuration.  Configuration belongs in config.yaml; retaining a
            # locally edited module here can leave a new runtime internally
            # incompatible, even though the rest of the upgrade succeeded.
            action = "upgrade"; next_assets[relative] = desired
        elif current in KNOWN_LEGACY_ASSET_CHECKSUMS.get(relative, set()):
            action = "upgrade"; next_assets[relative] = desired
        elif isinstance(recorded, str) and current == recorded:
            action = "upgrade"; next_assets[relative] = desired
        else:
            action = "preserve_and_propose"
        actions.append({"path": relative, "action": action})
        if action in {"create", "upgrade"}:
            writes.append((destination, content))
        elif action == "preserve_and_propose":
            upgrade_issues.append({
                "path": relative,
                "classification": "modified_managed_asset",
                "resolution": "review the backup and resolve the proposal before deployment",
            })
            proposal = target / CONTROL_PLANE / "proposals" / f"{relative.replace('/', '__')}.new"
            pending_proposals.append({
                "path": relative,
                "proposal": proposal.relative_to(target).as_posix(),
                "checksum": desired,
            })
            if not proposal.exists() or _checksum(proposal.read_bytes()) != desired:
                writes.append((proposal, content))
    legacy_assets = sorted(
        relative
        for relative in previous
        if relative in LEGACY_ASSET_PATHS
        or any(relative.startswith(prefix) for prefix in LEGACY_ASSET_PREFIXES)
    )
    for relative in legacy_assets:
        recorded = previous.get(relative)
        destination = target / relative
        if not isinstance(recorded, str):
            continue
        current = _checksum(destination.read_bytes()) if destination.is_file() else None
        next_assets.pop(relative, None)
        if current is None:
            action = "retire_missing"
        elif current == recorded:
            action = "retire_legacy_asset"
            removals.append(destination)
        else:
            action = "preserve_legacy_modified"
            proposal = (
                target
                / CONTROL_PLANE
                / "proposals"
                / f"legacy-asset__{relative.replace('/', '__')}.review.md"
            )
            proposal_content = (
                "# Legacy Circled Wiki Asset Review\n\n"
                f"`{relative}` contains installation-local modifications and was not deleted.\n"
                "Review the local content, preserve any organization-specific instruction in an "
                "appropriate user-owned file, then remove this retired asset in a separately "
                "approved change.\n"
            ).encode("utf-8")
            if not proposal.exists() or proposal.read_bytes() != proposal_content:
                writes.append((proposal, proposal_content))
        actions.append({"path": relative, "action": action})
    legacy_asset_warnings = [
        relative
        for relative in legacy_assets
        if (target / relative).is_file() and (target / relative) not in removals
    ]
    known_non_assets = {MANIFEST_PATH, f"{CONTROL_PLANE}/config.yaml", POLICY_PATH, TAXONOMY_PATH}
    known_paths = set(previous) | set(assets) | known_non_assets
    for path in (sorted(control_root.rglob("*")) if control_root.is_dir() else []):
        relative_path = path.relative_to(target).as_posix()
        if path.is_file() and not relative_path.startswith(f"{CONTROL_PLANE}/history/releases/") and relative_path not in known_paths:
            upgrade_issues.append({
                "path": path.relative_to(target).as_posix(),
                "classification": "unrecorded_control_plane_asset",
                "resolution": "identify ownership from the backup before deployment",
            })
    release = _release_id(next_assets)
    runtime_profiles = sorted(
        Path(path).name
        for path in next_assets
        if path.startswith(f"{CONTROL_PLANE}/agent-rules/")
        and path.endswith(".md")
        and not path.endswith("/README.md")
    )
    router_checksum = next_assets.get(f"{CONTROL_PLANE}/AGENT_ROUTER.md")
    history_payload = _release_history_payload(release, next_assets, runtime_profiles, router_checksum)
    history_path = target / CONTROL_PLANE / "history" / "releases" / f"{release}.json"
    history_bytes = (json.dumps(history_payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if history_path.exists() and history_path.read_bytes() != history_bytes:
        upgrade_issues.append({"path": history_path.relative_to(target).as_posix(),
                               "classification": "release_history_conflict",
                               "resolution": "compare the immutable installed release manifest before deployment"})
    elif not history_path.exists():
        actions.append({"path": history_path.relative_to(target).as_posix(), "action": "record_release_history"})
        writes.append((history_path, history_bytes))
    previous_release = manifest.get("os_release")
    manifest_needs_update = (
        not manifest_exists
        or previous_release != release
        or previous != next_assets
        or manifest.get("runtime_profiles") != runtime_profiles
        or manifest.get("router_checksum") != router_checksum
        or manifest.get("pending_proposals", []) != pending_proposals
    )
    directories_missing = any(not (target / directory).is_dir() for directory in MANAGED_DIRECTORIES)
    os_mutation_required = bool(
        writes
        or removals
        or manifest_needs_update
        or directories_missing
        or configuration_action == "create"
        or data_protection_action == "create"
        or taxonomy_action == "create"
    )
    backup_required = os_exists and os_mutation_required
    backup_path = None
    if apply:
        if backup_required:
            prior_release = previous_release if isinstance(previous_release, str) else "unversioned"
            backup_path = _backup_operating_system(target, prior_release, os_root)
        for directory in MANAGED_DIRECTORIES:
            (target / directory).mkdir(parents=True, exist_ok=True)
        for destination, content in writes:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
        for destination in removals:
            destination.unlink()
        for directory in sorted(
            {parent for path in removals for parent in path.parents if parent != target},
            key=lambda path: len(path.parts),
            reverse=True,
        ):
            try:
                directory.rmdir()
            except OSError:
                pass
        # The portable CLI is a real executable entry point.  Source assets are
        # copied as bytes, so its executable permission must be restored after
        # initial installation and after upgrades.
        portable_cli = target / CONTROL_PLANE / "bin" / "circled-wiki.py"
        if portable_cli.is_file():
            portable_cli.chmod(portable_cli.stat().st_mode | 0o111)
        if configuration_action == "create":
            config_path.write_bytes(configuration)
        if data_protection_action == "create":
            data_protection_path.write_bytes(data_protection)
        if taxonomy_action == "create":
            taxonomy_path.write_bytes(taxonomy)
        if manifest_needs_update or backup_path is not None:
            manifest_payload = dict(manifest)
            manifest_payload.update({
                "schema_version": 1,
                "os_release": release,
                "assets": next_assets,
                "runtime_profiles": runtime_profiles,
                "router_checksum": router_checksum,
                "pending_proposals": pending_proposals,
            })
            if backup_path is not None:
                manifest_payload["last_backup"] = backup_path.relative_to(target).as_posix()
            manifest_path = target / MANIFEST_PATH
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(
                json.dumps(manifest_payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        # Initial setup may create an empty data-plane scaffold. Once present, the
        # bootstrap/upgrade process never writes anywhere below knowledge/.
        knowledge_root = target / "knowledge"
        if not manifest_exists and not knowledge_exists:
            for directory in ("inbox", "evidence", "bundles"):
                (knowledge_root / directory).mkdir(parents=True, exist_ok=True)
            (knowledge_root / "README.md").write_text(
                knowledge_readme or "", encoding="utf-8"
            )
        # The working plane is user-owned. Initial installation creates only its
        # root; every later bootstrap or upgrade leaves its entire tree untouched.
        if not manifest_exists and not workspace_exists:
            (target / "workspace").mkdir(parents=True, exist_ok=True)
        # This root file is intentionally outside the managed OS manifest. Existing
        # content is retained; only the missing operating-rules reference is appended.
        if agent_entrypoint_action == "create":
            agent_entrypoint.write_text(_agent_entrypoint_content(), encoding="utf-8")
        elif agent_entrypoint_action == "replace_legacy_generated_entrypoint":
            agent_entrypoint.write_text(_agent_entrypoint_content(), encoding="utf-8")
        elif agent_entrypoint_action == "append_operating_reference":
            with agent_entrypoint.open("a", encoding="utf-8") as output:
                if not agent_entrypoint.read_text(encoding="utf-8").endswith("\n"):
                    output.write("\n")
                output.write("\n" + _agent_entrypoint_reference_block())
        if claude_entrypoint_action == "create":
            claude_entrypoint.write_text(_claude_entrypoint_content(), encoding="utf-8")
        elif claude_entrypoint_action == "append_operating_reference":
            with claude_entrypoint.open("a", encoding="utf-8") as output:
                if not claude_entrypoint.read_text(encoding="utf-8").endswith("\n"):
                    output.write("\n")
                output.write("\n" + _claude_entrypoint_reference_block())
        if hermes_entrypoint_action == "create":
            hermes_entrypoint.write_text(_hermes_entrypoint_content(), encoding="utf-8")
        elif hermes_entrypoint_action == "append_operating_reference":
            with hermes_entrypoint.open("a", encoding="utf-8") as output:
                if not hermes_entrypoint.read_text(encoding="utf-8").endswith("\n"):
                    output.write("\n")
                output.write("\n" + _hermes_entrypoint_reference_block())
        if gitignore_action == "create":
            gitignore.write_text(gitignore_block, encoding="utf-8")
        elif gitignore_action in {
            "append_generated_artifacts",
            "replace_generated_artifacts",
            "migrate_legacy_generated_artifacts",
        }:
            current = gitignore.read_text(encoding="utf-8") if gitignore.is_file() else ""
            gitignore.write_text(_render_gitignore(current, gitignore_block), encoding="utf-8")
    states = (
        "create", "adopt", "upgrade", "preserve_existing", "unchanged",
        "preserve_and_propose", "retire_missing", "retire_legacy_asset",
        "preserve_legacy_modified",
    )
    return {"target": str(target), "applied": apply, "actions": actions,
            "knowledge_action": knowledge_action,
            "workspace_action": workspace_action,
            "os_release": release,
            "runtime_profiles": runtime_profiles,
            "router_checksum": router_checksum,
            "release_history": history_path.relative_to(target).as_posix(),
            "pending_proposals": pending_proposals,
            "agent_entrypoint_action": agent_entrypoint_action,
            "claude_entrypoint_action": claude_entrypoint_action,
            "hermes_entrypoint_action": hermes_entrypoint_action,
            "gitignore_action": gitignore_action,
            "gitignore_missing_patterns": gitignore_missing_patterns,
            "configuration_action": configuration_action,
            "configuration": configuration_report,
            "runtime_dependencies": runtime_dependencies,
            "data_protection_action": data_protection_action,
            "curation_taxonomy_action": taxonomy_action,
            "legacy_asset_warnings": legacy_asset_warnings,
            "upgrade_issues": upgrade_issues,
            "backup_required": backup_required,
            "backup_path": str(backup_path) if backup_path is not None else None,
            "summary": {state: sum(item["action"] == state for item in actions) for state in states}}
