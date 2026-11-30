"""Otto surface adapter for text or voice coaching commands.

Voice transcription happens in the existing surface binding. This boundary accepts
only authenticated OPERATOR envelopes; ambient audio can never steer execution.
"""

from __future__ import annotations

from typing import Any

from otto.interloper.session import InterventionKind


def coaching_command(envelope: Any) -> dict[str, str]:
    trust = getattr(envelope.trust_class, "value", envelope.trust_class)
    capabilities = {getattr(c, "value", c) for c in envelope.capabilities}
    if trust != "operator" or not envelope.is_instruction_bearing:
        raise PermissionError("Interloper requires an authenticated OPERATOR envelope")
    if not ({"text", "voice_in"} & capabilities):
        raise PermissionError("surface cannot carry coaching text or voice input")
    if not envelope.content.strip():
        raise ValueError("coaching instruction is empty")
    return {
        "principal": envelope.principal or "",
        "kind": InterventionKind.REDIRECT.value,
        "instruction": envelope.content.strip(),
        "correlation_id": envelope.correlation_id,
    }
