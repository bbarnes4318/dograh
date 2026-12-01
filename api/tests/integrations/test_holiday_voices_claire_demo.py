"""Claire browser demo install (holiday_voices/claire_demo.py).

Unit tests pin the binding rules (the package's bind_claire.py contract plus
the public-demo restrictions). The database tests run the real installer, the
real embed-session service and the real routes against the migrated test
database: tools, workflow, embed token and API key as they would be created
in the demo organization, re-runs that duplicate nothing, and the refusals.
"""

from __future__ import annotations

import json
import re
import uuid

import pytest

from api.db.models import OrganizationModel, UserModel
from api.services.integrations.holiday_voices import claire_demo
from api.services.integrations.holiday_voices.claire_demo import (
    DEMO_WORKFLOW_NAME,
    NEVER_BOUND,
    SERVER_API_KEY_NAME,
    ClaireDemoInstallRequest,
    bind_claire_workflow,
    install_claire_browser_demo,
    load_bindings,
    load_source,
)
from api.services.integrations.holiday_voices.installer import (
    HolidayVoicesInstallRequest,
    InstallError,
    install_holiday_voices,
)
from api.services.integrations.holiday_voices.tool_catalog import (
    ENGINE_PREFIX,
    HTTP_TOOLS,
    TOOL_NAMES,
)
from api.services.workflow.dto import ReactFlowDTO
from api.services.workflow.workflow_graph import WorkflowGraph

BASE = "https://agents.example.com"
KEY = "hvk_" + "d" * 43


def _uuids() -> dict[str, str]:
    return {name: str(uuid.uuid4()) for name in TOOL_NAMES}


# ── Binding (no database) ───────────────────────────────────────────────────


def test_source_keeps_ten_nodes_and_thirty_eight_edges():
    definition = load_source()["workflow_definition"]
    assert len(definition["nodes"]) == 10
    assert len(definition["edges"]) == 38


def test_bound_claire_is_a_valid_graph_with_only_installed_tools():
    tools = _uuids()
    definition = bind_claire_workflow(tools, base_url=BASE, credential_uuid="cred-1")
    graph = WorkflowGraph(ReactFlowDTO.model_validate(definition))
    assert graph.start_node_id == "greeting"
    nodes = {n["id"]: n for n in definition["nodes"]}
    by_uuid = {v: k for k, v in tools.items()}
    for node_id, names in load_bindings().items():
        bound = [by_uuid[u] for u in nodes[node_id]["data"]["tool_uuids"]]
        assert bound == names
    every_bound = {
        by_uuid[u] for n in definition["nodes"] for u in n["data"].get("tool_uuids", [])
    }
    # The public demo can never transfer, ask for a transfer or use caller ID.
    assert not every_bound & NEVER_BOUND
    assert nodes["greeting"]["data"]["pre_call_fetch_enabled"] is False
    report = nodes["holiday_voices"]["data"]
    assert report["holiday_voices_enabled"] is True
    assert report["holiday_voices_base_url"] == BASE
    assert report["holiday_voices_credential_uuid"] == "cred-1"
    assert "{{hv_demo_context" in nodes["global"]["data"]["prompt"]
    # Browser demo override stays in the global prompt.
    assert "Browser demonstration override" in nodes["global"]["data"]["prompt"]
    # Every node can end the conversation.
    for node in definition["nodes"]:
        if node["type"] in ("startCall", "agentNode", "endCall"):
            assert tools["end_call"] in node["data"]["tool_uuids"], node["id"]


def test_prompts_name_only_real_tools():
    definition = bind_claire_workflow(_uuids(), base_url=BASE, credential_uuid="c")
    text = " ".join(
        str(n["data"].get(k) or "")
        for n in definition["nodes"]
        for k in ("prompt", "greeting")
    )
    prefixes = ("get_", "check_", "create_", "send_", "lookup_", "schedule_", "request_", "transfer_", "calculate_", "apply_", "add_", "update_", "remove_")  # fmt: skip
    for word in re.findall(r"\b([a-z]+(?:_[a-z]+)+)\b", text):
        if word.startswith(prefixes):
            assert word in TOOL_NAMES, word


@pytest.mark.parametrize("tool", sorted(NEVER_BOUND))
def test_binding_a_forbidden_tool_is_refused(tool):
    bindings = load_bindings()
    bindings["human"] = [*bindings["human"], tool]
    with pytest.raises(InstallError, match="must not be given"):
        bind_claire_workflow(
            _uuids(), base_url=BASE, credential_uuid="c", bindings=bindings
        )


