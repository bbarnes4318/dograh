"""Conservative evidence checks for English rejection routes."""

import re

WAIT_ANNOUNCEMENT = (
    r"^\s*i(?:['’]ll| will) wait for your (?:response|answer|reply)"
    r"(?: before moving forward)?[.!]?\s*$"
)

_NEGATIVE = re.compile(
    r"\b(declin\w*|reject\w*|not interested|uninterested|hostile|dnc|do not call|"
    r"opt out|refus\w*|no thanks|negative|hang up|end call|sorry to bother)\b"
)
_STOP = re.compile(
    r"\b(do not call|don['’]?t call|stop calling|remove me|take me off|"
    r"no more (?:phone )?calls|stop (?:contacting|phoning)|opt me out|opt out|"
    r"don['’]?t (?:contact|phone)|leave me alone|put me on (?:your |the )?dnc|"
    r"hang up|end (?:the |this )?call|goodbye|not interested|no thanks|no thank you)\b"
)
_INTEREST = re.compile(
    r"\b(details?|more|pricing|price|information|interested|how|what|repeat|"
    r"sure|maybe|already buy|hear you|tell me|send me)\b|\?"
)


def unsupported_terminal(messages, route: str) -> bool:
    """Use the latest user message only. Never infer consent from an older turn."""
    for message in reversed(messages or []):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, list):
                content = " ".join(
                    str(part.get("text", ""))
                    for part in content
                    if isinstance(part, dict)
                )
            text = content.lower().strip() if isinstance(content, str) else ""
            if _STOP.search(text) or text.rstrip(".!") == "no":
                return False
            return bool(
                _INTEREST.search(text)
                and _NEGATIVE.search(route.lower().replace("_", " "))
            )
    return False
