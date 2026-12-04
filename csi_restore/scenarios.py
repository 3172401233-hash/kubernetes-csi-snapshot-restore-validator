# -*- coding: utf-8 -*-
"""Built-in deterministic scenarios used by tests, CLI demo and examples.

Every builder returns a :class:`~csi_restore.models.RestoreInput` made of
plain dataclass objects (no Kubernetes connection). The scenarios encode the
incident from the task plus the required coverage cases:

* ``healthy_cross_namespace`` - correct cross-namespace VSC binding;
* ``incident_stale_link`` - the reported stale-VSC / wrong-capacity bug;
* ``cross_namespace_ref_mismatch`` - broken cross-namespace ref;
* ``capacity_request_smaller`` - snapshot larger than PVC request;
* ``capacity_pv_too_small`` - PV below PVC request;
* ``mount_wrong_capacity`` - correct PV but wrong mounted device/capacity;
* ``restore_progress_failed`` - controller reports failure;
* ``mount_event_failed`` - failed mount event with partial progress;
* ``partial_restore`` - partial progress, waiting for mount;
* ``rollback_completed`` - post-rollback state ready for re-restore;
* ``healthy_expansion`` - restore a 5Gi snapshot into a 10Gi PVC.
"""

from __future__ import annotations

from typing import Callable, Dict

from .models import (
    MountEvent,
    PersistentVolume,
    PersistentVolumeClaim,
    Pod,
    RestoreInput,
    RestoreProgress,
    VolumeSnapshot,
    VolumeSnapshotContent,
)
from .quantity import GIB

DRIVER = "csi.example.com"


def _healthy_chain(*, namespace: str = "restore-ns",
                    pvc_name: str = "db-restore",
                    snapshot_name: str = "db-snapshot",
                    content_name: str = "vsc-db-snap-2026",
                    pv_name: str = "pv-db-restored-0001",
                    pod_name: str = "db-app",
                    request_gib: int = 10,
                    snapshot_gib: int = 10,
                    pv_gib: int = 10,
                    mounted_gib: int = 10,
                    snapshot_handle: str = "snap-db-0001",
                    volume_handle: str = "vol-restored-0002",
                    source_volume_handle: str = "vol-source-0001",
                    include_source_objects: bool = True,
                    progress_state: str = "ready",
                    rollback_state: str = "none") -> RestoreInput:
    snapshot = VolumeSnapshot(
        name=snapshot_name, namespace=namespace,
        snapshot_class_name="csi-snapclass",
        ready_to_use=True, bound_content_name=content_name,
        restore_size=snapshot_gib * GIB, uid="vs-uid-0001",
        source_pvc_name="db-source", creation_time="2026-12-01T08:00:00Z",
        labels={"app": "db"},
    )
    content = VolumeSnapshotContent(
        name=content_name, driver=DRIVER,
        snapshot_class_name="csi-snapclass", ready_to_use=True,
        snapshot_handle=snapshot_handle, restore_size=snapshot_gib * GIB,
        ref_namespace=namespace, ref_name=snapshot_name, ref_uid="vs-uid-0001",
        source_volume_handle=source_volume_handle, deletion_policy="Delete",
        creation_time="2026-12-01T08:00:05Z",
        annotations={"csi.example.com/source-namespace": "data-ns"},
    )
    pvc = PersistentVolumeClaim(
        name=pvc_name, namespace=namespace, phase="Bound",
        requested=request_gib * GIB, storage_class_name="csi-fast",
        volume_name=pv_name, data_source_name=snapshot_name,
        actual_capacity=pv_gib * GIB, uid="pvc-uid-0001",
        labels={"app": "db"},
    )
    pv = PersistentVolume(
        name=pv_name, phase="Bound", capacity=pv_gib * GIB,
        storage_class_name="csi-fast",
        claim_ref_namespace=namespace, claim_ref_name=pvc_name,
        claim_ref_uid="pvc-uid-0001", driver=DRIVER,
        volume_handle=volume_handle,
        source_snapshot_handle=snapshot_handle,
        linked_snapshot_content=content_name,
        reclaim_policy="Delete", uid="pv-uid-0001",
    )
    pod = Pod(
        name=pod_name, namespace=namespace, phase="Running", ready=True,
        node_name="node-zone-a-1",
        pvc_volumes={"data": pvc_name}, uid="pod-uid-0001",
        labels={"app": "db"},
    )
    event = MountEvent(
        timestamp="2026-12-02T10:00:00Z", pod_name=pod_name, namespace=namespace,
        pvc_name=pvc_name, pv_name=pv_name, volume_handle=volume_handle,
        mounted_capacity=mounted_gib * GIB, success=True,
        reason="MountSucceeded", message="mounted at /var/lib/db", sequence=1,
    )

    snapshots = [snapshot]
    contents = [content]
    pvcs = [pvc]
    pvs = [pv]
    pods = [pod]
    events = [event]

    if include_source_objects:
        source_pvc = PersistentVolumeClaim(
            name="db-source", namespace="data-ns", phase="Bound",
            requested=10 * GIB, storage_class_name="csi-fast",
            volume_name="pv-db-original", uid="pvc-src-uid",
        )
        source_pv = PersistentVolume(
            name="pv-db-original", phase="Bound", capacity=10 * GIB,
            storage_class_name="csi-fast",
            claim_ref_namespace="data-ns", claim_ref_name="db-source",
            driver=DRIVER, volume_handle=source_volume_handle,
            linked_snapshot_content=content_name, reclaim_policy="Retain",
            uid="pv-src-uid",
        )
        pvcs.append(source_pvc)
        pvs.append(source_pv)

    progress = RestoreProgress(
        target_pvc_name=pvc_name, target_namespace=namespace,
        reported_state=progress_state,
        stage="completed" if progress_state == "ready" else None,
        percent=100 if progress_state == "ready" else None,
        message="restore completed" if progress_state == "ready" else None,
        updated_at="2026-12-02T10:00:05Z", attempt=1,
        rollback_state=rollback_state,
    )
    return RestoreInput(
        volume_snapshots=snapshots, snapshot_contents=contents, pvcs=pvcs,
        pvs=pvs, pods=pods, mount_events=events, progress=progress,
        target_namespace=namespace, target_pvc_name=pvc_name,
        source_label="healthy-cross-namespace",
    )