def test_missing_invalid_or_duplicate_uuids_are_refused():
    tools = _uuids()
    del tools["get_tracking"]
    with pytest.raises(InstallError, match="Missing installed tool"):
        bind_claire_workflow(tools, base_url=BASE, credential_uuid="c")
    tools = _uuids()
    tools["get_tracking"] = tools["lookup_order"]
    with pytest.raises(InstallError, match="Duplicate"):
        bind_claire_workflow(tools, base_url=BASE, credential_uuid="c")
    tools = _uuids()
    tools["get_tracking"] = "not-a-uuid"
    with pytest.raises(ValueError):
        bind_claire_workflow(tools, base_url=BASE, credential_uuid="c")


def test_wildcard_domains_are_refused():
    with pytest.raises(ValueError):
        ClaireDemoInstallRequest(base_url=BASE, allowed_domains=["*"])
    with pytest.raises(ValueError):
        ClaireDemoInstallRequest(
            base_url=BASE, allowed_domains=["*.holidayvoices.help"]
        )


# ── Real database ───────────────────────────────────────────────────────────


@pytest.fixture
async def demo_org(async_session, db_session):
    org = OrganizationModel(provider_id=f"hv-demo-org-{uuid.uuid4().hex[:8]}")
    async_session.add(org)
    await async_session.flush()
    user = UserModel(
        provider_id=f"hoppwhistle-holiday-voices-demo-{uuid.uuid4().hex[:6]}",
        selected_organization_id=org.id,
    )
    async_session.add(user)
    await async_session.flush()
    return org, user


def _request(**over) -> ClaireDemoInstallRequest:
    return ClaireDemoInstallRequest(base_url=BASE, engine_key=KEY, **over)


@pytest.mark.asyncio
async def test_install_against_the_database_creates_everything_once(
    db_session, demo_org
):
    org, user = demo_org
    first = await install_claire_browser_demo(
        _request(expected_organization_id=org.id),
        organization_id=org.id,
        user_id=user.id,
    )
    assert sorted(first.tools_created) == sorted(TOOL_NAMES)
    assert first.workflow["action"] == "created"
    assert first.embed["action"] == "created"
    assert first.server_api_key["action"] == "created"
    assert first.server_api_key["api_key"]

    # All 22 tool records exist, in this organization, with valid UUIDs.
    tools = await db_session.get_tools_for_organization(org.id)
    assert sorted(t.name for t in tools) == sorted(TOOL_NAMES)
    by_name = {t.name: t for t in tools}
    for name, tool_uuid in first.tools.items():
        assert str(uuid.UUID(tool_uuid)) == str(by_name[name].tool_uuid)
        assert by_name[name].organization_id == org.id
    # HTTP tools: POST to the camelCase route, the demo credential, hidden presets.
    for name, (route, _desc, params) in HTTP_TOOLS.items():
        config = by_name[name].definition["config"]
        assert by_name[name].category == "http_api"
        assert config["method"] == "POST"
        assert config["url"] == f"{BASE}{ENGINE_PREFIX}/tools/{route}"
        assert config["credential_uuid"] == first.credential_uuid
        presets = {p["name"]: p["value_template"] for p in config["preset_parameters"]}
        assert presets == {
            "session_id": "{{initial_context.hv_session_id}}",
            "session_token": "{{initial_context.hv_session_token}}",
        }
        llm_params = {p["name"] for p in (config.get("parameters") or [])}
        assert not llm_params & {"session_id", "session_token"}
        required = {p["name"] for p in params if p.get("required")}
        assert required == {
            p["name"] for p in (config.get("parameters") or []) if p.get("required")
        }
    assert by_name["transfer_to_team"].category == "transfer_call"
    assert by_name["end_call"].category == "end_call"

    # The credential holds the key and is this organization's.
    creds = await db_session.get_credentials_for_organization(org.id)
    assert [c.name for c in creds] == ["Holiday Voices engine key"]

    # Workflow: bound to these tools, capped duration, report enabled.
    workflow = await db_session.get_workflow(
        first.workflow["workflow_id"], organization_id=org.id
    )
    assert workflow.name == DEMO_WORKFLOW_NAME
    nodes = {n["id"]: n for n in workflow.workflow_definition["nodes"]}
    installed = set(first.tools.values())
    for node in nodes.values():
        assert set(node["data"].get("tool_uuids") or []) <= installed
    assert first.tools["transfer_to_team"] not in json.dumps(
        workflow.workflow_definition
    )
    assert workflow.workflow_configurations["max_call_duration"] == 300

    # Embed token: headless, server-only, demo host only.
    token = (await db_session.get_embed_tokens_by_workflow(workflow.id, org.id))[0]
    assert token.allowed_domains == ["demo.holidayvoices.help"]
    assert token.settings["serverSessionsOnly"] is True
    assert token.settings["embedMode"] == "headless"
    assert token.usage_limit == 5000

    keys = await db_session.get_api_keys_by_organization(org.id)
    assert [k.name for k in keys if k.is_active] == [SERVER_API_KEY_NAME]

    # Re-running duplicates nothing and never overwrites the published version.
    second = await install_claire_browser_demo(
        ClaireDemoInstallRequest(base_url=BASE + "/v2"),
        organization_id=org.id,
        user_id=user.id,
    )
    assert second.tools_created == []
    assert sorted(second.tools_updated) == sorted(TOOL_NAMES)
    assert second.tools == first.tools
    assert second.workflow["action"] == "draft_saved"
    assert second.workflow["workflow_id"] == first.workflow["workflow_id"]
    assert second.embed["action"] == "updated"
    assert second.embed["token"] == first.embed["token"]
    assert second.server_api_key == {
        "action": "kept",
        "key_prefix": first.server_api_key["key_prefix"],
    }
    assert len(await db_session.get_tools_for_organization(org.id)) == len(TOOL_NAMES)
    assert len(await db_session.get_all_workflows(organization_id=org.id)) == 1
    assert len(await db_session.get_api_keys_by_organization(org.id)) == 1


