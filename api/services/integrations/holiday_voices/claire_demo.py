"""Claire, the Holiday Voices browser demo agent, installed in one step.

Claire is the store's shopping concierge adapted for the public website demo
(demo.holidayvoices.help): a visitor clicks "Speak with Claire", talks through
the microphone, and Claire works in that visitor's private sandbox store.

What ``install_claire_browser_demo`` does, all idempotently, in ONE dedicated
demo organization:

1. Installs the Holiday Voices tools (``install_holiday_voices`` with no
   workflows: the "tools-only" install) with the demo gateway's engine key.
2. Binds ``claire_package/Claire_Browser_Demo_Source.json`` (10 nodes, 38
   edges) to the installed tool UUIDs using the node assignments in
   ``Claire_Demo_Tool_Bindings.json`` -- the same steps as the package's
   ``bind_claire.py`` -- and enables the post-call report.
3. Creates the workflow, or, if it already exists, saves the new version as a
   DRAFT (a published version is never overwritten).
4. Ensures the workflow's embed token: headless, domain-restricted, and
   ``serverSessionsOnly`` so only Hoppwhistle's server can start a session
   (``api/services/embed_server_sessions.py``); the browser's own context is
   never trusted.
5. Ensures the API key Hoppwhistle's server uses to start those sessions.

Never installed into a workspace that runs the store's real phone agents (the
tools are upserted by name, so doing so would repoint live tools at the demo
gateway) or the insurance workspace. ``transfer_to_team``,
``request_human_transfer`` and ``lookup_customer`` are installed with the
library but assigned to no Claire node: the demo cannot transfer or look up a
caller ID, and Hoppwhistle refuses transfers for demo sessions server-side.
"""

from __future__ import annotations

import copy
import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator

from api.db import db_client

from .installer import (
    HolidayVoicesInstallRequest,
    InstallError,
    _definition_of,
    _hv_agent_of,
    install_holiday_voices,
)
from .tool_catalog import DISPOSITIONS, TOOL_NAMES

PACKAGE_DIR = Path(__file__).with_name("claire_package")
SOURCE_FILE = PACKAGE_DIR / "Claire_Browser_Demo_Source.json"
BINDINGS_FILE = PACKAGE_DIR / "Claire_Demo_Tool_Bindings.json"

DEMO_WORKFLOW_NAME = "Holiday Voices - Claire (Browser Demo)"
SERVER_API_KEY_NAME = "Holiday Voices browser demo (Hoppwhistle)"
DEFAULT_ALLOWED_DOMAINS = ("demo.holidayvoices.help",)
#: Tools the public demo must never be given, whatever the bindings file says.
NEVER_BOUND = frozenset(
    {"transfer_to_team", "request_human_transfer", "lookup_customer"}
)

#: Appended to the global prompt: the server-supplied demo context (fictional
#: shopper, pinned sandbox order). Rendered from initial_context at run time;
#: the fallback applies when a run has no such context.
DEMO_CONTEXT_PROMPT = (
    "\n\n# Demonstration context from the server\n"
    "{{hv_demo_context | fallback:No demonstration shopper context was provided. "
    "Do not attempt order lookups or commerce actions without a verified demo session.}}"
)


class ClaireDemoInstallRequest(BaseModel):
    base_url: str = Field(description="Hoppwhistle API base URL the tools call.")
    engine_key: Optional[str] = Field(
        default=None,
        description="The demo gateway's engine key (hvk_...). Omit to reuse the stored one.",
    )
    expected_organization_id: Optional[int] = Field(
        default=None,
        description="Refuse to install unless the target organization is this one.",
    )
    allowed_domains: list[str] = Field(
        default_factory=lambda: list(DEFAULT_ALLOWED_DOMAINS)
    )
    max_call_duration_seconds: int = Field(default=300, ge=60, le=1200)
    max_user_idle_timeout_seconds: float = Field(default=20.0, ge=5, le=120)
    embed_usage_limit: Optional[int] = Field(default=5000, ge=1)
    embed_expires_in_days: int = Field(default=90, ge=1, le=365)
    cost_per_minute_cents: Optional[float] = Field(default=None, ge=0, le=1000)
    rotate_server_api_key: bool = False

    @field_validator("allowed_domains")
    @classmethod
    def _domains(cls, value: list[str]) -> list[str]:
        cleaned = [d.strip().lower() for d in value if d and d.strip()]
        if not cleaned or any(d == "*" or "*" in d for d in cleaned):
            raise ValueError("allowed_domains must name exact hosts (no wildcards)")
        return cleaned