def healthy_cross_namespace_input() -> RestoreInput:
    """Correct restore where the cluster-scoped VSC refs the restore namespace."""
    return _healthy_chain(namespace="restore-ns")


def healthy_expansion_input() -> RestoreInput:
    """A 5Gi snapshot restored into a 10Gi PVC (volume expansion on restore)."""
    return _healthy_chain(
        namespace="expand-ns", pvc_name="db-expand", snapshot_name="db-small-snap",
        content_name="vsc-db-small", pv_name="pv-db-expand", pod_name="db-expand-app",
        request_gib=10, snapshot_gib=5, pv_gib=10, mounted_gib=10,
        snapshot_handle="snap-small-0001", volume_handle="vol-expand-0009",
        source_volume_handle="vol-small-source-0001", include_source_objects=False,
    )


def incident_stale_link_input() -> RestoreInput:
    """The headline incident: new PVC/PV but backend still linked to old VSC.

    The current snapshot is 10Gi; the stale content belongs to an older 20Gi
    source volume whose handle is reused by the new PV. The running app mounts
    20Gi instead of the intended 10Gi.
    """
    namespace = "app-ns"
    current_snap = VolumeSnapshot(
        name="db-snap", namespace=namespace, snapshot_class_name="csi-snapclass",
        ready_to_use=True, bound_content_name="vsc-db-snap-2026",
        restore_size=10 * GIB, uid="vs-current-uid",
        source_pvc_name="db-current", creation_time="2026-12-01T08:00:00Z",
    )
    current_content = VolumeSnapshotContent(
        name="vsc-db-snap-2026", driver=DRIVER, snapshot_class_name="csi-snapclass",
        ready_to_use=True, snapshot_handle="snap-db-0001", restore_size=10 * GIB,
        ref_namespace=namespace, ref_name="db-snap", ref_uid="vs-current-uid",
        source_volume_handle="vol-current-source-0001", deletion_policy="Delete",
        creation_time="2026-12-01T08:00:05Z",
    )
    old_content = VolumeSnapshotContent(
        name="vsc-db-old-2025", driver=DRIVER, snapshot_class_name="csi-snapclass",
        ready_to_use=True, snapshot_handle="snap-db-old-002", restore_size=20 * GIB,
        ref_namespace="legacy-ns", ref_name="db-old-snap", ref_uid="vs-old-uid",
        source_volume_handle="vol-old-db-001", deletion_policy="Retain",
        creation_time="2025-11-01T00:00:00Z",
        annotations={"incident": "backend volume still associated here"},
    )
    restore_pvc = PersistentVolumeClaim(
        name="db-restore", namespace=namespace, phase="Bound",
        requested=10 * GIB, storage_class_name="csi-fast",
        volume_name="pv-db-restore-new", data_source_name="db-snap",
        actual_capacity=20 * GIB, uid="pvc-restore-uid",
    )
    # The PV object is new, but its CSI handle / provenance point at the old
    # backend volume and the old VolumeSnapshotContent.
    restore_pv = PersistentVolume(
        name="pv-db-restore-new", phase="Bound", capacity=20 * GIB,
        storage_class_name="csi-fast",
        claim_ref_namespace=namespace, claim_ref_name="db-restore",
        claim_ref_uid="pvc-restore-uid", driver=DRIVER,
        volume_handle="vol-old-db-001",
        source_snapshot_handle="snap-db-old-002",
        linked_snapshot_content="vsc-db-old-2025",
        source_volume_handle="vol-old-db-001",
        reclaim_policy="Delete", uid="pv-restore-uid",
        annotations={"csi.example.com/backend-association": "stale"},
    )
    old_pv = PersistentVolume(
        name="pv-db-original", phase="Released", capacity=20 * GIB,
        storage_class_name="csi-fast",
        claim_ref_namespace="legacy-ns", claim_ref_name="db-old",
        driver=DRIVER, volume_handle="vol-old-db-001",
        linked_snapshot_content="vsc-db-old-2025",
        reclaim_policy="Retain", uid="pv-old-uid",
    )
    app_pod = Pod(
        name="db-app", namespace=namespace, phase="Running", ready=True,
        node_name="node-zone-b-2", pvc_volumes={"data": "db-restore"},
        uid="pod-app-uid", labels={"app": "db"},
    )
    wrong_mount = MountEvent(
        timestamp="2026-12-02T11:30:00Z", pod_name="db-app", namespace=namespace,
        pvc_name="db-restore", pv_name="pv-db-restore-new",
        volume_handle="vol-old-db-001", mounted_capacity=20 * GIB,
        success=True, reason="MountSucceeded",
        message="mounted old backend volume; filesystem reports 20Gi", sequence=1,
    )
    progress = RestoreProgress(
        target_pvc_name="db-restore", target_namespace=namespace,
        reported_state="ready", stage="completed", percent=100,
        message="PVC bound and pod running (false-positive healthy signal)",
        updated_at="2026-12-02T11:31:00Z", attempt=1,
    )
    return RestoreInput(
        volume_snapshots=[current_snap],
        snapshot_contents=[current_content, old_content],
        pvcs=[restore_pvc],
        pvs=[restore_pv, old_pv],
        pods=[app_pod],
        mount_events=[wrong_mount],
        progress=progress,
        target_namespace=namespace, target_pvc_name="db-restore",
        source_label="incident-stale-link",
    )


