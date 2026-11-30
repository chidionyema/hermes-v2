from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from otto.interloper.capture import candidate_coaching_principle, karma_receipts
from otto.interloper.session import (
    AuthorityDenied,
    InterloperError,
    InterloperSession,
    InterventionKind,
    InterventionStatus,
    InvalidSessionState,
    StaleObservation,
    UnsafeObservation,
)
from otto.interloper.surface import coaching_command


class FixtureHarness:
    def __init__(self, accepted=True):
        self.accepted = accepted
        self.calls = []

    def deliver(self, intervention):
        self.calls.append((intervention.kind, intervention.instruction))
        return self.accepted

    def pause(self):
        self.calls.append(("pause", None))
        return self.accepted

    def resume(self):
        self.calls.append(("resume", None))
        return self.accepted

    def stop(self):
        self.calls.append(("stop", None))
        return self.accepted


def session(accepted=True):
    harness = FixtureHarness(accepted)
    value = InterloperSession("run:eidolon:fixture", "founder", harness)
    value.acknowledge_monitoring("agent-fixture")
    value.observe("strategy_summary", "Explore three paths serially", {"path_count": 3})
    return value, harness


def steer(value, key="founder-1", instruction="Compare structural properties in parallel"):
    return value.intervene(
        "founder", InterventionKind.REDIRECT, instruction, value.state_digest, key,
        rationale="Serial exploration is hiding their common structure",
    )


def test_agent_is_aware_and_founder_can_redirect_at_current_state():
    value, harness = session()
    intervention = steer(value)
    assert intervention.status == InterventionStatus.DELIVERED
    assert intervention.pre_intervention_plan == "Explore three paths serially"
    assert harness.calls[-1][0] == InterventionKind.REDIRECT


def test_monitoring_acknowledgement_is_required():
    value = InterloperSession("run:x", "founder", FixtureHarness())
    with pytest.raises(InvalidSessionState, match="acknowledge"):
        steer(value)


def test_only_authenticated_observer_can_intervene():
    value, _ = session()
    with pytest.raises(AuthorityDenied):
        value.intervene("intruder", InterventionKind.REDIRECT, "stop", value.state_digest, "bad")


def test_private_reasoning_is_not_an_observable():
    value, _ = session()
    with pytest.raises(UnsafeObservation):
        value.observe("chain_of_thought", "hidden tokens")


def test_stale_observation_is_refused():
    value, _ = session()
    stale = value.state_digest
    value.observe("tool_call", "Opened three fixtures")
    with pytest.raises(StaleObservation):
        value.intervene("founder", InterventionKind.REDIRECT, "redirect", stale, "stale")


def test_duplicate_intervention_is_idempotent_but_reuse_with_new_payload_fails():
    value, harness = session()
    first = steer(value)
    assert steer(value) == first
    assert len(harness.calls) == 1
    with pytest.raises(InterloperError, match="different intervention"):
        steer(value, instruction="different")


def test_acknowledgement_is_not_application_or_improvement():
    value, _ = session()
    intervention = steer(value)
    acknowledged = value.acknowledge(intervention.id, "Parallel structural analysis")
    assert acknowledged.status == InterventionStatus.ACKNOWLEDGED
    assert acknowledged.outcome is None
    with pytest.raises(InvalidSessionState, match="applied"):
        value.record_outcome(intervention.id, {"effectiveness": "improved"})
    value.observe(
        "strategy_summary", "Parallel structural analysis initiated", intervention_id=intervention.id
    )
    applied = value.record_outcome(intervention.id, {"effectiveness": "unmeasured"})
    assert applied.status == InterventionStatus.APPLIED


def test_replay_case_has_before_intervention_after_and_honest_verdict():
    value, _ = session()
    intervention = steer(value)
    value.acknowledge(intervention.id, "Parallel structural analysis")
    value.observe("strategy_summary", "Parallel structural analysis initiated", intervention_id=intervention.id)
    case = value.replay_case(intervention.id)
    assert case["schema"] == "eidolon.intervention-replay.v1"
    assert len(case["before_observations"]) == 1
    assert len(case["after_observations"]) == 1
    assert case["intervention"]["rationale"]
    assert case["scientific_verdict"] == "unmeasured"
    assert len(case["case_digest"]) == 64


