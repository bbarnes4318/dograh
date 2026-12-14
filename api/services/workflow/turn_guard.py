"""Conservative evidence checks for rejection and opt-out routes.

This is a deterministic veto, not a general intent classifier. An ambiguous
utterance must never be promoted to a do-not-call request by a model tool call.
"""

import re

WAIT_ANNOUNCEMENT = (
    r"^\s*i(?:['’]ll| will) wait for your (?:response|answer|reply)"
    r"(?: before moving forward)?[.!]?\s*$"
)

_DNC_ROUTE = re.compile(r"\b(dnc|do not call|opt out|suppression)\b")
_NEGATIVE = re.compile(
    r"\b(declin\w*|reject\w*|not interested|uninterested|hostile|"
    r"refus\w*|no thanks|negative|hang up)\b"
)
_CLOSING = re.compile(r"\b(end call|sorry to bother)\b")
_OPT_OUT = re.compile(
    r"\b(do not call|don['’]?t call|stop calling|remove me|take me off|"
    r"no more (?:phone )?calls|stop (?:contacting|phoning)|opt me out|opt out|"
    r"don['’]?t (?:contact|phone)|leave me alone|put me on (?:your |the )?dnc|"
    r"no me llam(?:es|en)|dejen? de llamarme|no quiero más llamadas|"
    r"qu[ií]tenme de (?:su|la) lista)\b"
)
_EXPLICIT_END = re.compile(
    r"\b(?:please\s+hang up|hang up now|end (?:the |this )?call|goodbye|"
    r"tengo que colgar|adi[oó]s)\b"
)
_DECLINE = re.compile(
    r"^(?:(?:i['’]m|i am)\s+)?(?:not interested|no thanks|no thank you|no|"
    r"no (?:estoy interesado|me interesa|gracias))[.!]?$"
)
_INTEREST = re.compile(
    r"\b(details?|more|pricing|price|information|interested|how|what|repeat|"
    r"sure|maybe|already buy|hear you|tell me|send me|"
    r"detalles|precio|informaci[oó]n|interesa|expl[ií]queme|"
    r"c[oó]mo|cu[aá]nto)\b|\?"
)
_CONTRAST = re.compile(r"\b(but|however|instead|pero|sin embargo)\b")
_QUOTED_OR_HYPOTHETICAL = re.compile(
    r"\b(?:if i (?:say|said)|what if|what does|how (?:do|can) i|"
    r"you (?:said|say)|did you say|si (?:digo|dijera))\b"
)


def latest_user_text(messages) -> str:
    """Use the latest user message only; never use an assistant's own words."""
    for message in reversed(messages or []):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, list):
                content = " ".join(
                    str(part.get("text", ""))
                    for part in content
                    if isinstance(part, dict)
                )
            return content.lower().strip() if isinstance(content, str) else ""
    return ""


def unsupported_terminal(messages, route: str) -> bool:
    """Veto unsupported rejection/DNC decisions; leave other end routes alone.

    Explicit opt-outs take priority over buying interest. Ordinary declines
    are not evidence of a DNC request. Questions and mixed statements require
    clarification rather than a rejection transition.
    """
    route = route.lower().replace("_", " ").replace("-", " ")
    dnc = bool(_DNC_ROUTE.search(route))
    rejection = bool(_NEGATIVE.search(route))
    closing = bool(_CLOSING.search(route))
    if not (dnc or rejection or closing):
        return False

    text = latest_user_text(messages)
    hypothetical = bool(_QUOTED_OR_HYPOTHETICAL.search(text))
    if not hypothetical and _OPT_OUT.search(text):
        return False
    if dnc:
        return True
    if not hypothetical and (_EXPLICIT_END.search(text) or _DECLINE.fullmatch(text)):
        return False
    if rejection:
        return True
    return bool(_INTEREST.search(text) or _CONTRAST.search(text))