def cross_namespace_ref_mismatch_input() -> RestoreInput:
    """VSC claims the restore VS but its ref points at another namespace."""
    namespace = "restore-ns"
    snapshot = VolumeSnapshot(
        name="db-snapshot", namespace=namespace, ready_to_use=True,
        bound_content_name="vsc-cross-2026", restore_size=10 * GIB,
        uid="vs-restore-uid",
    )
    content = VolumeSnapshotContent(
        name="vsc-cross-2026", driver=DRIVER, ready_to_use=True,
        snapshot_handle="snap-cross-0001", restore_size=10 * GIB,
        ref_namespace="wrong-ns", ref_name="db-snapshot", ref_uid="vs-wrong-uid",
        source_volume_handle="vol-cross-source-0001",
    )
    pvc = PersistentVolumeClaim(
        name="db-restore", namespace=namespace, phase="Pending",
        requested=10 * GIB, storage_class_name="csi-fast",
        data_source_name="db-snapshot",
    )
    pod = Pod(
        name="db-app", namespace=namespace, phase="Pending", ready=False,
        node_name=None, pvc_volumes={"data": "db-restore"},
    )
    progress = RestoreProgress(
        target_pvc_name="db-restore", target_namespace=namespace,
        reported_state="provisioning", stage="snapshot_resolved", percent=30,
        message="waiting for snapshot binding",
    )
    return RestoreInput(
        volume_snapshots=[snapshot], snapshot_contents=[content],
        pvcs=[pvc], pvs=[], pods=[pod], mount_events=[], progress=progress,
        target_namespace=namespace, target_pvc_name="db-restore",
        source_label="cross-namespace-ref-mismatch",
    )


