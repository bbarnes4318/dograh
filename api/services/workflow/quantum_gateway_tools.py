"""Fixed Quantum OS tools using the existing Pipecat custom-tool registration path."""

import os
from urllib.parse import urlsplit

import httpx

_CAPABILITIES = [
    "quote",
    "application",
    "history",
    "today",
    "arena",
    "prepare",
    "deferred",
    "callback",
    "followup",
    "appointment",
    "appointment_reschedule",
    "dial",
    "communication",
]
_STEP = {
    "type": "object",
    "properties": {
        "capability": {"type": "string", "enum": _CAPABILITIES},
        "dueAt": {
            "type": "string",
            "description": "Exact clarified ISO timestamp with UTC offset for scheduled steps only.",
        },
        "durationMinutes": {"type": "integer", "minimum": 5, "maximum": 480},
        "targetAppointmentId": {
            "type": "string",
            "description": "Only for appointment_reschedule: exact explicitly selected ID returned by get_upcoming_appointments.",
        },
    },
    "required": ["capability"],
}
_STEP["properties"].update(
    {
        "purpose": {"type": "string"},
        "offsetMinutes": {"type": "integer", "minimum": 0, "maximum": 525600},
        "targetApplicationId": {"type": "string"},
        "targetDraftId": {"type": "string"},
        "communication": {
            "type": "object",
            "properties": {
                "channel": {"type": "string", "enum": ["SMS", "EMAIL"]},
                "conversationId": {"type": "string"},
                "body": {"type": "string"},
                "subject": {"type": "string"},
            },
            "required": ["channel", "conversationId", "body"],
        },
    }
)
_STEPS = {"type": "array", "items": _STEP, "minItems": 1, "maxItems": 8}


def tool_definitions():
    reads = [
        (
            "get_available_capabilities",
            "Discover available authorized operational capabilities.",
        ),
        (
            "get_workspace_context",
            "Get server clock, local timezone, current customer and workflow revision.",
        ),
        (
            "get_available_workspaces",
            "Discover closed workspace identifiers available in the current user’s shell.",
        ),
        (
            "get_communication_context",
            "Retrieve verified linked customer communication thread identifiers and sender/recipient suffix.",
        ),
        (
            "get_next_followup_customer",
            "Retrieve the next due authorized follow-up on the actor’s own queue. Not a dial reservation.",
        ),
        (
            "get_my_workday",
            "For prioritization, combine this queue with get_recovery_opportunities and distinguish deadlines from suggestions. Read the current agent’s own open appointments and scheduled follow-ups without selecting a customer. Seven-day appointment window; no appointment mutation authority.",
        ),
        (
            "get_recovery_opportunities",
            "Read possible unfinished preparations and saved quotes for the current agent to review. Not a dial reservation, application submission or permission to contact.",
        ),
        ("get_customer_summary", "Read summary of the explicitly resolved customer."),
        (
            "get_upcoming_appointments",
            "Read the resolved customer’s upcoming authorized appointments.",
        ),
        (
            "get_pending_followups",
            "Read the resolved customer’s authorized open follow-up obligations.",
        ),
        (
            "get_policy_status",
            "Read the resolved customer’s authorized policy lifecycle status.",
        ),
        ("get_latest_quote", "Retrieve latest authorized saved quote."),
        ("get_application_status", "Retrieve latest authorized application status."),
        (
            "get_application_drafts",
            "Read application drafts, not submitted applications.",
        ),
        ("get_policy_intents", "Read authorized issuance follow-up intents."),
        (
            "get_recent_conversations",
            "Retrieve recent verified conversation context for the selected customer. Ground coaching in specific returned evidence. Do not assume a transcript exists or infer motives.",
        ),
        (
            "get_agent_performance",
            "For personal results, conversion or coaching, retrieve the current actor’s performance. State each returned reporting window (today or last7Days). Use only returned inbound closing figures with numerator and denominator. Disclose missing evidence and small samples. Never infer causes from totals or treat quotes and applications as linked conversions.",
        ),
        ("get_arena_progress", "Retrieve current actor's weekly Arena progress."),
        (
            "get_workflow_status",
            "Retrieve current workflow approval and durable operation status.",
        ),
        (
            "get_execution_results",
            "Read verified execution receipts; speak success only when confirmed.",
        ),
    ]
    return [
        *[(name, description, {}, []) for name, description in reads],
        (
            "search_help",
            "Search the authorized Help Center catalog; use concise search terms.",
            {"query": {"type": "string"}},
            ["query"],
        ),
        (
            "get_help_reference",
            "Retrieve an exact authorized article and optional section from search results and offer its native link.",
            {"articleId": {"type": "string"}, "sectionId": {"type": "string"}},
            ["articleId"],
        ),
        (
            "propose_navigation",
            "Offer a native user-opened workspace link. Use only a returned destination. useCustomer applies only to quote and customers.",
            {
                "destination": {
                    "type": "string",
                    "enum": [
                        "today",
                        "workspace",
                        "followups",
                        "quote",
                        "applications",
                        "customers",
                        "messages",
                        "calls",
                        "performance",
                        "arena",
                        "playbook",
                        "account",
                        "help",
                        "product",
                        "dialer",
                    ],
                },
                "useCustomer": {"type": "boolean"},
            },
            ["destination"],
        ),
        (
            "prepare_communication",
            "Preview a customer SMS or email. Never transmits. Include exact content in a communication workflow step if sending is requested. Use a verified conversation ID. Subject is required only for EMAIL; omit for SMS.",
            {
                "channel": {"type": "string", "enum": ["SMS", "EMAIL"]},
                "conversationId": {"type": "string"},
                "body": {"type": "string"},
                "subject": {"type": "string"},
            },
            ["channel", "conversationId", "body"],
        ),
        (
            "search_customers",
            "Search authorized customers by exact full name or telephone number. A server exactMatch for the explicitly requested identifier may be resolved; otherwise ask the user to choose.",
            {"name": {"type": "string"}},
            ["name"],
        ),
        (
            "resolve_customer",
            "Select an authorized customer ID from current search after explicit user selection or a server exactMatch for the user's explicitly requested full name or phone.",
            {"customerId": {"type": "string"}},
            ["customerId"],
        ),
        (
            "resolve_schedule",
            "Resolve an unambiguous future local wall time. Supply either localDate YYYY-MM-DD or relativeDays (tomorrow=1), and explicit hour/minute. Specify IANA timezone if different from browser timezone. Use returned dueAt in a proposal.",
            {
                "localDate": {"type": "string"},
                "relativeDays": {"type": "integer", "minimum": 0, "maximum": 365},
                "hour": {"type": "integer", "minimum": 0, "maximum": 23},
                "minute": {"type": "integer", "minimum": 0, "maximum": 59},
                "timeZone": {"type": "string"},
            },
            ["hour", "minute"],
        ),
        (
            "propose_workflow",
            "Prepare ordered validated steps for visual review. No direct mutations. For prepare then deferred, put prepare first. Deferred requires explicit purpose and elapsed offsetMinutes and exact draft/application ID or preceding prepare. For communication use verified conversation ID and exact content. Dial is a specific-customer call for human approval, never model initiated. Omit unrelated fields.",
            {"steps": _STEPS},
            ["steps"],
        ),
        (
            "revise_workflow",
            "For corrections, read get_workflow_status first. Preserve unchanged steps, resolve any new time with resolve_schedule, then replace an unapproved proposal, with current revision and complete intended steps. Never revise an approved plan.",
            {"steps": _STEPS, "revision": {"type": "integer", "minimum": 0}},
            ["steps", "revision"],
        ),
    ]


