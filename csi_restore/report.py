# -*- coding: utf-8 -*-
"""Report structures produced by the reconciler."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .errors import ErrorFinding, catalog_dict
from .models import ObjectRef
from .serialize import dump_json, to_jsonable


@dataclass
class EntityView:
    """A snapshot or volume as observed at one or more pipeline stages."""

    kind: str
    name: str
    namespace: Optional[str] = None
    handle: Optional[str] = None
    capacity_bytes: Optional[int] = None
    ready: bool = False
    role: str = "related"
    available_at: List[str] = field(default_factory=list)

    @property
    def ref(self) -> ObjectRef:
        return ObjectRef(self.kind, self.name, self.namespace)


@dataclass
class StageStatus:
    """Availability and check result for one restore stage."""

    stage: str
    title: str
    present: bool = False
    ok: bool = False
    reached: bool = False
    available_snapshots: List[EntityView] = field(default_factory=list)
    available_volumes: List[EntityView] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    codes: List[str] = field(default_factory=list)


@dataclass
class BlockedPod:
    """A pod that cannot safely run / must be remediated for the restore."""

    pod_ref: ObjectRef
    phase: str
    ready: bool
    pvc_ref: ObjectRef
    reason_codes: List[str] = field(default_factory=list)
    node_name: Optional[str] = None
    mounted_wrong: bool = False


@dataclass
class RecoveryAction:
    """One ordered step in the recovery runbook."""

    order: int
    phase: int
    group: str  # stop_workload | retry | repair_snapshot | capacity | rollback | re_restore | verify
    action: str
    title: str
    reason_code: str
    target: Optional[ObjectRef] = None
    detail: str = ""


@dataclass
class ReconcileReport:
    target: ObjectRef
    state: str
    state_history: List[str]
    current_stage: str
    failure_stage: Optional[str]
    healthy: bool
    findings: List[ErrorFinding]
    stage_statuses: List[StageStatus]
    inventory: List[EntityView]
    blocked_pods: List[BlockedPod]
    recovery_order: List[RecoveryAction]
    rollback_steps: List[RecoveryAction]
    rollback_state: str
    capacity_chain: Dict[str, Any]
    counts: Dict[str, int]
    source_label: Optional[str] = None

    @property
    def error_map(self) -> Dict[str, List[Dict[str, Any]]]:
        mapping: Dict[str, List[Dict[str, Any]]] = {}
        for finding in self.findings:
            mapping.setdefault(finding.code.value, []).append(finding.to_dict())
        return mapping

    @property
    def object_error_map(self) -> Dict[str, List[str]]:
        mapping: Dict[str, List[str]] = {}
        for finding in self.findings:
            for ref in finding.refs:
                key = ref.key() if isinstance(ref, ObjectRef) else str(ref)
                codes = mapping.setdefault(key, [])
                code_value = finding.code.value
                if code_value not in codes:
                    codes.append(code_value)
        return mapping

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target": to_jsonable(self.target),
            "state": self.state,
            "state_history": self.state_history,
            "current_stage": self.current_stage,
            "failure_stage": self.failure_stage,
            "healthy": self.healthy,
            "source_label": self.source_label,
            "counts": self.counts,
            "capacity_chain": self.capacity_chain,
            "error_map": self.error_map,
            "error_catalog": catalog_dict(),
            "object_error_map": self.object_error_map,
            "findings": [finding.to_dict() for finding in self.findings],
            "stages": [to_jsonable(stage) for stage in self.stage_statuses],
            "inventory": [to_jsonable(view) for view in self.inventory],
            "blocked_pods": [to_jsonable(pod) for pod in self.blocked_pods],
            "recovery_order": [to_jsonable(action) for action in self.recovery_order],
            "rollback_steps": [to_jsonable(action) for action in self.rollback_steps],
            "rollback_state": self.rollback_state,
        }

    def to_json(self, indent: int = 2) -> str:
        return dump_json(self.to_dict(), indent=indent)