def capacity_request_smaller_input() -> RestoreInput:
    """Snapshot is 20Gi but the PVC only requests 10Gi."""
    data = _healthy_chain(
        namespace="cap-ns", pvc_name="db-cap", snapshot_name="big-snap",
        content_name="vsc-big", pv_name="pv-db-cap", pod_name="db-cap-app",
        request_gib=10, snapshot_gib=20, pv_gib=20, mounted_gib=20,
        snapshot_handle="snap-big-0001", volume_handle="vol-cap-0001",
        source_volume_handle="vol-big-source", include_source_objects=False,
    )
    data.source_label = "capacity-request-smaller-than-snapshot"
    data.progress.message = "bound but capacity requirement invalid"
    return data


def capacity_pv_too_small_input() -> RestoreInput:
    """PVC requests 10Gi but the bound PV only has 8Gi."""
    data = _healthy_chain(
        namespace="cap-ns", pvc_name="db-cap", snapshot_name="db-snap",
        content_name="vsc-db-snap-2026", pv_name="pv-db-cap", pod_name="db-cap-app",
        request_gib=10, snapshot_gib=10, pv_gib=8, mounted_gib=8,
        snapshot_handle="snap-db-0001", volume_handle="vol-cap-small",
        source_volume_handle="vol-source-0001", include_source_objects=False,
    )
    data.source_label = "capacity-pv-below-request"
    return data


def mount_wrong_capacity_input() -> RestoreInput:
    """PV/provenance are correct, but the mount event reports a 20Gi handle."""
    data = _healthy_chain(
        namespace="mount-ns", pvc_name="db-mount", snapshot_name="db-snap",
        content_name="vsc-db-snap-2026", pv_name="pv-db-mount", pod_name="db-mount-app",
        request_gib=10, snapshot_gib=10, pv_gib=10, mounted_gib=10,
        snapshot_handle="snap-db-0001", volume_handle="vol-restored-correct",
        source_volume_handle="vol-source-0001", include_source_objects=False,
    )
    wrong_event = MountEvent(
        timestamp="2026-12-02T12:00:00Z", pod_name="db-mount-app", namespace="mount-ns",
        pvc_name="db-mount", pv_name="pv-db-mount",
        volume_handle="vol-old-wrong-device", mounted_capacity=20 * GIB,
        success=True, reason="MountSucceeded",
        message="kubelet mounted a stale device with 20Gi", sequence=2,
    )
    data.mount_events[0].sequence = 1
    data.mount_events.append(wrong_event)
    data.source_label = "mount-wrong-capacity"
    return data


def restore_progress_failed_input() -> RestoreInput:
    """Controller reports the restore failed while PVC is still Pending."""
    snapshot = VolumeSnapshot(
        name="db-snap", namespace="fail-ns", ready_to_use=True,
        bound_content_name="vsc-db-snap", restore_size=10 * GIB, uid="vs-fail",
    )
    content = VolumeSnapshotContent(
        name="vsc-db-snap", driver=DRIVER, ready_to_use=True,
        snapshot_handle="snap-fail-0001", restore_size=10 * GIB,
        ref_namespace="fail-ns", ref_name="db-snap", ref_uid="vs-fail",
    )
    pvc = PersistentVolumeClaim(
        name="db-restore", namespace="fail-ns", phase="Pending",
        requested=10 * GIB, storage_class_name="csi-fast", data_source_name="db-snap",
    )
    pod = Pod(name="db-app", namespace="fail-ns", phase="Pending", ready=False,
              pvc_volumes={"data": "db-restore"})
    progress = RestoreProgress(
        target_pvc_name="db-restore", target_namespace="fail-ns",
        reported_state="failed", stage="pvc_bound", percent=40, attempt=3,
        message="provisioning timed out", last_error="CSI CreateVolume deadline exceeded",
    )
    return RestoreInput(
        volume_snapshots=[snapshot], snapshot_contents=[content],
        pvcs=[pvc], pvs=[], pods=[pod], mount_events=[], progress=progress,
        target_namespace="fail-ns", target_pvc_name="db-restore",
        source_label="restore-progress-failed",
    )


