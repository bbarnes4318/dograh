from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from api.services.workflow.quantum_gateway_tools import invoke_quantum_tool, tool_definitions


def test_model_tools_are_closed():
    names = {entry[0] for entry in tool_definitions()}
    assert {"search_customers", "resolve_schedule", "propose_workflow", "get_execution_results"} <= names
    assert not names.intersection({"execute_sql", "session_check", "session_close", "approve", "execute"})


@pytest.mark.asyncio
async def test_ordinary_workflow_cannot_invoke_gateway():
    engine = SimpleNamespace(_call_context_vars={}, _workflow_run_id=3)
    with patch("api.services.workflow.quantum_gateway_tools.gateway_request", new_callable=AsyncMock) as request:
        result = await invoke_quantum_tool(engine, 1, "search_customers", {"name": "Mary"})
        assert result["status"] == "error"
        request.assert_not_awaited()


@pytest.mark.asyncio
async def test_binding_is_not_taken_from_model_arguments():
    engine = SimpleNamespace(_call_context_vars={"quantum_internal_session": True, "quantum_session_id": "trusted"}, _workflow_run_id=7)
    with patch("api.services.workflow.quantum_gateway_tools.gateway_request", new_callable=AsyncMock) as request:
        request.return_value = {"status": "ok"}
        await invoke_quantum_tool(engine, 2, "search_customers", {"name": "Mary"})
        request.assert_awaited_once_with("trusted", 2, 7, "search_customers", {"name": "Mary"})