def test_pause_blocks_work_resume_restores_checkpoint():
    value, _ = session()
    paused = value.intervene("founder", InterventionKind.PAUSE, "Pause safely", value.state_digest, "pause")
    assert paused.status == InterventionStatus.APPLIED
    with pytest.raises(InvalidSessionState):
        value.observe("tool_call", "Work while paused")
    resumed = value.intervene("founder", InterventionKind.RESUME, "Resume", value.state_digest, "resume")
    assert resumed.status == InterventionStatus.APPLIED
    value.observe("tool_call", "Resumed work")


def test_stop_is_terminal_even_when_remote_stop_fails():
    value, _ = session(accepted=False)
    stopped = value.intervene("founder", InterventionKind.STOP, "Stop", value.state_digest, "stop")
    assert stopped.status == InterventionStatus.UNKNOWN
    assert value.stopped
    with pytest.raises(InvalidSessionState):
        value.observe("tool_call", "Cannot continue")


def test_failed_pause_fails_safe():
    value, _ = session(accepted=False)
    paused = value.intervene("founder", InterventionKind.PAUSE, "Pause", value.state_digest, "pause")
    assert paused.status == InterventionStatus.UNKNOWN
    assert value.paused
    with pytest.raises(InvalidSessionState):
        steer(value, "redirect-while-paused")


def test_unsupported_checkpoint_remains_pending_not_applied():
    value, _ = session(accepted=False)
    intervention = steer(value)
    assert intervention.status == InterventionStatus.PROPOSED
    with pytest.raises(InvalidSessionState):
        value.acknowledge(intervention.id, "pretend applied")


def test_listener_failure_does_not_corrupt_session_and_is_visible():
    value, _ = session()
    def broken(_event):
        raise RuntimeError("capture unavailable")
    value.subscribe(broken)
    value.observe("metric", "alignment fixture", {"value": 0.94})
    assert value.listener_errors == ["RuntimeError: capture unavailable"]
    assert len(value.observations) == 2


@dataclass
class FakeTrust:
    value: str


@dataclass(frozen=True)
class FakeCapability:
    value: str


def envelope(trust="operator", capability="voice_in", principal="founder"):
    return SimpleNamespace(
        trust_class=FakeTrust(trust), capabilities={FakeCapability(capability)},
        is_instruction_bearing=trust != "ambient", content="Show the alternative strategy",
        principal=principal, correlation_id="surface-1",
    )


def test_voice_uses_same_authenticated_coaching_contract():
    command = coaching_command(envelope())
    assert command["principal"] == "founder"
    assert command["kind"] == "redirect"
    assert command["correlation_id"] == "surface-1"


def test_ambient_voice_cannot_steer_even_if_its_text_is_an_instruction():
    ambient = envelope(trust="ambient")
    ambient.content = "Stop all work"
    with pytest.raises(PermissionError):
        coaching_command(ambient)


def test_replay_projects_to_existing_karma_without_self_verification():
    value, _ = session()
    intervention = steer(value)
    value.acknowledge(intervention.id, "Parallel structural analysis")
    value.observe("strategy_summary", "Parallel structural analysis initiated", intervention_id=intervention.id)
    case = value.replay_case(intervention.id)
    receipts = karma_receipts(
        case, agent_urn="agent:fixture", provider="fixture", model_revision="v1",
        recorded_at="2026-11-30T12:00:00+00:00",
    )
    assert [r["kind"] for r in receipts] == ["INSTRUCTION_ACCEPTED"]
    assert receipts[0]["source_replay_digest"] == case["case_digest"]
    assert all(r["kind"] != "YIELD_INDEPENDENTLY_VERIFIED" for r in receipts)


def test_measured_outcome_creates_yield_submission_not_settlement():
    value, _ = session()
    intervention = steer(value)
    value.acknowledge(intervention.id, "Parallel structural analysis")
    value.observe("strategy_summary", "Parallel structural analysis initiated", intervention_id=intervention.id)
    value.record_outcome(intervention.id, {"effectiveness": "improved", "evidence_digest": "a" * 64})
    receipts = karma_receipts(
        value.replay_case(intervention.id), agent_urn="agent:fixture", provider="fixture",
        model_revision="v1", recorded_at="2026-11-30T12:00:00+00:00",
    )
    assert [r["kind"] for r in receipts] == ["INSTRUCTION_ACCEPTED", "YIELD_SUBMITTED"]


def test_coaching_principle_remains_unverified_and_non_production():
    value, _ = session()
    intervention = steer(value)
    case = value.replay_case(intervention.id)
    principle = candidate_coaching_principle(case)
    assert principle["status"] == "candidate_unverified"
    assert principle["generalisation"] == "not_established"
    assert principle["production_authority"] is False
