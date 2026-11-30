"""Real-time participatory metacognition over explicit, observable agent state.

This is a synchronous, harness-mediated session kernel. It does not run an agent,
schedule work, expose private reasoning, or claim that an intervention helped.
Durable retention and effectiveness measurement are explicit downstream bindings.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from hashlib import sha256
from typing import Any, Protocol


class InterloperError(RuntimeError):
    pass


class AuthorityDenied(InterloperError):
    pass


class StaleObservation(InterloperError):
    pass


class InvalidSessionState(InterloperError):
    pass


class UnsafeObservation(InterloperError):
    pass


class InterventionKind(StrEnum):
    REDIRECT = "redirect"
    PAUSE = "pause"
    RESUME = "resume"
    REPRIORITISE = "reprioritise"
    CONSTRAIN = "constrain"
    STOP = "stop"


class InterventionStatus(StrEnum):
    PROPOSED = "proposed"
    DELIVERED = "delivered"
    ACKNOWLEDGED = "acknowledged"
    APPLIED = "applied"
    REJECTED = "rejected"
    EXPIRED = "expired"
    UNKNOWN = "unknown"


ALLOWED_OBSERVATIONS = frozenset(
    {"decision", "tool_call", "execution_state", "metric", "strategy_summary", "acknowledgement"}
)
FORBIDDEN_OBSERVATIONS = frozenset({"private_reasoning", "chain_of_thought", "hidden_reasoning"})


def now_utc() -> datetime:
    return datetime.now(UTC)


def digest(value: dict[str, Any]) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(raw.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Observation:
    id: str
    session_id: str
    sequence: int
    kind: str
    summary: str
    payload: dict[str, Any]
    state_digest: str
    previous_digest: str
    recorded_at: str
    intervention_id: str | None = None


@dataclass(frozen=True, slots=True)
class Intervention:
    id: str
    session_id: str
    idempotency_key: str
    kind: InterventionKind
    instruction: str
    rationale: str | None
    observed_state_digest: str
    pre_intervention_plan: str | None
    status: InterventionStatus
    revised_strategy: str | None = None
    outcome: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class Event:
    event_id: str
    session_id: str
    sequence: int
    kind: str
    recorded_at: str
    payload: dict[str, Any]
    parent_event_ids: tuple[str, ...]


class Harness(Protocol):
    """Existing execution harness boundary; implementations control checkpoints."""

    def deliver(self, intervention: Intervention) -> bool:
        """Return True only when the intervention reached a supported checkpoint."""
        ...

    def pause(self) -> bool: ...

    def resume(self) -> bool: ...

    def stop(self) -> bool: ...


class InterloperSession:
    def __init__(
        self,
        run_ref: str,
        observer_id: str,
        harness: Harness,
        *,
        clock: Callable[[], datetime] = now_utc,
    ):
        if not run_ref.strip() or not observer_id.strip():
            raise ValueError("run_ref and observer_id are required")
        self.id = str(uuid.uuid4())
        self.run_ref = run_ref
        self.observer_id = observer_id
        self.harness = harness
        self.clock = clock
        self.monitoring_acknowledged = False
        self.paused = False
        self.stopped = False
        self.observations: list[Observation] = []
        self.interventions: dict[str, Intervention] = {}
        self.events: list[Event] = []
        self.listener_errors: list[str] = []
        self._listeners: list[Callable[[Event], None]] = []
        self._keys: dict[str, str] = {}
        self._lock = threading.RLock()
        self._state_digest = digest({"session_id": self.id, "run_ref": run_ref, "genesis": True})
        self._emit("SESSION_OPENED", {"run_ref": run_ref, "observer_id": observer_id, "authority": "observe_and_steer"})

    @property
    def state_digest(self) -> str:
        with self._lock:
            return self._state_digest

    def subscribe(self, listener: Callable[[Event], None]) -> None:
        with self._lock:
            self._listeners.append(listener)

    def acknowledge_monitoring(self, agent_id: str) -> None:
        if not agent_id.strip():
            raise ValueError("agent_id is required")
        with self._lock:
            self._require_open()
            self.monitoring_acknowledged = True
            self._emit("MONITORING_ACKNOWLEDGED", {"agent_id": agent_id})

    def observe(
        self,
        kind: str,
        summary: str,
        payload: dict[str, Any] | None = None,
        *,
        intervention_id: str | None = None,
    ) -> Observation:
        if kind in FORBIDDEN_OBSERVATIONS or kind not in ALLOWED_OBSERVATIONS:
            raise UnsafeObservation(f"observation kind is not exposable: {kind}")
        if not summary.strip():
            raise ValueError("an explicit observation summary is required")
        payload = payload or {}
        with self._lock:
            self._require_open()
            if self.paused and kind not in {"execution_state", "metric", "acknowledgement"}:
                raise InvalidSessionState("agent work cannot advance while paused")
            if intervention_id is not None:
                intervention = self.interventions.get(intervention_id)
                if intervention is None or intervention.status != InterventionStatus.ACKNOWLEDGED:
                    raise InvalidSessionState("applied observation requires an acknowledged intervention")
            previous = self._state_digest
            sequence = len(self.observations) + 1
            state_digest = digest(
                {
                    "previous": previous,
                    "sequence": sequence,
                    "kind": kind,
                    "summary": summary,
                    "payload": payload,
                    "intervention_id": intervention_id,
                }
            )
            observation = Observation(
                id=str(uuid.uuid4()), session_id=self.id, sequence=sequence, kind=kind, summary=summary,
                payload=payload, state_digest=state_digest, previous_digest=previous,
                recorded_at=self.clock().isoformat(), intervention_id=intervention_id,
            )
            self.observations.append(observation)
            self._state_digest = state_digest
            if intervention_id is not None:
                current = self.interventions[intervention_id]
                self.interventions[intervention_id] = Intervention(
                    **{**asdict(current), "status": InterventionStatus.APPLIED}
                )
            self._emit(
                "OBSERVATION_RECORDED",
                {"observation_id": observation.id, "kind": kind, "state_digest": state_digest},
            )
            return observation

    def intervene(
        self,
        principal: str,
        kind: InterventionKind,
        instruction: str,
        observed_state_digest: str,
        idempotency_key: str,
        *,
        rationale: str | None = None,
    ) -> Intervention:
        if principal != self.observer_id:
            raise AuthorityDenied("only the authenticated session observer may intervene")
        if not instruction.strip() or not idempotency_key.strip():
            raise ValueError("instruction and idempotency_key are required")
        kind = InterventionKind(kind)
        with self._lock:
            if idempotency_key in self._keys:
                existing = self.interventions[self._keys[idempotency_key]]
                if (
                    existing.kind != kind
                    or existing.instruction != instruction
                    or existing.observed_state_digest != observed_state_digest
                ):
                    raise InterloperError("idempotency key was already used for a different intervention")
                return existing
            self._require_open()
            if not self.monitoring_acknowledged:
                raise InvalidSessionState("agent must acknowledge the monitoring environment first")
            if observed_state_digest != self._state_digest:
                self._emit("INTERVENTION_REFUSED", {"reason": "STALE_OBSERVATION", "kind": kind})
                raise StaleObservation("observe the current state before intervening")
            if self.paused and kind not in {InterventionKind.RESUME, InterventionKind.STOP}:
                raise InvalidSessionState("a paused session accepts resume or stop only")
            pre_plan = next(
                (o.summary for o in reversed(self.observations) if o.kind == "strategy_summary"), None
            )
            intervention = Intervention(
                id=str(uuid.uuid4()), session_id=self.id, idempotency_key=idempotency_key, kind=kind,
                instruction=instruction, rationale=rationale, observed_state_digest=observed_state_digest,
                pre_intervention_plan=pre_plan, status=InterventionStatus.PROPOSED,
            )
            accepted = self._deliver_to_harness(intervention)
            status = InterventionStatus.DELIVERED if accepted else InterventionStatus.PROPOSED
            if kind == InterventionKind.STOP:
                # A failed remote stop is UNKNOWN, never permission to continue locally.
                self.stopped = True
                status = InterventionStatus.APPLIED if accepted else InterventionStatus.UNKNOWN
            elif kind == InterventionKind.PAUSE:
                # Fail safe: local work is blocked while remote pause state is uncertain.
                self.paused = True
                status = InterventionStatus.APPLIED if accepted else InterventionStatus.UNKNOWN
            elif kind == InterventionKind.RESUME:
                self.paused = not accepted
                status = InterventionStatus.APPLIED if accepted else InterventionStatus.UNKNOWN
            intervention = Intervention(**{**asdict(intervention), "status": status})
            self.interventions[intervention.id] = intervention
            self._keys[idempotency_key] = intervention.id
            self._emit(
                "INTERVENTION_DELIVERED" if accepted else "INTERVENTION_PENDING",
                asdict(intervention),
                parent_ids=(self.events[-1].event_id,) if self.events else (),
            )
            return intervention

    def acknowledge(self, intervention_id: str, revised_strategy: str) -> Intervention:
        if not revised_strategy.strip():
            raise ValueError("an explicit revised strategy summary is required")
        with self._lock:
            self._require_open()
            intervention = self._intervention(intervention_id)
            if intervention.status != InterventionStatus.DELIVERED:
                raise InvalidSessionState("only a delivered steering intervention can be acknowledged")
            if intervention.kind in {InterventionKind.PAUSE, InterventionKind.RESUME, InterventionKind.STOP}:
                raise InvalidSessionState("control transitions are applied by the harness, not agent acknowledgement")
            updated = Intervention(
                **{**asdict(intervention), "status": InterventionStatus.ACKNOWLEDGED, "revised_strategy": revised_strategy}
            )
            self.interventions[intervention_id] = updated
            self._emit("INTERVENTION_ACKNOWLEDGED", {"intervention_id": intervention_id, "revised_strategy": revised_strategy})
            return updated

    def record_outcome(self, intervention_id: str, outcome: dict[str, Any]) -> Intervention:
        if "effectiveness" in outcome and outcome["effectiveness"] not in {
            "improved", "regressed", "unchanged", "inconclusive", "unmeasured"
        }:
            raise ValueError("unknown effectiveness outcome")
        with self._lock:
            intervention = self._intervention(intervention_id)
            if intervention.status != InterventionStatus.APPLIED:
                raise InvalidSessionState("outcome requires an applied intervention")
            updated = Intervention(**{**asdict(intervention), "outcome": outcome})
            self.interventions[intervention_id] = updated
            self._emit("INTERVENTION_OUTCOME_RECORDED", {"intervention_id": intervention_id, "outcome": outcome})
            return updated

    def replay_case(self, intervention_id: str) -> dict[str, Any]:
        with self._lock:
            intervention = self._intervention(intervention_id)
            target_sequence = next(
                (o.sequence for o in self.observations if o.state_digest == intervention.observed_state_digest),
                0,
            )
            before = [asdict(o) for o in self.observations if o.sequence <= target_sequence]
            after = [asdict(o) for o in self.observations if o.intervention_id == intervention_id]
            case = {
                "schema": "eidolon.intervention-replay.v1",
                "session_id": self.id,
                "run_ref": self.run_ref,
                "intervention": asdict(intervention),
                "before_observations": before,
                "after_observations": after,
                "scientific_verdict": "unmeasured" if intervention.outcome is None else intervention.outcome.get(
                    "effectiveness", "unmeasured"
                ),
            }
            case["case_digest"] = digest(case)
            return case

    def _deliver_to_harness(self, intervention: Intervention) -> bool:
        if intervention.kind == InterventionKind.PAUSE:
            return self.harness.pause() is True
        if intervention.kind == InterventionKind.RESUME:
            return self.harness.resume() is True
        if intervention.kind == InterventionKind.STOP:
            return self.harness.stop() is True
        return self.harness.deliver(intervention) is True

    def _intervention(self, intervention_id: str) -> Intervention:
        try:
            return self.interventions[intervention_id]
        except KeyError as exc:
            raise InterloperError(f"unknown intervention: {intervention_id}") from exc

    def _require_open(self) -> None:
        if self.stopped:
            raise InvalidSessionState("session is stopped")

    def _emit(self, kind: str, payload: dict[str, Any], parent_ids: tuple[str, ...] = ()) -> Event:
        event = Event(
            event_id=str(uuid.uuid4()), session_id=self.id, sequence=len(self.events) + 1, kind=kind,
            recorded_at=self.clock().isoformat(), payload=payload, parent_event_ids=parent_ids,
        )
        self.events.append(event)
        for listener in tuple(self._listeners):
            try:
                listener(event)
            except Exception as exc:  # noqa: BLE001 — sinks cannot corrupt execution state
                self.listener_errors.append(f"{type(exc).__name__}: {exc}")
        return event
