"""CSI snapshot restore state machine and offline reconciler.

This package is a pure-Python, standard-library-only validator for the
CSI snapshot-restore incident described in the task:

* a restore PVC is created from a VolumeSnapshot;
* the bound PV / backend volume is still linked to an old
  VolumeSnapshotContent;
* the application starts and mounts a volume with the wrong capacity.

It models the restore pipeline as an explicit state machine, reconciles
VolumeSnapshot / VolumeSnapshotContent / PVC / PV / Pod / MountEvent data,
and produces an error mapping, blocked pods and an ordered recovery plan.

The package never talks to Kubernetes: there is no kubeconfig loading, no
API client and no network access. All inputs are plain Python data objects
(or JSON fixtures).

Compatible with Python 3.8.2 (syntax and stdlib only).
"""

from .quantity import GIB, MIB, KIB, parse_quantity, format_bytes
from .models import (
    ObjectRef,
    VolumeSnapshot,
    VolumeSnapshotContent,
    PersistentVolumeClaim,
    PersistentVolume,
    Pod,
    MountEvent,
    RestoreProgress,
    RestoreInput,
)
from .errors import ErrorCode, Severity, ErrorSpec, ErrorFinding, ERROR_CATALOG
from .statemachine import (
    RestoreState,
    RestoreEvent,
    RestoreStateMachine,
    InvalidTransition,
)
from .report import (
    EntityView,
    StageStatus,
    BlockedPod,
    RecoveryAction,
    ReconcileReport,
)
from .reconciler import Reconciler, STAGE_ORDER, STAGE_INDEX
from .loader import load_input, load_input_file
from .scenarios import build_scenario, SCENARIO_NAMES

__version__ = "1.0.0"

__all__ = [
    "GIB",
    "MIB",
    "KIB",
    "parse_quantity",
    "format_bytes",
    "ObjectRef",
    "VolumeSnapshot",
    "VolumeSnapshotContent",
    "PersistentVolumeClaim",
    "PersistentVolume",
    "Pod",
    "MountEvent",
    "RestoreProgress",
    "RestoreInput",
    "ErrorCode",
    "Severity",
    "ErrorSpec",
    "ErrorFinding",
    "ERROR_CATALOG",
    "RestoreState",
    "RestoreEvent",
    "RestoreStateMachine",
    "InvalidTransition",
    "EntityView",
    "StageStatus",
    "BlockedPod",
    "RecoveryAction",
    "ReconcileReport",
    "Reconciler",
    "STAGE_ORDER",
    "STAGE_INDEX",
    "load_input",
    "load_input_file",
    "build_scenario",
    "SCENARIO_NAMES",
    "__version__",
]
