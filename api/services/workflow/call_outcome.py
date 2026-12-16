"""Resolve structured call outcomes consistently at hangup and report time."""

import re

_NEGATIVE = (
    "removal_requested",
    "dnc",
    "wrong_number",
    "hostile",
    "declined",
    "not_interested",
    "busy",
)
_READY = {
    "cpa_callback_requested": "cpa_callback_ready",
    "cpa_info_requested": "cpa_email_ready",
}


def resolve_outcome(context: dict, disposition: str | None = None) -> str | None:
    extracted = context.get("extracted_variables")
    fields = {**extracted, **context} if isinstance(extracted, dict) else context
    reasons = {
        str(value).strip().lower().replace(" ", "_")
        for value in (
            disposition,
            fields.get("call_disposition"),
            fields.get("end_reason"),
        )
        if value
    }

    def enabled(key):
        return str(fields.get(key)).strip().lower() in {"true", "yes", "1"}

    if "do_not_call" in reasons or enabled("do_not_call"):
        return "dnc"
    for key in (
        "machine_answer",
        "voicemail",
        "voicemail_detected",
        "answering_bot",
        *_NEGATIVE,
    ):
        if key in reasons or enabled(key):
            return key
    for key, flag in _READY.items():
        if key in reasons or enabled(flag):
            return key
    for key in ("cpa_email", "email", "captured_email", "email_address"):
        if re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", str(fields.get(key, "")).strip()):
            return "cpa_info_requested"
    return None
