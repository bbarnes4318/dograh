"""Fixed Quantum OS tools using the existing Pipecat custom-tool registration path."""
import os
from urllib.parse import urlsplit

import httpx

_CAPABILITIES = ["quote", "application", "history", "today", "arena", "prepare", "deferred", "callback", "followup", "appointment"]
_STEP = {"type": "object", "properties": {"capability": {"type": "string", "enum": _CAPABILITIES}, "dueAt": {"type": "string", "description": "Exact clarified ISO timestamp with UTC offset for scheduled steps only."}, "durationMinutes": {"type": "integer", "minimum": 5, "maximum": 480}}, "required": ["capability"]}
_STEPS = {"type": "array", "items": _STEP, "minItems": 1, "maxItems": 8}


def tool_definitions():
    reads = [
        ("get_available_capabilities", "Discover available authorized operational capabilities."),
        ("get_workspace_context", "Get server clock, local timezone, current customer and workflow revision."),
        ("get_customer_summary", "Read summary of the explicitly resolved customer."),
        ("get_latest_quote", "Retrieve latest authorized saved quote."),
        ("get_application_status", "Retrieve latest authorized application status."),
        ("get_recent_conversations", "Retrieve recent verified conversation context."),
        ("get_agent_performance", "Retrieve current actor's production today."),
        ("get_arena_progress", "Retrieve current actor's weekly Arena progress."),
        ("get_workflow_status", "Retrieve current workflow approval and durable operation status."),
        ("get_execution_results", "Read verified execution receipts; speak success only when confirmed."),
    ]
    return [
        *[(name, description, {}, []) for name, description in reads],
        ("search_customers", "Search authorized customers by name. Never assume a match; ask the user to choose.", {"name": {"type": "string"}}, ["name"]),
        ("resolve_customer", "Select a customer ID from current search only after explicit user selection.", {"customerId": {"type": "string"}}, ["customerId"]),
        ("propose_workflow", "Prepare ordered validated steps for visual review. No business mutations. Omit dueAt/durationMinutes for read-only steps.", {"steps": _STEPS}, ["steps"]),
        ("revise_workflow", "Replace an unapproved proposal, with current revision and complete intended steps. Never revise an approved plan.", {"steps": _STEPS, "revision": {"type": "integer", "minimum": 0}}, ["steps", "revision"]),
    ]


async def invoke_quantum_tool(engine, organization_id, tool_name, arguments):
    context = engine._call_context_vars
    if context.get("quantum_internal_session") is not True or tool_name not in {d[0] for d in tool_definitions()}:
        return {"status": "error", "message": "Tool unavailable"}
    base = os.environ.get("QUANTUM_NETENROLL_GATEWAY_URL", "")
    secret = os.environ.get("QUANTUM_DOGRAH_GATEWAY_SECRET", "")
    workflow_id = os.environ.get("QUANTUM_INTERNAL_WORKFLOW_ID", "")
    configured_org = os.environ.get("QUANTUM_INTERNAL_ORGANIZATION_ID", "")
    try:
        url = urlsplit(base)
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.path not in ("", "/") or url.query or url.fragment or len(secret) < 32 or str(organization_id) != configured_org:
            raise ValueError("gateway configuration")
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            response = await client.post(
                base.rstrip("/") + "/api/quantum-dograh/tool",
                headers={"X-Quantum-Service": secret},
                json={"sessionId": context.get("quantum_session_id"), "organizationId": organization_id,
                      "workflowId": int(workflow_id), "runId": engine._workflow_run_id,
                      "call": {"tool": tool_name, "args": arguments}},
            )
        if response.status_code >= 400:
            body = response.json()
            return {"status": "error", "message": str(body.get("error", {}).get("message", "Request refused"))[:300]}
        return {"status": "ok", "data": response.json()["data"]}
    except (ValueError, KeyError, TypeError, httpx.HTTPError):
        return {"status": "error", "message": "Authorized operational gateway unavailable. Do not claim success."}