@dataclass
class ClaireDemoResult:
    organization_id: int
    credential_uuid: str
    tools: dict[str, str]
    tool_bindings: dict[str, list[str]]
    workflow: dict[str, Any]
    embed: dict[str, Any]
    server_api_key: dict[str, Any]
    tools_created: list[str] = field(default_factory=list)
    tools_updated: list[str] = field(default_factory=list)


def load_bindings() -> dict[str, list[str]]:
    bindings = json.loads(BINDINGS_FILE.read_text())
    return {node: list(names) for node, names in bindings.items()}


def load_source() -> dict[str, Any]:
    return json.loads(SOURCE_FILE.read_text())


def bind_claire_workflow(
    tools: dict[str, str],
    *,
    base_url: str,
    credential_uuid: str,
    bindings: Optional[dict[str, list[str]]] = None,
    source: Optional[dict[str, Any]] = None,
    cost_per_minute_cents: Optional[float] = None,
) -> dict[str, Any]:
    """The Claire workflow_definition wired to the installed tool UUIDs.

    Same checks as the package's ``bind_claire.py``: every bound tool must be
    installed, UUIDs must be valid and distinct; the phone pre-call fetch stays
    off (Hoppwhistle's server supplies the session); the report is enabled.
    """
    bindings = bindings if bindings is not None else load_bindings()
    workflow = copy.deepcopy(source if source is not None else load_source())
    definition = workflow["workflow_definition"]
    nodes = {node["id"]: node for node in definition["nodes"]}

    unknown_nodes = set(bindings) - set(nodes)
    if unknown_nodes:
        raise InstallError(f"Bindings name unknown nodes: {sorted(unknown_nodes)}")
    needed = set().union(*map(set, bindings.values())) if bindings else set()
    forbidden = needed & NEVER_BOUND
    if forbidden:
        raise InstallError(f"The public demo must not be given: {sorted(forbidden)}")
    unknown_tools = needed - set(TOOL_NAMES)
    if unknown_tools:
        raise InstallError(f"Bindings name unknown tools: {sorted(unknown_tools)}")
    missing = needed - set(tools)
    if missing:
        raise InstallError(f"Missing installed tool UUIDs: {sorted(missing)}")
    ids = {name: str(uuid.UUID(str(tools[name]))) for name in needed}
    if len(set(ids.values())) != len(ids):
        raise InstallError("Duplicate tool UUIDs in installer output")

    for node_id, names in bindings.items():
        nodes[node_id]["data"]["tool_uuids"] = [ids[name] for name in names]
    nodes["greeting"]["data"]["pre_call_fetch_enabled"] = False
    nodes["global"]["data"]["prompt"] = (
        nodes["global"]["data"]["prompt"] + DEMO_CONTEXT_PROMPT
    )
    report = nodes["holiday_voices"]["data"]
    report.update(
        holiday_voices_enabled=True,
        holiday_voices_base_url=base_url.rstrip("/"),
        holiday_voices_credential_uuid=credential_uuid,
    )
    if cost_per_minute_cents is not None:
        report["holiday_voices_cost_per_minute_cents"] = cost_per_minute_cents
    return definition


async def _assert_dedicated_demo_org(organization_id: int) -> list[Any]:
    """Refuse a workspace that runs any other Holiday Voices agent."""
    workflows = await db_client.get_all_workflows(organization_id=organization_id)
    for workflow in workflows:
        if workflow.name == DEMO_WORKFLOW_NAME:
            continue
        if _hv_agent_of(_definition_of(workflow)) is not None:
            raise InstallError(
                "This organization runs the store's Holiday Voices phone agents "
                f"({workflow.name!r}). Install the browser demo into its own "
                "dedicated demo organization: the tools are shared by name, so "
                "installing here would repoint the live agents' tools.",
                status_code=409,
            )
    return workflows


