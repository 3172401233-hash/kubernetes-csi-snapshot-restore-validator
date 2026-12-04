# -*- coding: utf-8 -*-
"""Explicit finite state machine for a CSI snapshot restore.

The reconciler replays observed milestone events through this machine so the
reported lifecycle state is always the result of legal transitions rather
than ad-hoc flag stacking. The machine is pure and has no Kubernetes
dependency.
"""

from __future__ import annotations

from enum import Enum
from typing import Dict, List, Optional


class RestoreState(str, Enum):
    INIT = "init"
    SNAPSHOT_RESOLVED = "snapshot_resolved"
    SNAPSHOT_READY = "snapshot_ready"
    PVC_BOUND = "pvc_bound"
    VOLUME_READY = "volume_ready"
    CAPACITY_VERIFIED = "capacity_verified"
    MOUNT_VERIFIED = "mount_verified"
    COMPLETED = "completed"
    IN_PROGRESS = "in_progress"
    PARTIAL = "partial"
    FAILED = "failed"
    ROLLBACK_REQUESTED = "rollback_requested"
    ROLLING_BACK = "rolling_back"
    ROLLED_BACK = "rolled_back"


class RestoreEvent(str, Enum):
    START = "start"
    SNAPSHOT_RESOLVED = "snapshot_resolved"
    SNAPSHOT_READY = "snapshot_ready"
    PVC_BOUND = "pvc_bound"
    VOLUME_READY = "volume_ready"
    CAPACITY_VERIFIED = "capacity_verified"
    MOUNT_SUCCEEDED = "mount_succeeded"
    POD_READY = "pod_ready"
    MARK_PARTIAL = "mark_partial"
    CHECK_FAILED = "check_failed"
    REQUEST_ROLLBACK = "request_rollback"
    ROLLBACK_STARTED = "rollback_started"
    ROLLBACK_COMPLETED = "rollback_completed"
    ROLLBACK_FAILED = "rollback_failed"
    RETRY = "retry"


class InvalidTransition(RuntimeError):
    """Raised when an event is not legal from the current state."""


_MILESTONE_EVENTS = (
    RestoreEvent.SNAPSHOT_RESOLVED,
    RestoreEvent.SNAPSHOT_READY,
    RestoreEvent.PVC_BOUND,
    RestoreEvent.VOLUME_READY,
    RestoreEvent.CAPACITY_VERIFIED,
    RestoreEvent.MOUNT_SUCCEEDED,
    RestoreEvent.POD_READY,
)

_ACTIVE_STATES = (
    RestoreState.INIT,
    RestoreState.IN_PROGRESS,
    RestoreState.SNAPSHOT_RESOLVED,
    RestoreState.SNAPSHOT_READY,
    RestoreState.PVC_BOUND,
    RestoreState.VOLUME_READY,
    RestoreState.CAPACITY_VERIFIED,
    RestoreState.MOUNT_VERIFIED,
    RestoreState.PARTIAL,
)


