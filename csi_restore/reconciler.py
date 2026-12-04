# -*- coding: utf-8 -*-
"""Deterministic offline reconciler for CSI snapshot restore.

The reconciler consumes a :class:`~csi_restore.models.RestoreInput` snapshot
and evaluates the restore pipeline stage by stage:

``request_received -> snapshot_resolved -> snapshot_ready -> pvc_bound ->
volume_ready -> capacity_verified -> mount_verified -> completed``

For every stage it records which snapshots and volumes are available, runs
the integrity/capacity/mount checks, maps problems to stable error codes and
finally derives the FSM state, blocked pods and an ordered recovery runbook.

No Kubernetes API or network access is involved.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .errors import ErrorCode, ErrorFinding, Severity
from .models import (
    MountEvent,
    ObjectRef,
    PersistentVolume,
    PersistentVolumeClaim,
    Pod,
    RestoreInput,
    VolumeSnapshot,
    VolumeSnapshotContent,
)
from .quantity import format_bytes
from .report import BlockedPod, EntityView, ReconcileReport, RecoveryAction, StageStatus
from .statemachine import RestoreEvent, RestoreStateMachine, RestoreState

STAGE_REQUEST = "request_received"
STAGE_RESOLVED = "snapshot_resolved"
STAGE_READY = "snapshot_ready"
STAGE_BOUND = "pvc_bound"
STAGE_VOLUME = "volume_ready"
STAGE_CAPACITY = "capacity_verified"
STAGE_MOUNT = "mount_verified"
STAGE_COMPLETED = "completed"

STAGE_ORDER: Tuple[Tuple[str, str], ...] = (
    (STAGE_REQUEST, "恢复请求已提交（PVC 存在）"),
    (STAGE_RESOLVED, "VolumeSnapshot / VolumeSnapshotContent 已解析"),
    (STAGE_READY, "快照 ready 且后端句柄/容量可用"),
    (STAGE_BOUND, "PVC 已 Bound 且 PV/claimRef 匹配"),
    (STAGE_VOLUME, "恢复卷已创建且来源关联当前快照"),
    (STAGE_CAPACITY, "快照/PVC/PV/挂载容量链路一致"),
    (STAGE_MOUNT, "挂载事件成功且句柄/容量匹配"),
    (STAGE_COMPLETED, "Pod Running/Ready 且挂载正确"),
)

STAGE_INDEX: Dict[str, int] = {key: index for index, (key, _) in enumerate(STAGE_ORDER)}

FAILED_PROGRESS_STATES = {"failed", "error", "failure"}
PARTIAL_PROGRESS_STATES = {"partial", "degraded", "stalled", "blocked"}

# Integrity codes that can only be fixed by rolling the bad restore back and
# re-creating the PVC/PV from the correct snapshot.
ROLLBACK_CODES = (
    ErrorCode.VOLUME_STALE_CONTENT_ASSOCIATION,
    ErrorCode.VOLUME_LINKED_TO_OTHER_SNAPSHOT,
    ErrorCode.PV_REUSES_SOURCE_VOLUME,
    ErrorCode.MOUNT_CAPACITY_MISMATCH,
    ErrorCode.MOUNT_VS_PV_CAPACITY,
    ErrorCode.MOUNT_HANDLE_MISMATCH,
    ErrorCode.PV_CLAIM_REF_MISMATCH,
    ErrorCode.PV_NOT_FOUND,
    ErrorCode.PV_CAPACITY_BELOW_REQUEST,
    ErrorCode.PV_CAPACITY_BELOW_SNAPSHOT,
    ErrorCode.PV_CAPACITY_LARGER_THAN_INTENT,
)

ROLLBACK_CODE_PRIORITY = (
    ErrorCode.VOLUME_STALE_CONTENT_ASSOCIATION,
    ErrorCode.PV_REUSES_SOURCE_VOLUME,
    ErrorCode.VOLUME_LINKED_TO_OTHER_SNAPSHOT,
    ErrorCode.MOUNT_CAPACITY_MISMATCH,
    ErrorCode.MOUNT_VS_PV_CAPACITY,
    ErrorCode.MOUNT_HANDLE_MISMATCH,
    ErrorCode.PV_CLAIM_REF_MISMATCH,
    ErrorCode.PV_NOT_FOUND,
    ErrorCode.PV_CAPACITY_BELOW_REQUEST,
    ErrorCode.PV_CAPACITY_BELOW_SNAPSHOT,
    ErrorCode.PV_CAPACITY_LARGER_THAN_INTENT,
)


class _EvalContext:
    """Mutable evaluation state for one target restore."""

    def __init__(self, data: RestoreInput, target_ref: ObjectRef, pvc: Optional[PersistentVolumeClaim]):
        self.data = data
        self.target_ref = target_ref
        self.pvc = pvc
        self.vs: Optional[VolumeSnapshot] = None
        self.vsc: Optional[VolumeSnapshotContent] = None
        self.pv: Optional[PersistentVolume] = None
        self.old_vsc: Optional[VolumeSnapshotContent] = None
        self.pods: List[Pod] = []
        self.events: List[MountEvent] = []
        self.latest_event: Optional[MountEvent] = None
        self.latest_success: Optional[MountEvent] = None
        self.snapshot_size: Optional[int] = None
        self.capacity_chain: Dict[str, Any] = {}
        self.findings: List[ErrorFinding] = []
        self.stages: Dict[str, StageStatus] = {
            key: StageStatus(stage=key, title=title) for key, title in STAGE_ORDER
        }
        self.inventory: Dict[Tuple[str, str, str], EntityView] = {}

    def add_finding(
        self,
        code: ErrorCode,
        stage: str,
        message: str,
        refs: Optional[List[ObjectRef]] = None,
        expected: Optional[str] = None,
        actual: Optional[str] = None,
        severity: Optional[Severity] = None,
    ) -> ErrorFinding:
        finding = ErrorFinding(
            code=code,
            stage=stage,
            message=message,
            severity=severity,
            refs=[ref for ref in (refs or []) if ref is not None],
            expected=expected,
            actual=actual,
        )
        self.findings.append(finding)
        if stage in self.stages:
            self.stages[stage].codes.append(code.value)
        return finding

    def record(self, stage: str, view: EntityView) -> EntityView:
        """Register an entity as available at ``stage`` and return canonical view."""
        key = (view.kind, view.namespace or "", view.name)
        canonical = self.inventory.get(key)
        if canonical is None:
            view.available_at = [stage]
            self.inventory[key] = view
            canonical = view
        else:
            if stage not in canonical.available_at:
                canonical.available_at.append(stage)
            if canonical.handle is None and view.handle is not None:
                canonical.handle = view.handle
            if canonical.capacity_bytes is None and view.capacity_bytes is not None:
                canonical.capacity_bytes = view.capacity_bytes
            canonical.ready = bool(canonical.ready or view.ready)
        stage_status = self.stages[stage]
        if view.kind in ("VolumeSnapshot", "VolumeSnapshotContent"):
            stage_status.available_snapshots.append(canonical)
        else:
            stage_status.available_volumes.append(canonical)
        return canonical

    def codes_present(self) -> set:
        return {finding.code for finding in self.findings}

    def has(self, code: ErrorCode) -> bool:
        return code in self.codes_present()


class Reconciler:
    """Reconcile one restore target and produce a :class:`ReconcileReport`."""

    def reconcile(self, data: RestoreInput) -> ReconcileReport:
        target_ref, pvc = self._select_target(data)
        ctx = _EvalContext(data, target_ref, pvc)

        self._collect_runtime(ctx)
        self._eval_request(ctx)
        self._eval_resolved(ctx)
        self._eval_snapshot_ready(ctx)
        self._eval_bound(ctx)
        self._eval_volume_ready(ctx)
        self._eval_capacity(ctx)
        self._eval_mount(ctx)
        self._eval_completed(ctx)
        self._mark_reached(ctx)

        machine, state, failure_stage = self._derive_state(ctx)
        blocked_pods = self._build_blocked_pods(ctx)
        actions = self._build_recovery_order(ctx, state)
        rollback_steps = [action for action in actions if action.group == "rollback"]

        return self._build_report(
            ctx, machine, state, failure_stage, blocked_pods, actions, rollback_steps
        )

    # -- target selection -----------------------------------------------------

    def _select_target(self, data: RestoreInput) -> Tuple[ObjectRef, Optional[PersistentVolumeClaim]]:
        progress = data.progress
        name = data.target_pvc_name or (progress.target_pvc_name if progress else None)
        namespace = data.target_namespace or (progress.target_namespace if progress else None)

        if name:
            pvc = data.get_pvc(namespace, name) if namespace else self._find_pvc_by_name(data, name)
            ref_namespace = namespace or (pvc.namespace if pvc else None)
            return ObjectRef("PersistentVolumeClaim", name, ref_namespace), pvc

        candidates = [pvc for pvc in data.pvcs if pvc.data_source_name]
        if not candidates and data.pvcs:
            candidates = list(data.pvcs)
        if not candidates:
            raise ValueError(
                "RestoreInput 中没有可对账的恢复 PVC：请提供 target_pvc_name，"
                "或在 pvcs 中包含带 dataSource 的恢复 PVC。"
            )
        candidates.sort(key=lambda pvc: (pvc.namespace, pvc.name))
        pvc = candidates[0]
        return pvc.ref, pvc

    @staticmethod
    def _find_pvc_by_name(data: RestoreInput, name: str) -> Optional[PersistentVolumeClaim]:
        for pvc in data.pvcs:
            if pvc.name == name:
                return pvc
        return None

    # -- runtime collection ---------------------------------------------------

    def _collect_runtime(self, ctx: _EvalContext) -> None:
        if ctx.pvc is not None:
            ctx.pods = ctx.data.pods_for_pvc(ctx.pvc)
            ctx.events = ctx.data.events_for_pvc(ctx.pvc)
        if ctx.events:
            ctx.latest_event = ctx.events[-1]
            successes = [event for event in ctx.events if event.success]
            ctx.latest_success = successes[-1] if successes else None

    # -- stage 0: request -----------------------------------------------------

    def _eval_request(self, ctx: _EvalContext) -> None:
        stage = ctx.stages[STAGE_REQUEST]
        pvc = ctx.pvc
        stage.present = pvc is not None
        if pvc is None:
            stage.missing.append("目标 PVC 不存在（可能已回滚删除）")
            stage.ok = False
            return
        if not pvc.data_source_name:
            ctx.add_finding(
                ErrorCode.PVC_DATA_SOURCE_INVALID, STAGE_REQUEST,
                "PVC %s 未声明 spec.dataSource，不是快照恢复 PVC。" % pvc.ref.display(),
                refs=[pvc.ref],
            )
            stage.ok = False
            return
        if pvc.data_source_kind != "VolumeSnapshot" or \
                pvc.data_source_api_group != "snapshot.storage.k8s.io":
            ctx.add_finding(
                ErrorCode.PVC_DATA_SOURCE_INVALID, STAGE_REQUEST,
                "PVC %s dataSource 类型为 %s/%s，期望 snapshot.storage.k8s.io/VolumeSnapshot。"
                % (pvc.ref.display(), pvc.data_source_api_group, pvc.data_source_kind),
                refs=[pvc.ref],
                expected="snapshot.storage.k8s.io/VolumeSnapshot",
                actual="%s/%s" % (pvc.data_source_api_group, pvc.data_source_kind),
            )
            stage.ok = False
            return
        stage.ok = True

    # -- stage 1: snapshot resolution ----------------------------------------

    def _eval_resolved(self, ctx: _EvalContext) -> None:
        stage = ctx.stages[STAGE_RESOLVED]
        pvc = ctx.pvc
        if pvc is None:
            stage.present = False
            stage.ok = False
            return
        stage.present = True

        snapshot_name = pvc.data_source_name
        snapshot = ctx.data.find_snapshot(pvc.namespace, snapshot_name) if snapshot_name else None
        if snapshot is None:
            ctx.add_finding(
                ErrorCode.SNAPSHOT_NOT_FOUND, STAGE_RESOLVED,
                "PVC %s 的 dataSource VolumeSnapshot %s 在命名空间 %s 中不存在。"
                % (pvc.ref.display(), snapshot_name, pvc.namespace),
                refs=[pvc.ref],
                expected="VolumeSnapshot %s/%s" % (pvc.namespace, snapshot_name),
                actual="missing",
            )
            stage.missing.append("VolumeSnapshot %s/%s" % (pvc.namespace, snapshot_name))
            stage.ok = False
            return
        ctx.vs = snapshot
        ctx.record(STAGE_RESOLVED, EntityView(
            kind="VolumeSnapshot", name=snapshot.name, namespace=snapshot.namespace,
            capacity_bytes=snapshot.restore_size, ready=snapshot.ready_to_use,
            role="restore-source-snapshot",
        ))

        content_name = snapshot.bound_content_name
        if not content_name:
            ctx.add_finding(
                ErrorCode.SNAPSHOT_CONTENT_NOT_FOUND, STAGE_RESOLVED,
                "VolumeSnapshot %s 缺少 status.boundVolumeSnapshotContentName，尚未绑定内容对象。"
                % snapshot.ref.display(),
                refs=[snapshot.ref],
            )
            stage.missing.append("VolumeSnapshotContent 绑定")
            stage.ok = False
            return

        content = ctx.data.get_content(content_name)
        if content is None:
            ctx.add_finding(
                ErrorCode.SNAPSHOT_CONTENT_NOT_FOUND, STAGE_RESOLVED,
                "VolumeSnapshot %s 绑定的 VolumeSnapshotContent %s 不存在。"
                % (snapshot.ref.display(), content_name),
                refs=[snapshot.ref, ObjectRef("VolumeSnapshotContent", content_name)],
                expected=content_name, actual="missing",
            )
            stage.missing.append("VolumeSnapshotContent %s" % content_name)
            stage.ok = False
            return
        ctx.vsc = content
        ctx.record(STAGE_RESOLVED, EntityView(
            kind="VolumeSnapshotContent", name=content.name,
            handle=content.snapshot_handle, capacity_bytes=content.restore_size,
            ready=content.ready_to_use, role="snapshot-content",
        ))

        name_mismatch = bool(content.ref_name and content.ref_name != snapshot.name)
        namespace_mismatch = bool(
            content.ref_namespace and content.ref_namespace != snapshot.namespace
        )
        uid_mismatch = bool(content.ref_uid and snapshot.uid and content.ref_uid != snapshot.uid)
        if name_mismatch or namespace_mismatch or uid_mismatch:
            expected_ref = "%s/%s" % (snapshot.namespace, snapshot.name)
            actual_ref = "%s/%s" % (content.ref_namespace or "?", content.ref_name or "?")
            ctx.add_finding(
                ErrorCode.CROSS_NS_REF_MISMATCH, STAGE_RESOLVED,
                "VolumeSnapshotContent %s 的 volumeSnapshotRef=%s 与实际绑定的 "
                "VolumeSnapshot %s 不一致（uid_match=%s）；跨命名空间引用必须显式正确设置。"
                % (content.name, actual_ref, expected_ref, not uid_mismatch),
                refs=[content.ref, snapshot.ref],
                expected=expected_ref, actual=actual_ref,
            )
            stage.ok = False
            return
        stage.ok = True

    # -- stage 2: snapshot readiness -----------------------------------------

    def _eval_snapshot_ready(self, ctx: _EvalContext) -> None:
        stage = ctx.stages[STAGE_READY]
        snapshot = ctx.vs
        content = ctx.vsc
        stage.present = snapshot is not None or content is not None
        if snapshot is None or content is None:
            stage.missing.append("快照链未完整解析，无法验证就绪状态")
            stage.ok = False
            return

        ctx.record(STAGE_READY, EntityView(
            kind="VolumeSnapshot", name=snapshot.name, namespace=snapshot.namespace,
            capacity_bytes=snapshot.restore_size, ready=snapshot.ready_to_use,
            role="restore-source-snapshot",
        ))
        ctx.record(STAGE_READY, EntityView(
            kind="VolumeSnapshotContent", name=content.name,
            handle=content.snapshot_handle, capacity_bytes=content.restore_size,
            ready=content.ready_to_use, role="snapshot-content",
        ))

        blocking = False
        if not snapshot.ready_to_use:
            ctx.add_finding(
                ErrorCode.SNAPSHOT_NOT_READY, STAGE_READY,
                "VolumeSnapshot %s readyToUse=false。" % snapshot.ref.display(),
                refs=[snapshot.ref],
            )
            blocking = True
        if not content.ready_to_use:
            ctx.add_finding(
                ErrorCode.CONTENT_NOT_READY, STAGE_READY,
                "VolumeSnapshotContent %s readyToUse=false。" % content.name,
                refs=[content.ref],
            )
            blocking = True
        if not content.snapshot_handle:
            ctx.add_finding(
                ErrorCode.SNAPSHOT_HANDLE_MISSING, STAGE_READY,
                "VolumeSnapshotContent %s 缺少 snapshotHandle，后端快照不可用。" % content.name,
                refs=[content.ref],
            )
            blocking = True

        snapshot_size = content.restore_size if content.restore_size is not None \
            else snapshot.restore_size
        ctx.snapshot_size = snapshot_size
        if snapshot_size is None:
            ctx.add_finding(
                ErrorCode.SNAPSHOT_SIZE_UNKNOWN, STAGE_READY,
                "快照 %s/%s 未提供 restoreSize，容量链只能做部分校验。"
                % (snapshot.namespace, snapshot.name),
                refs=[snapshot.ref, content.ref],
            )
        stage.ok = not blocking

    # -- stage 3: PVC binding -------------------------------------------------

    def _eval_bound(self, ctx: _EvalContext) -> None:
        stage = ctx.stages[STAGE_BOUND]
        pvc = ctx.pvc
        stage.present = pvc is not None
        if pvc is None:
            stage.ok = False
            return

        if pvc.phase != "Bound" or not pvc.volume_name:
            ctx.add_finding(
                ErrorCode.PVC_NOT_BOUND, STAGE_BOUND,
                "PVC %s 当前 phase=%s、volumeName=%r，尚未绑定 PV。"
                % (pvc.ref.display(), pvc.phase, pvc.volume_name),
                refs=[pvc.ref], actual="phase=%s volumeName=%s" % (pvc.phase, pvc.volume_name),
            )
            stage.missing.append("PVC Bound（phase=%s）" % pvc.phase)
            stage.ok = False
            return

        pv = ctx.data.get_pv(pvc.volume_name)
        if pv is None:
            ctx.add_finding(
                ErrorCode.PV_NOT_FOUND, STAGE_BOUND,
                "PVC %s 的 volumeName=%s 在 PV 列表中不存在。"
                % (pvc.ref.display(), pvc.volume_name),
                refs=[pvc.ref, ObjectRef("PersistentVolume", pvc.volume_name)],
                expected=pvc.volume_name, actual="missing",
            )
            stage.ok = False
            return
        ctx.pv = pv
        ctx.record(STAGE_BOUND, EntityView(
            kind="PersistentVolume", name=pv.name, handle=pv.volume_handle,
            capacity_bytes=pv.capacity, ready=pv.phase == "Bound", role="bound-pv",
        ))

        blocking = False
        if pv.claim_ref_name or pv.claim_ref_namespace:
            if pv.claim_ref_name != pvc.name or (
                pv.claim_ref_namespace and pv.claim_ref_namespace != pvc.namespace
            ):
                ctx.add_finding(
                    ErrorCode.PV_CLAIM_REF_MISMATCH, STAGE_BOUND,
                    "PV %s 的 claimRef=%s 与恢复 PVC %s 不匹配（可能绑定了旧声明的 PV）。"
                    % (pv.name, pv.claim_ref.display(), pvc.ref.display()),
                    refs=[pv.ref, pvc.ref],
                    expected=pvc.ref.display(), actual=pv.claim_ref.display(),
                )
                blocking = True
        else:
            ctx.add_finding(
                ErrorCode.PV_CLAIM_REF_UNSET, STAGE_BOUND,
                "PV %s 没有 claimRef。" % pv.name, refs=[pv.ref],
            )

        if pv.phase != "Bound":
            ctx.add_finding(
                ErrorCode.PV_PHASE_INVALID, STAGE_BOUND,
                "PV %s phase=%s，期望 Bound。" % (pv.name, pv.phase),
                refs=[pv.ref], expected="Bound", actual=pv.phase,
            )
            blocking = True
        stage.ok = not blocking

    # -- stage 4: volume provenance (the incident root cause) -----------------

    def _eval_volume_ready(self, ctx: _EvalContext) -> None:
        stage = ctx.stages[STAGE_VOLUME]
        pv = ctx.pv
        content = ctx.vsc
        stage.present = pv is not None
        if pv is None:
            stage.missing.append("已绑定 PV 的来源校验")
            stage.ok = False
            return

        blocking = False
        if not pv.volume_handle:
            ctx.add_finding(
                ErrorCode.PV_VOLUME_HANDLE_MISSING, STAGE_VOLUME,
                "PV %s 缺少 csi.volumeHandle。" % pv.name, refs=[pv.ref],
            )
            blocking = True

        if content is not None and content.driver and pv.driver and content.driver != pv.driver:
            ctx.add_finding(
                ErrorCode.DRIVER_MISMATCH, STAGE_VOLUME,
                "VSC %s driver=%s 与 PV %s driver=%s 不一致。"
                % (content.name, content.driver, pv.name, pv.driver),
                refs=[pv.ref, content.ref], expected=content.driver, actual=pv.driver,
            )
            blocking = True

        if content is not None:
            ctx.record(STAGE_VOLUME, EntityView(
                kind="VolumeSnapshotContent", name=content.name,
                handle=content.snapshot_handle, capacity_bytes=content.restore_size,
                ready=content.ready_to_use, role="current-snapshot-content",
            ))

        expected_handle = content.snapshot_handle if content is not None else None
        if pv.source_snapshot_handle and expected_handle and \
                pv.source_snapshot_handle != expected_handle:
            ctx.add_finding(
                ErrorCode.VOLUME_LINKED_TO_OTHER_SNAPSHOT, STAGE_VOLUME,
                "PV %s 的恢复来源 snapshotHandle=%s，与当前 VSC %s 的 snapshotHandle=%s 不一致："
                "后端卷来自另一个（旧）快照。"
                % (pv.name, pv.source_snapshot_handle,
                   content.name if content else "?", expected_handle),
                refs=[pv.ref] + ([content.ref] if content else []),
                expected=expected_handle, actual=pv.source_snapshot_handle,
            )
            blocking = True

        if pv.linked_snapshot_content and content is not None and \
                pv.linked_snapshot_content != content.name:
            stale_name = pv.linked_snapshot_content
            old_content = ctx.data.get_content(stale_name)
            ctx.old_vsc = old_content
            refs = [pv.ref, ObjectRef("VolumeSnapshotContent", stale_name)]
            if old_content is not None:
                refs.append(old_content.ref)
            ctx.add_finding(
                ErrorCode.VOLUME_STALE_CONTENT_ASSOCIATION, STAGE_VOLUME,
                "事故特征：新恢复 PV %s 的后端卷仍关联旧 VolumeSnapshotContent %s"
                "（当前恢复应关联 %s）。旧内容 snapshotHandle=%s、源卷=%s。"
                % (pv.name, stale_name, content.name,
                   old_content.snapshot_handle if old_content else "unknown",
                   old_content.source_volume_handle if old_content else "unknown"),
                refs=refs, expected=content.name, actual=stale_name,
            )
            if old_content is not None:
                ctx.record(STAGE_VOLUME, EntityView(
                    kind="VolumeSnapshotContent", name=old_content.name,
                    handle=old_content.snapshot_handle,
                    capacity_bytes=old_content.restore_size,
                    ready=old_content.ready_to_use, role="stale-snapshot-content",
                ))
            blocking = True

        source_volume_handle = None
        if ctx.old_vsc is not None and ctx.old_vsc.source_volume_handle:
            source_volume_handle = ctx.old_vsc.source_volume_handle
        elif pv.source_volume_handle:
            source_volume_handle = pv.source_volume_handle
        if pv.volume_handle and source_volume_handle and pv.volume_handle == source_volume_handle:
            ctx.add_finding(
                ErrorCode.PV_REUSES_SOURCE_VOLUME, STAGE_VOLUME,
                "PV %s 的 volumeHandle=%s 等于旧快照的源卷句柄，说明新 PVC 复用了原始业务卷，"
                "而不是从快照创建的新恢复卷。" % (pv.name, pv.volume_handle),
                refs=[pv.ref] + ([ctx.old_vsc.ref] if ctx.old_vsc else []),
                expected="newly restored volume handle", actual=pv.volume_handle,
            )
            blocking = True

        if not pv.source_snapshot_handle and not pv.linked_snapshot_content:
            ctx.add_finding(
                ErrorCode.VOLUME_PROVENANCE_UNVERIFIED, STAGE_VOLUME,
                "PV %s 未记录快照来源字段，无法证明它由当前快照恢复。" % pv.name,
                refs=[pv.ref],
            )

        ctx.record(STAGE_VOLUME, EntityView(
            kind="PersistentVolume", name=pv.name, handle=pv.volume_handle,
            capacity_bytes=pv.capacity, ready=not blocking, role="restored-volume",
        ))
        stage.ok = not blocking

    # -- stage 5: capacity chain ---------------------------------------------

    def _eval_capacity(self, ctx: _EvalContext) -> None:
        stage = ctx.stages[STAGE_CAPACITY]
        pvc = ctx.pvc
        pv = ctx.pv
        requested = pvc.requested if pvc is not None else None
        snapshot_size = ctx.snapshot_size
        pv_capacity = pv.capacity if pv is not None else None
        mounted = ctx.latest_success.mounted_capacity if ctx.latest_success is not None else None
        intent_candidates = [value for value in (requested, snapshot_size) if value is not None]
        intent = max(intent_candidates) if intent_candidates else None
        ctx.capacity_chain = {
            "pvc_request_bytes": requested,
            "pvc_request_display": format_bytes(requested),
            "snapshot_size_bytes": snapshot_size,
            "snapshot_size_display": format_bytes(snapshot_size),
            "pv_capacity_bytes": pv_capacity,
            "pv_capacity_display": format_bytes(pv_capacity),
            "mounted_capacity_bytes": mounted,
            "mounted_capacity_display": format_bytes(mounted),
            "expected_intent_bytes": intent,
            "expected_intent_display": format_bytes(intent),
        }
        stage.present = any(
            value is not None for value in (requested, snapshot_size, pv_capacity, mounted)
        )

        blocking = False
        if requested is not None and snapshot_size is not None and requested < snapshot_size:
            ctx.add_finding(
                ErrorCode.REQUEST_SMALLER_THAN_SNAPSHOT, STAGE_CAPACITY,
                "PVC 申请容量 %s 小于快照 restoreSize %s；CSI 不允许把快照恢复到更小的卷。"
                % (format_bytes(requested), format_bytes(snapshot_size)),
                refs=[pvc.ref],
                expected="requests.storage >= %s" % format_bytes(snapshot_size),
                actual=format_bytes(requested),
            )
            blocking = True
        if pv_capacity is not None and requested is not None and pv_capacity < requested:
            ctx.add_finding(
                ErrorCode.PV_CAPACITY_BELOW_REQUEST, STAGE_CAPACITY,
                "PV %s 容量 %s 小于 PVC 申请 %s。"
                % (pv.name, format_bytes(pv_capacity), format_bytes(requested)),
                refs=[pv.ref, pvc.ref],
                expected="pv.capacity >= %s" % format_bytes(requested),
                actual=format_bytes(pv_capacity),
            )
            blocking = True
        if pv_capacity is not None and snapshot_size is not None and pv_capacity < snapshot_size:
            ctx.add_finding(
                ErrorCode.PV_CAPACITY_BELOW_SNAPSHOT, STAGE_CAPACITY,
                "PV %s 容量 %s 小于快照大小 %s。"
                % (pv.name, format_bytes(pv_capacity), format_bytes(snapshot_size)),
                refs=[pv.ref],
                expected="pv.capacity >= %s" % format_bytes(snapshot_size),
                actual=format_bytes(pv_capacity),
            )
            blocking = True
        if pv_capacity is not None and intent is not None and pv_capacity > intent:
            ctx.add_finding(
                ErrorCode.PV_CAPACITY_LARGER_THAN_INTENT, STAGE_CAPACITY,
                "PV %s 容量 %s 大于恢复意图容量 %s（max(申请, 快照)），疑似绑定到旧的更大卷。"
                % (pv.name, format_bytes(pv_capacity), format_bytes(intent)),
                refs=[pv.ref],
                expected=format_bytes(intent), actual=format_bytes(pv_capacity),
            )
            blocking = True
        if mounted is not None and pv_capacity is not None and mounted != pv_capacity:
            ctx.add_finding(
                ErrorCode.MOUNT_VS_PV_CAPACITY, STAGE_CAPACITY,
                "挂载事件上报容量 %s 与 PV %s 容量 %s 不一致，节点可能挂载了错误设备。"
                % (format_bytes(mounted), pv.name, format_bytes(pv_capacity)),
                refs=[ctx.latest_success.pod_ref, pv.ref],
                expected=format_bytes(pv_capacity), actual=format_bytes(mounted),
            )
            blocking = True
        if mounted is not None and intent is not None and mounted != intent:
            ctx.add_finding(
                ErrorCode.MOUNT_CAPACITY_MISMATCH, STAGE_CAPACITY,
                "应用实际挂载容量 %s 与恢复意图容量 %s 不一致（错误容量症状）。"
                % (format_bytes(mounted), format_bytes(intent)),
                refs=[ctx.latest_success.pod_ref] if ctx.latest_success else [],
                expected=format_bytes(intent), actual=format_bytes(mounted),
            )
            blocking = True

        if pv is not None:
            ctx.record(STAGE_CAPACITY, EntityView(
                kind="PersistentVolume", name=pv.name, handle=pv.volume_handle,
                capacity_bytes=pv.capacity, ready=not blocking, role="capacity-checked-volume",
            ))
        stage.ok = not blocking

    # -- stage 6: mount events ------------------------------------------------

    def _eval_mount(self, ctx: _EvalContext) -> None:
        stage = ctx.stages[STAGE_MOUNT]
        events = ctx.events
        stage.present = bool(events)
        if not events:
            stage.missing.append("暂无 MountEvent")
            stage.ok = False
            return

        blocking = False
        latest = ctx.latest_event
        if latest is not None and not latest.success:
            reason_text = latest.message or latest.reason or "mount failed"
            ctx.add_finding(
                ErrorCode.MOUNT_EVENT_FAILED, STAGE_MOUNT,
                "Pod %s/%s 最近挂载事件失败：%s"
                % (latest.namespace or ctx.target_ref.namespace or "-",
                   latest.pod_name, reason_text),
                refs=[latest.pod_ref, ctx.target_ref],
                actual=latest.reason or "failed",
            )
            blocking = True

        if ctx.latest_success is not None and ctx.pv is not None and \
                ctx.latest_success.volume_handle and ctx.pv.volume_handle and \
                ctx.latest_success.volume_handle != ctx.pv.volume_handle:
            ctx.add_finding(
                ErrorCode.MOUNT_HANDLE_MISMATCH, STAGE_MOUNT,
                "成功挂载事件的 volumeHandle=%s 与 PV %s 的 volumeHandle=%s 不一致。"
                % (ctx.latest_success.volume_handle, ctx.pv.name, ctx.pv.volume_handle),
                refs=[ctx.latest_success.pod_ref, ctx.pv.ref],
                expected=ctx.pv.volume_handle, actual=ctx.latest_success.volume_handle,
            )
            blocking = True

        if ctx.pv is not None:
            ctx.record(STAGE_MOUNT, EntityView(
                kind="PersistentVolume", name=ctx.pv.name, handle=ctx.pv.volume_handle,
                capacity_bytes=ctx.pv.capacity, ready=not blocking, role="mounted-volume",
            ))
        stage.ok = not blocking and latest is not None and latest.success

    # -- stage 7: workload completion -----------------------------------------

    def _eval_completed(self, ctx: _EvalContext) -> None:
        stage = ctx.stages[STAGE_COMPLETED]
        pods = ctx.pods
        stage.present = bool(pods)
        if not pods:
            stage.missing.append("没有引用该 PVC 的 Pod")
            stage.ok = False
            return

        blocking = False
        ready_running_pod = False
        for pod in pods:
            if pod.phase == "Failed":
                ctx.add_finding(
                    ErrorCode.POD_NOT_READY, STAGE_COMPLETED,
                    "Pod %s phase=Failed。" % pod.ref.display(), refs=[pod.ref],
                    severity=Severity.ERROR,
                )
                blocking = True
            elif not (pod.phase == "Running" and pod.ready):
                ctx.add_finding(
                    ErrorCode.POD_NOT_READY, STAGE_COMPLETED,
                    "Pod %s phase=%s ready=%s，尚未可用。"
                    % (pod.ref.display(), pod.phase, pod.ready),
                    refs=[pod.ref],
                )
            else:
                ready_running_pod = True

        mount_ok = ctx.stages[STAGE_MOUNT].ok
        stage.ok = not blocking and ready_running_pod and mount_ok

    def _mark_reached(self, ctx: _EvalContext) -> None:
        # ``present``/``ok`` are local per-stage evaluations; ``reached``
        # means the pipeline actually arrived at the stage, i.e. the stage
        # itself and every preceding stage passed their gates. Later stages
        # are still evaluated for diagnosis (and keep their local ok flag),
        # but they are not counted as reached once an upstream gate fails.
        upstream_reached = True
        for key, _ in STAGE_ORDER:
            status = ctx.stages[key]
            status.reached = bool(status.present and status.ok and upstream_reached)
            upstream_reached = status.reached

    # -- state derivation via the FSM ----------------------------------------

    def _derive_state(self, ctx: _EvalContext):
        machine = RestoreStateMachine()
        prefix = 0
        for key, _ in STAGE_ORDER:
            if ctx.stages[key].reached:
                prefix += 1
            else:
                break
        machine.replay_milestones(prefix)

        progress = ctx.data.progress
        rollback_state = progress.rollback_state if progress is not None else "none"

        if rollback_state == "completed":
            machine.handle(RestoreEvent.REQUEST_ROLLBACK)
            machine.handle(RestoreEvent.ROLLBACK_STARTED)
            machine.handle(RestoreEvent.ROLLBACK_COMPLETED)
            return machine, RestoreState.ROLLED_BACK, None

        if rollback_state == "failed":
            ctx.add_finding(
                ErrorCode.ROLLBACK_FAILED, "rollback",
                "恢复进度上报回滚失败：%s" % (progress.rollback_message or "unknown"),
                refs=[ctx.target_ref],
            )
            machine.handle(RestoreEvent.CHECK_FAILED)
            return machine, RestoreState.FAILED, "rollback"

        if rollback_state == "requested":
            machine.handle(RestoreEvent.REQUEST_ROLLBACK)
            return machine, RestoreState.ROLLBACK_REQUESTED, None

        if rollback_state == "in_progress":
            machine.handle(RestoreEvent.REQUEST_ROLLBACK)
            machine.handle(RestoreEvent.ROLLBACK_STARTED)
            return machine, RestoreState.ROLLING_BACK, None

        if progress is not None and (progress.reported_state or "").strip().lower() in \
                FAILED_PROGRESS_STATES:
            stage_key = progress.stage if progress.stage in STAGE_INDEX else machine.state.value
            if stage_key not in STAGE_INDEX:
                stage_key = STAGE_REQUEST
            ctx.add_finding(
                ErrorCode.RESTORE_PROGRESS_FAILED, stage_key,
                "恢复进度上报失败（state=%s, attempt=%s）：%s"
                % (progress.reported_state, progress.attempt,
                   progress.last_error or progress.message or "no detail"),
                refs=[ctx.target_ref], actual=progress.reported_state,
            )

        critical = [finding for finding in ctx.findings
                    if finding.severity_value == Severity.CRITICAL.value]
        if critical:
            failure_stage = min(
                (finding.stage for finding in critical),
                key=lambda stage: STAGE_INDEX.get(stage, len(STAGE_ORDER)),
            )
            machine.handle(RestoreEvent.CHECK_FAILED)
            return machine, RestoreState.FAILED, failure_stage

        has_error = any(
            finding.severity_value == Severity.ERROR.value for finding in ctx.findings
        )
        partial_signal = progress is not None and \
            (progress.reported_state or "").strip().lower() in PARTIAL_PROGRESS_STATES
        latest_mount_failed = ctx.latest_event is not None and not ctx.latest_event.success
        if has_error or partial_signal or latest_mount_failed:
            machine.handle(RestoreEvent.MARK_PARTIAL)
            blocking_stage = None
            for finding in ctx.findings:
                if finding.severity_value in (Severity.ERROR.value, Severity.CRITICAL.value):
                    blocking_stage = finding.stage
                    break
            return machine, RestoreState.PARTIAL, blocking_stage or machine.state.value

        return machine, machine.state, None

    # -- blocked pods ---------------------------------------------------------

    def _build_blocked_pods(self, ctx: _EvalContext) -> List[BlockedPod]:
        critical_codes: List[str] = []
        for finding in ctx.findings:
            code_value = finding.code.value
            if finding.severity_value == Severity.CRITICAL.value and code_value not in critical_codes:
                critical_codes.append(code_value)

        wrong_volume_codes = {
            ErrorCode.VOLUME_STALE_CONTENT_ASSOCIATION.value,
            ErrorCode.VOLUME_LINKED_TO_OTHER_SNAPSHOT.value,
            ErrorCode.PV_REUSES_SOURCE_VOLUME.value,
            ErrorCode.MOUNT_CAPACITY_MISMATCH.value,
            ErrorCode.MOUNT_VS_PV_CAPACITY.value,
            ErrorCode.MOUNT_HANDLE_MISMATCH.value,
        }
        chain_wrong = any(code in wrong_volume_codes for code in critical_codes)

        blocked: List[BlockedPod] = []
        for pod in ctx.pods:
            pod_failed_mounts = [
                event for event in ctx.events
                if event.pod_name == pod.name and not event.success
            ]
            not_ready = not (pod.phase == "Running" and pod.ready)
            codes: List[str] = []
            # Critical chain contradictions make every consumer pod unsafe even
            # when the pod itself reports Running/Ready (the incident case).
            for code_value in critical_codes:
                if code_value not in codes:
                    codes.append(code_value)
            if not_ready and ErrorCode.POD_NOT_READY.value not in codes:
                codes.append(ErrorCode.POD_NOT_READY.value)
            for event in pod_failed_mounts:
                if ErrorCode.MOUNT_EVENT_FAILED.value not in codes:
                    codes.append(ErrorCode.MOUNT_EVENT_FAILED.value)

            if not codes:
                continue

            has_successful_mount = any(
                event.pod_name == pod.name and event.success for event in ctx.events
            )
            mounted_wrong = chain_wrong and (
                pod.phase == "Running" or has_successful_mount or bool(pod_failed_mounts)
            )
            blocked.append(BlockedPod(
                pod_ref=pod.ref,
                phase=pod.phase,
                ready=pod.ready,
                pvc_ref=ctx.target_ref,
                reason_codes=codes,
                node_name=pod.node_name,
                mounted_wrong=mounted_wrong,
            ))
        return blocked

    # -- recovery order -------------------------------------------------------

    def _primary_rollback_code(self, ctx: _EvalContext) -> ErrorCode:
        present = ctx.codes_present()
        for code in ROLLBACK_CODE_PRIORITY:
            if code in present:
                return code
        return ErrorCode.VOLUME_STALE_CONTENT_ASSOCIATION

    def _build_recovery_order(self, ctx: _EvalContext, state: RestoreState) -> List[RecoveryAction]:
        raw_actions: List[Dict[str, Any]] = []

        def add(phase: int, group: str, action: str, title: str, reason: ErrorCode,
                target: Optional[ObjectRef] = None, detail: str = "") -> None:
            raw_actions.append({
                "phase": phase, "group": group, "action": action, "title": title,
                "reason_code": reason.value, "target": target, "detail": detail,
            })

        pvc = ctx.pvc
        progress = ctx.data.progress
        rollback_state = progress.rollback_state if progress is not None else "none"
        state_value = state.value
        rollback_done = state_value == RestoreState.ROLLED_BACK.value or \
            rollback_state == "completed"
        rollback_required = any(ctx.has(code) for code in ROLLBACK_CODES) or \
            rollback_state in ("requested", "in_progress", "failed")
        mount_broken = ctx.has(ErrorCode.MOUNT_EVENT_FAILED) or \
            ctx.has(ErrorCode.MOUNT_HANDLE_MISMATCH) or \
            ctx.has(ErrorCode.MOUNT_CAPACITY_MISMATCH) or \
            ctx.has(ErrorCode.MOUNT_VS_PV_CAPACITY)

        # Phase 10: stop / remove workloads that are using the bad volume.
        for pod in ctx.pods:
            has_event = any(event.pod_name == pod.name for event in ctx.events)
            using_volume = pod.phase in ("Running", "Failed") or has_event
            if not using_volume:
                continue
            if rollback_required or mount_broken:
                reason = self._primary_rollback_code(ctx) if rollback_required \
                    else ErrorCode.MOUNT_EVENT_FAILED
                slug = "delete_blocked_pod" if pod.phase == "Running" else "delete_failed_pod"
                add(
                    10, "stop_workload", slug,
                    "删除 Pod %s 以解除错误卷挂载" % pod.ref.display(),
                    reason, pod.ref,
                    "RWO 卷必须先卸载；删除 Pod 后由 Deployment/StatefulSet 重建并重新挂载。",
                )

        # Phase 15: explicit controller-reported failure without corruption.
        if ctx.has(ErrorCode.RESTORE_PROGRESS_FAILED) and not rollback_required:
            add(
                15, "retry", "retrigger_restore_reconcile",
                "重新触发恢复对账 / 重试 provisioning",
                ErrorCode.RESTORE_PROGRESS_FAILED, ctx.target_ref,
                "先处理 progress.last_error 指向的基础设施问题，再幂等重放快照恢复流程。",
            )

        # Phase 20: snapshot chain repair.
        if ctx.has(ErrorCode.SNAPSHOT_NOT_FOUND):
            snapshot_name = pvc.data_source_name if pvc is not None else ctx.target_ref.name
            namespace = pvc.namespace if pvc is not None else (ctx.target_ref.namespace or "")
            add(
                20, "repair_snapshot", "create_volume_snapshot",
                "在目标命名空间创建 VolumeSnapshot 并绑定可用 VSC",
                ErrorCode.SNAPSHOT_NOT_FOUND,
                ObjectRef("VolumeSnapshot", snapshot_name, namespace or None),
                "PVC dataSource 只解析同命名空间 VolumeSnapshot；跨命名空间复用快照时需创建集群级 "
                "VolumeSnapshotContent 并正确填写 volumeSnapshotRef。",
            )
        if ctx.has(ErrorCode.SNAPSHOT_CONTENT_NOT_FOUND):
            target = ctx.vs.ref if ctx.vs is not None else (
                ctx.vsc.ref if ctx.vsc is not None else ctx.target_ref)
            add(
                20, "repair_snapshot", "bind_snapshot_content",
                "创建或修复 VolumeSnapshotContent 绑定",
                ErrorCode.SNAPSHOT_CONTENT_NOT_FOUND, target,
                "设置 VS.status.boundVolumeSnapshotContentName，VSC.readyToUse=true 且 "
                "snapshotHandle 非空。",
            )
        if ctx.has(ErrorCode.CROSS_NS_REF_MISMATCH) and ctx.vsc is not None:
            add(
                20, "repair_snapshot", "fix_snapshot_content_ref",
                "修正 VSC 的 volumeSnapshotRef 命名空间/名称/UID",
                ErrorCode.CROSS_NS_REF_MISMATCH, ctx.vsc.ref,
                "应指向 %s；跨命名空间快照通过集群级 VSC 的 volumeSnapshotRef 显式关联。"
                % (ctx.vs.ref.display() if ctx.vs is not None else "目标 VolumeSnapshot"),
            )
        if ctx.has(ErrorCode.SNAPSHOT_NOT_READY) or \
                ctx.has(ErrorCode.CONTENT_NOT_READY) or \
                ctx.has(ErrorCode.SNAPSHOT_HANDLE_MISSING):
            target = ctx.vsc.ref if ctx.vsc is not None else (
                ctx.vs.ref if ctx.vs is not None else None)
            reason = ErrorCode.SNAPSHOT_HANDLE_MISSING if ctx.has(ErrorCode.SNAPSHOT_HANDLE_MISSING) \
                else (ErrorCode.CONTENT_NOT_READY if ctx.has(ErrorCode.CONTENT_NOT_READY)
                      else ErrorCode.SNAPSHOT_NOT_READY)
            add(
                21, "repair_snapshot", "wait_snapshot_ready",
                "等待快照 readyToUse 并确认 snapshotHandle",
                reason, target,
                "快照未就绪前不要创建/绑定恢复 PVC；检查 CSI driver 与后端快照状态。",
            )
        if ctx.has(ErrorCode.DRIVER_MISMATCH):
            add(
                22, "repair_snapshot", "align_csi_driver",
                "统一 VolumeSnapshotContent 与 PV 的 CSI driver",
                ErrorCode.DRIVER_MISMATCH,
                ctx.pv.ref if ctx.pv is not None else ctx.vsc.ref if ctx.vsc is not None else None,
                "恢复 PVC 的 StorageClass driver 必须与快照 VSC.driver 相同。",
            )

        # Phase 30: capacity correction that can be solved by expansion.
        if ctx.has(ErrorCode.REQUEST_SMALLER_THAN_SNAPSHOT) and pvc is not None:
            add(
                30, "capacity", "expand_pvc_request",
                "扩容 PVC requests.storage 至不小于快照容量",
                ErrorCode.REQUEST_SMALLER_THAN_SNAPSHOT, pvc.ref,
                "建议 requests.storage >= %s（当前 %s）；PVC 容量只允许向上扩容，"
                "扩容后确认 PV 与文件系统容量同步。"
                % (format_bytes(ctx.snapshot_size), format_bytes(pvc.requested)),
            )

        # Phase 40: rollback of the corrupted restore.
        if rollback_required and not rollback_done:
            rollback_reason = self._primary_rollback_code(ctx)
            if pvc is not None:
                add(
                    40, "rollback", "rollback_restore_pvc",
                    "回滚错误恢复：删除恢复 PVC，按 reclaimPolicy 清理错误 PV",
                    rollback_reason, pvc.ref,
                    "先删除/驱逐使用该 PVC 的 Pod 并确认卸载；保留 VolumeSnapshot、"
                    "当前与旧 VolumeSnapshotContent 以及后端快照，严禁删除快照；"
                    "删除 PVC 后检查 PV 是否被回收。",
                )
            if ctx.pv is not None and ctx.pv.reclaim_policy == "Retain":
                add(
                    41, "rollback", "delete_retained_pv",
                    "人工删除 Retain 策略遗留的错误 PV",
                    rollback_reason, ctx.pv.ref,
                    "PV reclaimPolicy=Retain，PVC 删除后 PV 仍保留；核对后端卷后人工删除 PV。",
                )
            if rollback_state in ("requested", "in_progress"):
                add(
                    42, "rollback", "complete_rollback_cleanup",
                    "确认回滚完成并清理节点残留挂载",
                    ErrorCode.ROLLBACK_FAILED if ctx.has(ErrorCode.ROLLBACK_FAILED)
                    else rollback_reason,
                    ctx.target_ref,
                    "核对 PVC/PV/Pod/MountEvent 已清理，节点 kubelet 无残留设备挂载。",
                )
        if ctx.has(ErrorCode.ROLLBACK_FAILED) and not rollback_required:
            add(
                40, "rollback", "manual_rollback_cleanup",
                "人工清理失败回滚的残留资源",
                ErrorCode.ROLLBACK_FAILED,
                ctx.pv.ref if ctx.pv is not None else ctx.target_ref,
                "检查残留 PVC/PV/挂载与后端卷，手动清理后再重新恢复。",
            )

        # Phase 50: re-restore or binding progression.
        if rollback_required or rollback_done:
            reason = self._primary_rollback_code(ctx) if rollback_required \
                else ErrorCode.VOLUME_STALE_CONTENT_ASSOCIATION
            target = pvc.ref if pvc is not None else ctx.target_ref
            add(
                50, "re_restore", "recreate_restore_pvc",
                "用正确的快照来源重新创建恢复 PVC",
                reason, target,
                "dataSource 指向正确的 VolumeSnapshot；requests.storage >= max(PVC 申请, 快照 %s)；"
                "StorageClass/driver 与 VSC 一致；确认供给 CreateVolume 携带当前 "
                "VSC.snapshotHandle=%s，而不是旧内容关联。"
                % (format_bytes(ctx.snapshot_size),
                   ctx.vsc.snapshot_handle if ctx.vsc is not None else "<current snapshotHandle>"),
            )
            add(
                51, "re_restore", "wait_pvc_bound",
                "等待新 PVC Bound 到新 PV",
                ErrorCode.PVC_NOT_BOUND if ctx.has(ErrorCode.PVC_NOT_BOUND) else reason,
                target,
                "确认新 PV 的 claimRef 指向新 PVC、phase=Bound。",
            )
            stale_content = ctx.vsc.name if ctx.vsc is not None else "<current VSC>"
            old_handle = ctx.old_vsc.source_volume_handle if ctx.old_vsc is not None else "old volume"
            add(
                52, "re_restore", "verify_volume_provenance",
                "校验新 PV 的快照来源关联",
                ErrorCode.VOLUME_STALE_CONTENT_ASSOCIATION, target,
                "PV.source_snapshot_handle 必须等于当前 VSC.snapshotHandle；"
                "PV.linked_snapshot_content 必须等于 %s；volumeHandle 不得等于旧源卷 %s。"
                % (stale_content, old_handle),
            )
            add(
                53, "re_restore", "verify_capacity_chain",
                "校验快照/PVC/PV/挂载容量链",
                ErrorCode.MOUNT_CAPACITY_MISMATCH, target,
                "PV 容量 >= max(PVC 申请, 快照大小)；最新 MountEvent.mountedCapacity 等于恢复意图容量。",
            )
        elif ctx.has(ErrorCode.PVC_NOT_BOUND):
            add(
                50, "re_restore", "wait_pvc_binding",
                "等待 PVC 完成绑定",
                ErrorCode.PVC_NOT_BOUND,
                pvc.ref if pvc is not None else ctx.target_ref,
                "检查 provisioner 日志与 StorageClass，等待 PVC phase=Bound。",
            )

        # Phase 60: bring workloads back / restart them only after a real
        # rollback-re-restore or a broken mount. A plain PVC expansion does
        # not require restarting the pod.
        pod_touched_volume = any(
            pod.phase in ("Running", "Failed")
            or any(event.pod_name == pod.name for event in ctx.events)
            for pod in ctx.pods
        )
        remount_needed = (
            rollback_required or rollback_done or mount_broken or pod_touched_volume
        )
        if remount_needed and state_value != RestoreState.COMPLETED.value:
            remount_reason = ErrorCode.MOUNT_EVENT_FAILED if ctx.has(ErrorCode.MOUNT_EVENT_FAILED) \
                else (self._primary_rollback_code(ctx) if rollback_required
                      else ErrorCode.POD_NOT_READY)
            add(
                60, "verify", "restart_workload_pods",
                "修复完成后恢复/重启工作负载以挂载正确卷",
                remount_reason, ctx.target_ref,
                "将 Deployment/StatefulSet 副本恢复或滚动重启，让 kubelet 重新挂载并触发新 MountEvent。",
            )

        # Phase 70: closing verification for any non-completed reconciliation.
        if state_value != RestoreState.COMPLETED.value and \
                (raw_actions or ctx.findings or ctx.pods or ctx.events):
            terminal_reason = ErrorCode.POD_NOT_READY
            for finding in ctx.findings:
                if finding.severity_value in (Severity.CRITICAL.value, Severity.ERROR.value):
                    terminal_reason = finding.code
                    break
            intent = ctx.capacity_chain.get("expected_intent_display", "期望容量")
            add(
                70, "verify", "verify_mount_events",
                "核对新的成功 MountEvent、volumeHandle 与容量",
                terminal_reason, ctx.target_ref,
                "最新 MountEvent.success=true；volumeHandle 等于新 PV；mountedCapacity=%s；"
                "Pod Running/Ready。" % intent,
            )

        raw_actions.sort(key=lambda item: item["phase"])
        return [
            RecoveryAction(
                order=index + 1,
                phase=item["phase"],
                group=item["group"],
                action=item["action"],
                title=item["title"],
                reason_code=item["reason_code"],
                target=item["target"],
                detail=item["detail"],
            )
            for index, item in enumerate(raw_actions)
        ]

    # -- report assembly ------------------------------------------------------

    def _build_report(
        self,
        ctx: _EvalContext,
        machine: RestoreStateMachine,
        state: RestoreState,
        failure_stage: Optional[str],
        blocked_pods: List[BlockedPod],
        actions: List[RecoveryAction],
        rollback_steps: List[RecoveryAction],
    ) -> ReconcileReport:
        furthest_index = 0
        for index, (key, _) in enumerate(STAGE_ORDER):
            if ctx.stages[key].reached:
                furthest_index = index
        current_stage = STAGE_ORDER[furthest_index][0]

        critical_count = sum(
            1 for finding in ctx.findings
            if finding.severity_value == Severity.CRITICAL.value
        )
        error_count = sum(
            1 for finding in ctx.findings
            if finding.severity_value == Severity.ERROR.value
        )
        warning_count = sum(
            1 for finding in ctx.findings
            if finding.severity_value == Severity.WARNING.value
        )
        healthy = state == RestoreState.COMPLETED and critical_count == 0 and error_count == 0

        progress = ctx.data.progress
        rollback_state = progress.rollback_state if progress is not None else "none"

        return ReconcileReport(
            target=ctx.target_ref,
            state=state.value,
            state_history=machine.snapshot_history(),
            current_stage=current_stage,
            failure_stage=failure_stage,
            healthy=healthy,
            findings=list(ctx.findings),
            stage_statuses=[ctx.stages[key] for key, _ in STAGE_ORDER],
            inventory=list(ctx.inventory.values()),
            blocked_pods=blocked_pods,
            recovery_order=actions,
            rollback_steps=rollback_steps,
            rollback_state=rollback_state,
            capacity_chain=ctx.capacity_chain,
            counts={
                "findings": len(ctx.findings),
                "critical": critical_count,
                "error": error_count,
                "warning": warning_count,
                "stages_reached": sum(1 for stage in ctx.stages.values() if stage.reached),
                "blocked_pods": len(blocked_pods),
                "recovery_actions": len(actions),
                "volume_snapshots": len(ctx.data.volume_snapshots),
                "snapshot_contents": len(ctx.data.snapshot_contents),
                "pvcs": len(ctx.data.pvcs),
                "pvs": len(ctx.data.pvs),
                "pods": len(ctx.data.pods),
                "mount_events": len(ctx.data.mount_events),
            },
            source_label=ctx.data.source_label,
        )
