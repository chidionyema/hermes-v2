"""Projection of replay cases into existing KARMA obligation receipts.

No new event store and no self-grading: the caller persists these receipts through
its existing durable QUAD/FLOW path and supplies KARMA's external verifier.
"""

from __future__ import annotations

import uuid
from hashlib import sha256
from typing import Any


def _digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def karma_receipts(
    case: dict[str, Any],
    *,
    agent_urn: str,
    provider: str,
    model_revision: str,
    recorded_at: str,
) -> list[dict[str, Any]]:
    if case.get("schema") != "eidolon.intervention-replay.v1" or not case.get("case_digest"):
        raise ValueError("a digest-bearing Eidolon intervention replay case is required")
    intervention = case["intervention"]
    instruction_id = intervention["id"]
    accepted_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"interloper-accepted:{instruction_id}"))
    expected = _digest(
        (intervention.get("pre_intervention_plan") or "")
        + "\n"
        + intervention["instruction"]
        + "\n"
        + (intervention.get("revised_strategy") or "")
    )
    accepted = {
        "event_id": accepted_id,
        "kind": "INSTRUCTION_ACCEPTED",
        "recorded_at": recorded_at,
        "parent_event_ids": [],
        "instruction_id": instruction_id,
        "agent_urn": agent_urn,
        "provider": provider,
        "model_revision": model_revision,
        "generation": "interloper-v1",
        "expected_outcome_digest": expected,
        "source_replay_digest": case["case_digest"],
    }
    receipts = [accepted]
    outcome = intervention.get("outcome") or {}
    evidence_digest = outcome.get("evidence_digest")
    if evidence_digest:
        submitted_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"interloper-yield:{instruction_id}"))
        receipts.append(
            {
                "event_id": submitted_id,
                "kind": "YIELD_SUBMITTED",
                "recorded_at": recorded_at,
                "parent_event_ids": [accepted_id],
                "instruction_id": instruction_id,
                "agent_urn": agent_urn,
                "provider": provider,
                "model_revision": model_revision,
                "generation": "interloper-v1",
                "evidence_digest": evidence_digest,
                "effectiveness": outcome.get("effectiveness", "unmeasured"),
                "source_replay_digest": case["case_digest"],
            }
        )
    return receipts


def candidate_coaching_principle(case: dict[str, Any]) -> dict[str, Any]:
    """Extract a research candidate; never a verified or autonomous capability."""
    intervention = case["intervention"]
    return {
        "schema": "eidolon.coaching-principle-candidate.v1",
        "source_case_digest": case["case_digest"],
        "trigger_strategy": intervention.get("pre_intervention_plan"),
        "intervention_kind": intervention["kind"],
        "intervention_instruction": intervention["instruction"],
        "intervention_rationale": intervention.get("rationale"),
        "revised_strategy": intervention.get("revised_strategy"),
        "observed_effectiveness": (intervention.get("outcome") or {}).get("effectiveness", "unmeasured"),
        "status": "candidate_unverified",
        "generalisation": "not_established",
        "production_authority": False,
    }
