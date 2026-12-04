# -*- coding: utf-8 -*-
"""Domain objects for the offline CSI snapshot-restore validator.

These are plain data containers mirroring the relevant Kubernetes / CSI
resources. They deliberately do not import the Kubernetes client: the
validator consumes already-collected state (dicts, JSON fixtures or these
objects) and never connects to a cluster.

Capacity fields are stored as integer bytes. Use
:func:`csi_restore.quantity.parse_quantity` when building objects from
Kubernetes-style quantity strings (the JSON loader does this automatically).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass(frozen=True)
class ObjectRef:
    """A stable reference to a cluster or namespaced object."""

    kind: str
    name: str
    namespace: Optional[str] = None

    def key(self) -> str:
        if self.namespace:
            return "%s/%s/%s" % (self.kind.lower(), self.namespace, self.name)
        return "%s/%s" % (self.kind.lower(), self.name)

    def display(self) -> str:
        if self.namespace:
            return "%s %s/%s" % (self.kind, self.namespace, self.name)
        return "%s %s" % (self.kind, self.name)


@dataclass
class VolumeSnapshot:
    """Snapshot storage.k8s.io/v1 VolumeSnapshot (namespaced)."""

    name: str
    namespace: str
    snapshot_class_name: Optional[str] = None
    ready_to_use: bool = False
    bound_content_name: Optional[str] = None  # status.boundVolumeSnapshotContentName
    restore_size: Optional[int] = None        # status.restoreSize (bytes)
    uid: Optional[str] = None
    source_pvc_name: Optional[str] = None     # spec.source.persistentVolumeClaimName
    creation_time: Optional[str] = None
    annotations: Dict[str, str] = field(default_factory=dict)
    labels: Dict[str, str] = field(default_factory=dict)

    @property
    def ref(self) -> ObjectRef:
        return ObjectRef("VolumeSnapshot", self.name, self.namespace)


@dataclass
class VolumeSnapshotContent:
    """Snapshot storage.k8s.io/v1 VolumeSnapshotContent (cluster-scoped)."""

    name: str
    driver: Optional[str] = None
    snapshot_class_name: Optional[str] = None
    ready_to_use: bool = False
    snapshot_handle: Optional[str] = None          # backend snapshot id
    restore_size: Optional[int] = None              # status.restoreSize (bytes)
    ref_namespace: Optional[str] = None             # spec.volumeSnapshotRef.namespace
    ref_name: Optional[str] = None                 # spec.volumeSnapshotRef.name
    ref_uid: Optional[str] = None                  # spec.volumeSnapshotRef.uid
    source_volume_handle: Optional[str] = None     # backend volume the snapshot was taken from
    deletion_policy: Optional[str] = "Delete"
    creation_time: Optional[str] = None
    annotations: Dict[str, str] = field(default_factory=dict)
    labels: Dict[str, str] = field(default_factory=dict)

    @property
    def ref(self) -> ObjectRef:
        return ObjectRef("VolumeSnapshotContent", self.name)

    @property
    def volume_snapshot_ref(self) -> ObjectRef:
        return ObjectRef(
            "VolumeSnapshot",
            self.ref_name or "",
            self.ref_namespace,
        )


@dataclass
class PersistentVolumeClaim:
    """Core v1 PersistentVolumeClaim (namespaced)."""

    name: str
    namespace: str
    phase: str = "Pending"  # Pending | Bound | Lost
    requested: Optional[int] = None                # spec.resources.requests.storage (bytes)
    storage_class_name: Optional[str] = None
    volume_name: Optional[str] = None               # status.volumeName -> PV
    data_source_name: Optional[str] = None          # spec.dataSource.name
    data_source_kind: str = "VolumeSnapshot"
    data_source_api_group: str = "snapshot.storage.k8s.io"
    actual_capacity: Optional[int] = None          # status.capacity.storage
    access_modes: List[str] = field(default_factory=lambda: ["ReadWriteOnce"])
    uid: Optional[str] = None
    annotations: Dict[str, str] = field(default_factory=dict)
    labels: Dict[str, str] = field(default_factory=dict)

    @property
    def ref(self) -> ObjectRef:
        return ObjectRef("PersistentVolumeClaim", self.name, self.namespace)


@dataclass
class PersistentVolume:
    """Core v1 PersistentVolume (cluster-scoped) with CSI provenance fields."""

    name: str
    phase: str = "Available"  # Pending | Available | Bound | Released | Failed
    capacity: Optional[int] = None                # spec.capacity.storage (bytes)
    storage_class_name: Optional[str] = None
    claim_ref_namespace: Optional[str] = None     # spec.claimRef.namespace
    claim_ref_name: Optional[str] = None          # spec.claimRef.name
    claim_ref_uid: Optional[str] = None           # spec.claimRef.uid
    driver: Optional[str] = None                 # spec.csi.driver
    volume_handle: Optional[str] = None           # spec.csi.volumeHandle
    # Provenance of the backend volume (from CSI volumeAttributes / collected state).
    source_snapshot_handle: Optional[str] = None  # CreateVolume source snapshotHandle
    linked_snapshot_content: Optional[str] = None  # VSC the backend volume is associated with
    source_volume_handle: Optional[str] = None   # original source volume handle (reuse detection)
    reclaim_policy: str = "Delete"               # PersistentVolumeReclaimPolicy
    uid: Optional[str] = None
    annotations: Dict[str, str] = field(default_factory=dict)
    labels: Dict[str, str] = field(default_factory=dict)

    @property
    def ref(self) -> ObjectRef:
        return ObjectRef("PersistentVolume", self.name)

    @property
    def claim_ref(self) -> ObjectRef:
        return ObjectRef(
            "PersistentVolumeClaim",
            self.claim_ref_name or "",
            self.claim_ref_namespace,
        )


@dataclass
class Pod:
    """Core v1 Pod with the PVC -> volume mapping used by the workload."""

    name: str
    namespace: str
    phase: str = "Pending"  # Pending | Running | Succeeded | Failed
    ready: bool = False
    node_name: Optional[str] = None
    # volume name (pod.spec.volumes[].name) -> PVC claim name
    pvc_volumes: Dict[str, str] = field(default_factory=dict)
    uid: Optional[str] = None
    labels: Dict[str, str] = field(default_factory=dict)

    @property
    def ref(self) -> ObjectRef:
        return ObjectRef("Pod", self.name, self.namespace)

    def pvc_names(self) -> List[str]:
        return sorted(set(self.pvc_volumes.values()))


@dataclass
class MountEvent:
    """A collected kubelet/CSI mount observation (no live cluster call)."""

    timestamp: str = ""
    pod_name: str = ""
    namespace: str = ""
    pvc_name: Optional[str] = None
    pv_name: Optional[str] = None
    volume_handle: Optional[str] = None
    mounted_capacity: Optional[int] = None  # observed filesystem/device capacity (bytes)
    success: bool = True
    reason: Optional[str] = None
    message: Optional[str] = None
    sequence: int = 0

    @property
    def pod_ref(self) -> ObjectRef:
        return ObjectRef("Pod", self.pod_name, self.namespace or None)

    def order_key(self):
        return (self.timestamp or "", int(self.sequence or 0))


@dataclass
class RestoreProgress:
    """Reported restore progress / rollback state from the operator or controller."""

    target_pvc_name: Optional[str] = None
    target_namespace: Optional[str] = None
    reported_state: Optional[str] = None  # provisioning|ready|partial|failed|...
    stage: Optional[str] = None           # one of STAGE_ORDER keys
    percent: Optional[int] = None
    message: Optional[str] = None
    last_error: Optional[str] = None
    attempt: int = 1
    updated_at: Optional[str] = None
    # none | requested | in_progress | completed | failed
    rollback_state: str = "none"
    rollback_message: Optional[str] = None
    rollback_completed_actions: List[str] = field(default_factory=list)


@dataclass
class RestoreInput:
    """Full offline snapshot of the objects needed to reconcile one restore."""

    volume_snapshots: List[VolumeSnapshot] = field(default_factory=list)
    snapshot_contents: List[VolumeSnapshotContent] = field(default_factory=list)
    pvcs: List[PersistentVolumeClaim] = field(default_factory=list)
    pvs: List[PersistentVolume] = field(default_factory=list)
    pods: List[Pod] = field(default_factory=list)
    mount_events: List[MountEvent] = field(default_factory=list)
    progress: Optional[RestoreProgress] = None
    target_namespace: Optional[str] = None
    target_pvc_name: Optional[str] = None
    source_label: Optional[str] = None

    # -- indexing helpers -----------------------------------------------------
    def find_snapshot(self, namespace: Optional[str], name: str) -> Optional[VolumeSnapshot]:
        for snapshot in self.volume_snapshots:
            if snapshot.name == name and (not namespace or snapshot.namespace == namespace):
                return snapshot
        return None

    def get_content(self, name: str) -> Optional[VolumeSnapshotContent]:
        for content in self.snapshot_contents:
            if content.name == name:
                return content
        return None

    def get_pvc(self, namespace: Optional[str], name: str) -> Optional[PersistentVolumeClaim]:
        for pvc in self.pvcs:
            if pvc.name == name and (not namespace or pvc.namespace == namespace):
                return pvc
        return None

    def get_pv(self, name: str) -> Optional[PersistentVolume]:
        for pv in self.pvs:
            if pv.name == name:
                return pv
        return None

    def get_pod(self, namespace: Optional[str], name: str) -> Optional[Pod]:
        for pod in self.pods:
            if pod.name == name and (not namespace or pod.namespace == namespace):
                return pod
        return None

    def pods_for_pvc(self, pvc: PersistentVolumeClaim) -> List[Pod]:
        result = []
        for pod in self.pods:
            if pvc.name in pod.pvc_names() and pod.namespace == pvc.namespace:
                result.append(pod)
        return result

    def events_for_pvc(self, pvc: PersistentVolumeClaim) -> List[MountEvent]:
        result = []
        for event in self.mount_events:
            if event.pvc_name == pvc.name and (
                not event.namespace or event.namespace == pvc.namespace
            ):
                result.append(event)
        result.sort(key=MountEvent.order_key)
        return result