async def invoke_quantum_tool(engine, organization_id, tool_name, arguments):
    context = engine._call_context_vars
    if context.get("quantum_internal_session") is not True or tool_name not in {
        d[0] for d in tool_definitions()
    }:
        return {"status": "error", "message": "Tool unavailable"}
    return await gateway_request(
        context.get("quantum_session_id"),
        organization_id,
        engine._workflow_run_id,
        tool_name,
        arguments,
    )


async def gateway_request(session_id, organization_id, run_id, tool_name, arguments):
    base = os.environ.get("QUANTUM_NETENROLL_GATEWAY_URL", "")
    secret = os.environ.get("QUANTUM_DOGRAH_GATEWAY_SECRET", "")
    workflow_id = os.environ.get("QUANTUM_INTERNAL_WORKFLOW_ID", "")
    configured_org = os.environ.get("QUANTUM_INTERNAL_ORGANIZATION_ID", "")
    try:
        url = urlsplit(base)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.path not in ("", "/")
            or url.query
            or url.fragment
            or len(secret) < 32
            or str(organization_id) != configured_org
        ):
            raise ValueError("gateway configuration")
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            response = await client.post(
                base.rstrip("/") + "/api/quantum-dograh/tool",
                headers={"X-Quantum-Service": secret},
                json={
                    "sessionId": session_id,
                    "organizationId": organization_id,
                    "workflowId": int(workflow_id),
                    "runId": run_id,
                    "call": {"tool": tool_name, "args": arguments},
                },
            )
        if response.status_code >= 400:
            body = response.json()
            return {
                "status": "error",
                "message": str(body.get("error", {}).get("message", "Request refused"))[
                    :300
                ],
            }
        return {"status": "ok", "data": response.json()["data"]}
    except (ValueError, KeyError, TypeError, AttributeError, httpx.HTTPError):
        return {
            "status": "error",
            "message": "Authorized operational gateway unavailable. Do not claim success.",
        }