@pytest.mark.asyncio
async def test_refuses_the_stores_live_agent_workspace(db_session, demo_org):
    org, user = demo_org
    # The live store's workspace: its phone agents are installed here.
    await install_holiday_voices(
        HolidayVoicesInstallRequest(base_url=BASE, engine_key=KEY, agents=["SHOPPING"]),
        organization_id=org.id,
        user_id=user.id,
    )
    before = {
        t.name: json.dumps(t.definition)
        for t in await db_session.get_tools_for_organization(org.id)
    }
    with pytest.raises(InstallError) as err:
        await install_claire_browser_demo(
            ClaireDemoInstallRequest(base_url="https://demo-gateway.example.com"),
            organization_id=org.id,
            user_id=user.id,
        )
    assert err.value.status_code == 409
    after = {
        t.name: json.dumps(t.definition)
        for t in await db_session.get_tools_for_organization(org.id)
    }
    assert after == before  # live tools were not repointed


@pytest.mark.asyncio
async def test_refuses_an_unverified_organization(db_session, demo_org):
    org, user = demo_org
    with pytest.raises(InstallError) as err:
        await install_claire_browser_demo(
            _request(expected_organization_id=org.id + 1000),
            organization_id=org.id,
            user_id=user.id,
        )
    assert err.value.status_code == 409
    assert await db_session.get_tools_for_organization(org.id) == []


@pytest.mark.asyncio
async def test_server_bound_session_end_to_end(
    db_session, demo_org, test_client_factory
):
    """Install, then start a session the way Hoppwhistle's server does, then
    show the browser cannot start one with its own context."""
    org, user = demo_org
    result = await install_claire_browser_demo(
        _request(), organization_id=org.id, user_id=user.id
    )
    workflow_id = result.workflow["workflow_id"]

    async with test_client_factory(user) as client:
        resp = await client.post(
            f"/api/v1/workflow/{workflow_id}/embed-sessions",
            json={
                "initial_context": {
                    "hv_session_id": "sess-1",
                    "hv_session_token": "tok-1",
                    "hv_demo_context": "Fictional shopper Jordan Ellis.",
                },
                "ttl_seconds": 120,
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        run = await db_session.get_workflow_run(
            body["workflow_run_id"], organization_id=org.id
        )
        assert run.initial_context["hv_session_id"] == "sess-1"
        assert run.initial_context["embed_server_bound"] is True
        assert run.mode == "smallwebrtc"

        # The anonymous path refuses a server-only token, whatever context the
        # browser offers.
        resp = await client.post(
            "/api/v1/public/embed/init",
            json={
                "token": result.embed["token"],
                "context_variables": {"hv_session_id": "forged"},
            },
            headers={"origin": "https://demo.holidayvoices.help"},
        )
        assert resp.status_code == 403

    # Another organization's API key cannot start this workflow.
    other = OrganizationModel(provider_id=f"other-{uuid.uuid4().hex[:6]}")
    db_session_obj = claire_demo.db_client  # same patched client
    async with db_session_obj.async_session() as s:
        s.add(other)
        await s.flush()
        intruder = UserModel(
            provider_id=f"intruder-{uuid.uuid4().hex[:6]}",
            selected_organization_id=other.id,
        )
        s.add(intruder)
        await s.flush()
    async with test_client_factory(intruder) as client:
        resp = await client.post(
            f"/api/v1/workflow/{workflow_id}/embed-sessions",
            json={"initial_context": {"hv_session_id": "x"}},
        )
        assert resp.status_code == 404
