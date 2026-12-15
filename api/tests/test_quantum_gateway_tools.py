from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from api.services.workflow.quantum_gateway_tools import (
    invoke_quantum_tool,
    tool_definitions,
)


def test_model_tools_are_closed():
    names = {entry[0] for entry in tool_definitions()}
    assert {
        "search_customers",
        "resolve_schedule",
        "propose_workflow",
        "get_execution_results",
    } <= names
    assert not names.intersection(
        {"execute_sql", "session_check", "session_close", "approve", "execute"}
    )


@pytest.mark.asyncio
async def test_ordinary_workflow_cannot_invoke_gateway():
    engine = SimpleNamespace(_call_context_vars={}, _workflow_run_id=3)
    with patch(
        "api.services.workflow.quantum_gateway_tools.gateway_request",
        new_callable=AsyncMock,
    ) as request:
        result = await invoke_quantum_tool(
            engine, 1, "search_customers", {"name": "Mary"}
        )
        assert result["status"] == "error"
        request.assert_not_awaited()


@pytest.mark.asyncio
async def test_binding_is_not_taken_from_model_arguments():
    engine = SimpleNamespace(
        _call_context_vars={
            "quantum_internal_session": True,
            "quantum_session_id": "trusted",
        },
        _workflow_run_id=7,
    )
    with patch(
        "api.services.workflow.quantum_gateway_tools.gateway_request",
        new_callable=AsyncMock,
    ) as request:
        request.return_value = {"status": "ok"}
        await invoke_quantum_tool(engine, 2, "search_customers", {"name": "Mary"})
        request.assert_awaited_once_with(
            "trusted", 2, 7, "search_customers", {"name": "Mary"}
        )


def test_operational_tools_have_closed_navigation_and_no_send_or_dial():
    tools = {name: props for name, _, props, _ in tool_definitions()}
    assert {
        "search_help",
        "get_help_reference",
        "get_available_workspaces",
        "propose_navigation",
        "prepare_communication",
        "get_communication_context",
        "get_next_followup_customer",
    } <= tools.keys()
    assert "url" not in tools["propose_navigation"]
    assert (
        "send_message" not in tools and "dial" not in tools and "approve" not in tools
    )


def test_agent_intelligence_tools_accept_no_model_supplied_scope():
    definitions = {
        name: (props, required) for name, _, props, required in tool_definitions()
    }
    assert definitions["get_my_workday"] == ({}, [])
    assert definitions["get_recovery_opportunities"] == ({}, [])


def test_model_guidance_for_analysis_and_corrections():
    descriptions = {name: description for name, description, *_ in tool_definitions()}
    performance = descriptions["get_agent_performance"]
    assert "last7Days" in performance and "denominator" in performance
    assert "get_workflow_status" in descriptions["revise_workflow"]
    assert "resolve_schedule" in descriptions["revise_workflow"]