async def _ensure_embed_token(
    workflow_id: int,
    organization_id: int,
    user_id: int,
    request: ClaireDemoInstallRequest,
) -> dict[str, Any]:
    settings = {
        "embedMode": "headless",
        "serverSessionsOnly": True,
        "buttonText": "Speak with Claire",
    }
    expires_at = datetime.now(UTC) + timedelta(days=request.embed_expires_in_days)
    existing = await db_client.get_embed_tokens_by_workflow(
        workflow_id, organization_id, active_only=False
    )
    if existing:
        token = await db_client.update_embed_token(
            existing[0].id,
            organization_id,
            allowed_domains=request.allowed_domains,
            settings={**(existing[0].settings or {}), **settings},
            usage_limit=request.embed_usage_limit,
            expires_at=expires_at,
            is_active=True,
        )
        action = "updated"
    else:
        token = await db_client.create_embed_token(
            workflow_id=workflow_id,
            organization_id=organization_id,
            created_by=user_id,
            allowed_domains=request.allowed_domains,
            settings=settings,
            usage_limit=request.embed_usage_limit,
            expires_at=expires_at,
        )
        action = "created"
    return {
        "action": action,
        # The embed token identifies the widget; it is in the page's script URL
        # by design and cannot start a session (serverSessionsOnly).
        "token": token.token,
        "allowed_domains": token.allowed_domains,
        "settings": token.settings,
        "usage_limit": token.usage_limit,
        "expires_at": token.expires_at.isoformat() if token.expires_at else None,
    }


async def _ensure_server_api_key(
    organization_id: int, user_id: int, rotate: bool
) -> dict[str, Any]:
    existing = [
        k
        for k in await db_client.get_api_keys_by_organization(organization_id)
        if k.name == SERVER_API_KEY_NAME and k.is_active
    ]
    if existing and not rotate:
        return {"action": "kept", "key_prefix": existing[0].key_prefix}
    for key in existing:
        await db_client.archive_api_key(key.id)
    created, raw = await db_client.create_api_key(
        organization_id, SERVER_API_KEY_NAME, created_by=user_id
    )
    # Shown once, to the caller's stdout (piped straight into Hoppwhistle's
    # encrypted settings by the setup script); never stored here in plain text.
    return {
        "action": "rotated" if existing else "created",
        "key_prefix": created.key_prefix,
        "api_key": raw,
    }


async def install_claire_browser_demo(
    request: ClaireDemoInstallRequest, *, organization_id: int, user_id: int
) -> ClaireDemoResult:
    if (
        request.expected_organization_id is not None
        and request.expected_organization_id != organization_id
    ):
        raise InstallError(
            f"Target organization {organization_id} is not the verified demo "
            f"organization {request.expected_organization_id}",
            status_code=409,
        )
    workflows = await _assert_dedicated_demo_org(organization_id)

    installed = await install_holiday_voices(
        HolidayVoicesInstallRequest(
            base_url=request.base_url,
            engine_key=request.engine_key,
            agents=[],
            create_workflows=False,
        ),
        organization_id=organization_id,
        user_id=user_id,
    )
    if installed.organization_id != organization_id:
        raise InstallError(
            "Installer organization does not match the demo organization"
        )

    bindings = load_bindings()
    definition = bind_claire_workflow(
        installed.tools,
        base_url=request.base_url,
        credential_uuid=installed.credential_uuid,
        bindings=bindings,
        cost_per_minute_cents=request.cost_per_minute_cents,
    )
    configurations = {
        "max_call_duration": request.max_call_duration_seconds,
        "max_user_idle_timeout": request.max_user_idle_timeout_seconds,
    }

    match = next((w for w in workflows if w.name == DEMO_WORKFLOW_NAME), None)
    if match is not None:
        await db_client.save_workflow_draft(
            match.id,
            workflow_definition=definition,
            workflow_configurations=configurations,
        )
        target, action = match, "draft_saved"
    else:
        target = await db_client.create_workflow(
            name=DEMO_WORKFLOW_NAME,
            workflow_definition=definition,
            user_id=user_id,
            organization_id=organization_id,
            workflow_configurations=configurations,
        )
        for code in DISPOSITIONS:
            await db_client.add_call_disposition_code(target.id, code)
        action = "created"

    workflow_uuid = getattr(target, "workflow_uuid", None)
    embed = await _ensure_embed_token(target.id, organization_id, user_id, request)
    server_key = await _ensure_server_api_key(
        organization_id, user_id, request.rotate_server_api_key
    )
    return ClaireDemoResult(
        organization_id=organization_id,
        credential_uuid=installed.credential_uuid,
        tools=installed.tools,
        tool_bindings=bindings,
        workflow={
            "action": action,
            "workflow_id": target.id,
            "workflow_uuid": str(workflow_uuid) if workflow_uuid else None,
            "name": target.name,
            "configurations": configurations,
            "published_version_changed": action == "created",
        },
        embed=embed,
        server_api_key=server_key,
        tools_created=installed.created,
        tools_updated=installed.updated,
    )


def result_as_dict(result: ClaireDemoResult) -> dict[str, Any]:
    return asdict(result)