def mount_event_failed_input() -> RestoreInput:
    """Volume is provisioned correctly but the latest mount attempt fails."""
    data = _healthy_chain(
        namespace="mountfail-ns", pvc_name="db-restore", snapshot_name="db-snap",
        content_name="vsc-db-snap", pv_name="pv-db-restored", pod_name="db-app",
        request_gib=10, snapshot_gib=10, pv_gib=10, mounted_gib=10,
        snapshot_handle="snap-mf-0001", volume_handle="vol-mf-0001",
        include_source_objects=False, progress_state="partial",
    )
    data.mount_events = [
        MountEvent(
            timestamp="2026-12-02T13:00:00Z", pod_name="db-app",
            namespace="mountfail-ns", pvc_name="db-restore", pv_name="pv-db-restored",
            volume_handle="vol-mf-0001", mounted_capacity=None,
            success=False, reason="MountFailed",
            message="mount syscall failed: exit status 32 (wrong fs type)", sequence=1,
        )
    ]
    data.pods[0].phase = "Pending"
    data.pods[0].ready = False
    data.pods[0].node_name = "node-1"
    data.progress.percent = 65
    data.progress.message = "volume ready; mount failing"
    data.source_label = "mount-event-failed"
    return data


def partial_restore_input() -> RestoreInput:
    """Snapshot + PVC + PV + capacity are fine; restore is stalled before mount."""
    data = _healthy_chain(
        namespace="partial-ns", pvc_name="db-restore", snapshot_name="db-snap",
        content_name="vsc-db-snap", pv_name="pv-db-restored", pod_name="db-app",
        request_gib=10, snapshot_gib=10, pv_gib=10,
        snapshot_handle="snap-part-0001", volume_handle="vol-part-0001",
        include_source_objects=False, progress_state="partial",
    )
    data.mount_events = []
    data.pods[0].phase = "Pending"
    data.pods[0].ready = False
    data.pods[0].node_name = "node-1"
    data.progress.percent = 55
    data.progress.stage = "capacity_verified"
    data.progress.message = "volume provisioned; pod waiting for mount"
    data.source_label = "partial-restore"
    return data


def rollback_completed_input() -> RestoreInput:
    """Post-rollback state: bad PVC/PV/pod/events removed, rollback reported done."""
    progress = RestoreProgress(
        target_pvc_name="db-restore", target_namespace="app-ns",
        reported_state="partial", stage=None, percent=None,
        message="bad restore rolled back; ready to re-create PVC",
        rollback_state="completed",
        rollback_completed_actions=[
            "delete Pod app-ns/db-app",
            "delete PVC app-ns/db-restore",
            "reclaim PV pv-db-restore-new",
        ],
    )
    # The good snapshot chain remains available and untouched.
    current_snap = VolumeSnapshot(
        name="db-snap", namespace="app-ns", ready_to_use=True,
        bound_content_name="vsc-db-snap-2026", restore_size=10 * GIB,
        uid="vs-current-uid",
    )
    current_content = VolumeSnapshotContent(
        name="vsc-db-snap-2026", driver=DRIVER, ready_to_use=True,
        snapshot_handle="snap-db-0001", restore_size=10 * GIB,
        ref_namespace="app-ns", ref_name="db-snap", ref_uid="vs-current-uid",
        source_volume_handle="vol-current-source-0001",
    )
    return RestoreInput(
        volume_snapshots=[current_snap], snapshot_contents=[current_content],
        pvcs=[], pvs=[], pods=[], mount_events=[], progress=progress,
        target_namespace="app-ns", target_pvc_name="db-restore",
        source_label="rollback-completed",
    )


SCENARIO_BUILDERS: Dict[str, Callable[[], RestoreInput]] = {
    "healthy-cross-namespace": healthy_cross_namespace_input,
    "healthy-expansion": healthy_expansion_input,
    "incident-stale-link": incident_stale_link_input,
    "cross-namespace-ref-mismatch": cross_namespace_ref_mismatch_input,
    "capacity-request-smaller": capacity_request_smaller_input,
    "capacity-pv-too-small": capacity_pv_too_small_input,
    "mount-wrong-capacity": mount_wrong_capacity_input,
    "restore-progress-failed": restore_progress_failed_input,
    "mount-event-failed": mount_event_failed_input,
    "partial-restore": partial_restore_input,
    "rollback-completed": rollback_completed_input,
}

SCENARIO_NAMES = tuple(sorted(SCENARIO_BUILDERS.keys()))


def build_scenario(name: str) -> RestoreInput:
    """Build a named scenario by key (see :data:`SCENARIO_NAMES`)."""
    try:
        builder = SCENARIO_BUILDERS[name]
    except KeyError:
        raise KeyError(
            "unknown scenario %r; available: %s" % (name, ", ".join(SCENARIO_NAMES))
        )
    return builder()