def _build_transitions() -> Dict[RestoreState, Dict[RestoreEvent, RestoreState]]:
    table: Dict[RestoreState, Dict[RestoreEvent, RestoreState]] = {}

    chain = [
        (RestoreState.INIT, RestoreEvent.START, RestoreState.IN_PROGRESS),
        (RestoreState.INIT, RestoreEvent.SNAPSHOT_RESOLVED, RestoreState.SNAPSHOT_RESOLVED),
        (RestoreState.IN_PROGRESS, RestoreEvent.SNAPSHOT_RESOLVED, RestoreState.SNAPSHOT_RESOLVED),
        (RestoreState.SNAPSHOT_RESOLVED, RestoreEvent.SNAPSHOT_READY, RestoreState.SNAPSHOT_READY),
        (RestoreState.SNAPSHOT_READY, RestoreEvent.PVC_BOUND, RestoreState.PVC_BOUND),
        (RestoreState.PVC_BOUND, RestoreEvent.VOLUME_READY, RestoreState.VOLUME_READY),
        (RestoreState.VOLUME_READY, RestoreEvent.CAPACITY_VERIFIED, RestoreState.CAPACITY_VERIFIED),
        (RestoreState.CAPACITY_VERIFIED, RestoreEvent.MOUNT_SUCCEEDED, RestoreState.MOUNT_VERIFIED),
        (RestoreState.MOUNT_VERIFIED, RestoreEvent.POD_READY, RestoreState.COMPLETED),
    ]
    for source, event, target in chain:
        table.setdefault(source, {})[event] = target

    # Failure / partial / rollback are reachable from every active milestone.
    for state in _ACTIVE_STATES:
        row = table.setdefault(state, {})
        row[RestoreEvent.CHECK_FAILED] = RestoreState.FAILED
        row[RestoreEvent.MARK_PARTIAL] = RestoreState.PARTIAL
        row[RestoreEvent.REQUEST_ROLLBACK] = RestoreState.ROLLBACK_REQUESTED
        row[RestoreEvent.RETRY] = RestoreState.IN_PROGRESS

    table[RestoreState.FAILED] = {
        RestoreEvent.REQUEST_ROLLBACK: RestoreState.ROLLBACK_REQUESTED,
        RestoreEvent.RETRY: RestoreState.IN_PROGRESS,
        RestoreEvent.CHECK_FAILED: RestoreState.FAILED,
    }
    table[RestoreState.PARTIAL] = {
        RestoreEvent.REQUEST_ROLLBACK: RestoreState.ROLLBACK_REQUESTED,
        RestoreEvent.RETRY: RestoreState.IN_PROGRESS,
        RestoreEvent.MARK_PARTIAL: RestoreState.PARTIAL,
        RestoreEvent.CHECK_FAILED: RestoreState.FAILED,
        RestoreEvent.SNAPSHOT_RESOLVED: RestoreState.SNAPSHOT_RESOLVED,
        RestoreEvent.SNAPSHOT_READY: RestoreState.SNAPSHOT_READY,
        RestoreEvent.PVC_BOUND: RestoreState.PVC_BOUND,
        RestoreEvent.VOLUME_READY: RestoreState.VOLUME_READY,
        RestoreEvent.CAPACITY_VERIFIED: RestoreState.CAPACITY_VERIFIED,
        RestoreEvent.MOUNT_SUCCEEDED: RestoreState.MOUNT_VERIFIED,
        RestoreEvent.POD_READY: RestoreState.COMPLETED,
    }
    table[RestoreState.ROLLBACK_REQUESTED] = {
        RestoreEvent.ROLLBACK_STARTED: RestoreState.ROLLING_BACK,
        RestoreEvent.CHECK_FAILED: RestoreState.FAILED,
    }
    table[RestoreState.ROLLING_BACK] = {
        RestoreEvent.ROLLBACK_COMPLETED: RestoreState.ROLLED_BACK,
        RestoreEvent.ROLLBACK_FAILED: RestoreState.FAILED,
    }
    table[RestoreState.ROLLED_BACK] = {
        RestoreEvent.RETRY: RestoreState.IN_PROGRESS,
        RestoreEvent.SNAPSHOT_RESOLVED: RestoreState.SNAPSHOT_RESOLVED,
    }
    table[RestoreState.COMPLETED] = {
        RestoreEvent.CHECK_FAILED: RestoreState.FAILED,
        RestoreEvent.REQUEST_ROLLBACK: RestoreState.ROLLBACK_REQUESTED,
        RestoreEvent.MARK_PARTIAL: RestoreState.PARTIAL,
    }
    return table


TRANSITIONS: Dict[RestoreState, Dict[RestoreEvent, RestoreState]] = _build_transitions()


class RestoreStateMachine:
    """Tiny deterministic FSM with an auditable history."""

    def __init__(self, state: RestoreState = RestoreState.INIT):
        self.state = state
        self.history: List[RestoreState] = [state]

    def can_handle(self, event: RestoreEvent) -> bool:
        return event in TRANSITIONS.get(self.state, {})

    def handle(self, event: RestoreEvent) -> RestoreState:
        row = TRANSITIONS.get(self.state, {})
        if event not in row:
            raise InvalidTransition(
                "event %s is not legal from state %s" % (event.value, self.state.value)
            )
        self.state = row[event]
        self.history.append(self.state)
        return self.state

    def replay_milestones(self, reached_stage_count: int) -> RestoreState:
        """Replay the canonical chain for ``reached_stage_count`` stages.

        Stage index 0 (request received) maps to ``INIT``; stage index ``i``
        (1-based milestone) fires the matching milestone event.
        """
        events = (
            None,
            RestoreEvent.SNAPSHOT_RESOLVED,
            RestoreEvent.SNAPSHOT_READY,
            RestoreEvent.PVC_BOUND,
            RestoreEvent.VOLUME_READY,
            RestoreEvent.CAPACITY_VERIFIED,
            RestoreEvent.MOUNT_SUCCEEDED,
            RestoreEvent.POD_READY,
        )
        for stage_index in range(1, min(reached_stage_count, len(events))):
            event = events[stage_index]
            if event is not None and self.can_handle(event):
                self.handle(event)
        return self.state

    def snapshot_history(self) -> List[str]:
        return [state.value for state in self.history]
