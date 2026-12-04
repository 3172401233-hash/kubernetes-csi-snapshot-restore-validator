# -*- coding: utf-8 -*-
"""Stable error codes, severity levels and the remediation catalog.

Error codes are the contract consumed by tests and operators: they never
change between releases. Human-readable summaries and remediation hints are
provided in Chinese to match the task context.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class Severity(str, Enum):
    CRITICAL = "critical"  # restore integrity broken / impossible -> FAILED
    ERROR = "error"        # pipeline blocked, needs action -> PARTIAL/FAILED
    WARNING = "warning"    # suspicious but not blocking
    INFO = "info"


class ErrorCode(str, Enum):
    # --- Snapshot resolution -------------------------------------------------
    SNAPSHOT_NOT_FOUND = "E_SNAPSHOT_NOT_FOUND"
    SNAPSHOT_CONTENT_NOT_FOUND = "E_SNAPSHOT_CONTENT_NOT_FOUND"
    SNAPSHOT_NOT_READY = "E_SNAPSHOT_NOT_READY"
    CONTENT_NOT_READY = "E_CONTENT_NOT_READY"
    SNAPSHOT_HANDLE_MISSING = "E_SNAPSHOT_HANDLE_MISSING"
    SNAPSHOT_SIZE_UNKNOWN = "E_SNAPSHOT_SIZE_UNKNOWN"
    CROSS_NS_REF_MISMATCH = "E_CROSS_NS_REF_MISMATCH"
    DRIVER_MISMATCH = "E_DRIVER_MISMATCH"

    # --- PVC / PV binding ----------------------------------------------------
    PVC_DATA_SOURCE_INVALID = "E_PVC_DATA_SOURCE_INVALID"
    PVC_NOT_BOUND = "E_PVC_NOT_BOUND"
    PVC_MISSING = "E_PVC_MISSING"
    PV_NOT_FOUND = "E_PV_NOT_FOUND"
    PV_CLAIM_REF_MISMATCH = "E_PV_CLAIM_REF_MISMATCH"
    PV_CLAIM_REF_UNSET = "E_PV_CLAIM_REF_UNSET"
    PV_PHASE_INVALID = "E_PV_PHASE_INVALID"
    PV_VOLUME_HANDLE_MISSING = "E_PV_VOLUME_HANDLE_MISSING"

    # --- Stale backend association (the reported incident) -------------------
    VOLUME_STALE_CONTENT_ASSOCIATION = "E_VOLUME_STALE_CONTENT_ASSOCIATION"
    VOLUME_LINKED_TO_OTHER_SNAPSHOT = "E_VOLUME_LINKED_TO_OTHER_SNAPSHOT"
    PV_REUSES_SOURCE_VOLUME = "E_PV_REUSES_SOURCE_VOLUME"
    VOLUME_PROVENANCE_UNVERIFIED = "E_VOLUME_PROVENANCE_UNVERIFIED"

    # --- Capacity chain ------------------------------------------------------
    REQUEST_SMALLER_THAN_SNAPSHOT = "E_REQUEST_SMALLER_THAN_SNAPSHOT"
    PV_CAPACITY_BELOW_REQUEST = "E_PV_CAPACITY_BELOW_REQUEST"
    PV_CAPACITY_BELOW_SNAPSHOT = "E_PV_CAPACITY_BELOW_SNAPSHOT"
    PV_CAPACITY_LARGER_THAN_INTENT = "E_PV_CAPACITY_LARGER_THAN_INTENT"
    MOUNT_CAPACITY_MISMATCH = "E_MOUNT_CAPACITY_MISMATCH"
    MOUNT_VS_PV_CAPACITY = "E_MOUNT_VS_PV_CAPACITY"
    MOUNT_HANDLE_MISMATCH = "E_MOUNT_HANDLE_MISMATCH"

    # --- Mounts, pods and restore progress ----------------------------------
    MOUNT_EVENT_FAILED = "E_MOUNT_EVENT_FAILED"
    POD_NOT_READY = "E_POD_NOT_READY"
    RESTORE_PROGRESS_FAILED = "E_RESTORE_PROGRESS_FAILED"
    ROLLBACK_FAILED = "E_ROLLBACK_FAILED"


@dataclass(frozen=True)
class ErrorSpec:
    code: ErrorCode
    severity: Severity
    summary: str
    remediation: str


ERROR_CATALOG: Dict[ErrorCode, ErrorSpec] = {
    ErrorCode.SNAPSHOT_NOT_FOUND: ErrorSpec(
        ErrorCode.SNAPSHOT_NOT_FOUND, Severity.CRITICAL,
        "恢复 PVC 的 dataSource 指向的 VolumeSnapshot 不存在",
        "在 PVC 同命名空间创建/导入对应 VolumeSnapshot；跨命名空间场景应创建集群级 "
        "VolumeSnapshotContent 并正确设置 volumeSnapshotRef。",
    ),
    ErrorCode.SNAPSHOT_CONTENT_NOT_FOUND: ErrorSpec(
        ErrorCode.SNAPSHOT_CONTENT_NOT_FOUND, Severity.CRITICAL,
        "VolumeSnapshot 未绑定或找不到 VolumeSnapshotContent",
        "检查 status.boundVolumeSnapshotContentName，创建/修复 VolumeSnapshotContent "
        "绑定，确认 readyToUse=true 且 snapshotHandle 非空。",
    ),
    ErrorCode.SNAPSHOT_NOT_READY: ErrorSpec(
        ErrorCode.SNAPSHOT_NOT_READY, Severity.ERROR,
        "VolumeSnapshot 尚未 readyToUse",
        "等待快照控制器完成快照；检查 VolumeSnapshotClass 与 CSI driver 状态。",
    ),
    ErrorCode.CONTENT_NOT_READY: ErrorSpec(
        ErrorCode.CONTENT_NOT_READY, Severity.ERROR,
        "VolumeSnapshotContent 尚未 readyToUse",
        "等待 CSI 快照完成；检查后端快照状态与 driver 日志。",
    ),
    ErrorCode.SNAPSHOT_HANDLE_MISSING: ErrorSpec(
        ErrorCode.SNAPSHOT_HANDLE_MISSING, Severity.CRITICAL,
        "VolumeSnapshotContent 缺少后端 snapshotHandle",
        "后端快照未真正创建；重新触发快照或修复 VSC 的 status.snapshotHandle。",
    ),
    ErrorCode.SNAPSHOT_SIZE_UNKNOWN: ErrorSpec(
        ErrorCode.SNAPSHOT_SIZE_UNKNOWN, Severity.WARNING,
        "快照 restoreSize 未知，无法校验容量链路",
        "补齐 VolumeSnapshot.status.restoreSize / VSC restoreSize 后重新对账。",
    ),
    ErrorCode.CROSS_NS_REF_MISMATCH: ErrorSpec(
        ErrorCode.CROSS_NS_REF_MISMATCH, Severity.CRITICAL,
        "VolumeSnapshotContent.volumeSnapshotRef 与所绑定的 VolumeSnapshot 命名空间/名称不一致",
        "修正 VSC 的 spec.volumeSnapshotRef.namespace/name/uid，使其指向目标命名空间中的恢复快照；"
        "跨命名空间共享快照必须通过集群级 VSC 显式建立引用。",
    ),
    ErrorCode.DRIVER_MISMATCH: ErrorSpec(
        ErrorCode.DRIVER_MISMATCH, Severity.ERROR,
        "快照内容与 PV 使用的 CSI driver 不一致",
        "让恢复 PVC 的 StorageClass / PV.csi.driver 与 VolumeSnapshotContent.driver 保持一致，"
        "或使用对应 driver 的快照重新恢复。",
    ),
    ErrorCode.PVC_DATA_SOURCE_INVALID: ErrorSpec(
        ErrorCode.PVC_DATA_SOURCE_INVALID, Severity.ERROR,
        "PVC dataSource 不是 snapshot.storage.k8s.io/VolumeSnapshot",
        "将 PVC spec.dataSource 设置为 apiGroup=snapshot.storage.k8s.io、kind=VolumeSnapshot、"
        "name=<快照名>。",
    ),
    ErrorCode.PVC_NOT_BOUND: ErrorSpec(
        ErrorCode.PVC_NOT_BOUND, Severity.ERROR,
        "恢复 PVC 尚未 Bound 到 PV",
        "检查 StorageClass、容量与 provisioner 日志；等待动态供给完成或修复绑定。",
    ),
    ErrorCode.PVC_MISSING: ErrorSpec(
        ErrorCode.PVC_MISSING, Severity.CRITICAL,
        "目标恢复 PVC 在当前状态中不存在",
        "若已执行回滚，按恢复顺序重新创建 PVC；否则检查对象是否被误删。",
    ),
    ErrorCode.PV_NOT_FOUND: ErrorSpec(
        ErrorCode.PV_NOT_FOUND, Severity.CRITICAL,
        "PVC status.volumeName 指向的 PV 不存在",
        "修复 PVC/PV 绑定；必要时回滚该恢复 PVC 并重新从快照供给。",
    ),
    ErrorCode.PV_CLAIM_REF_MISMATCH: ErrorSpec(
        ErrorCode.PV_CLAIM_REF_MISMATCH, Severity.CRITICAL,
        "PV.spec.claimRef 与恢复 PVC 的命名空间/名称/UID 不匹配",
        "该 PV 可能属于旧声明；不要复用，回滚错误 PVC/PV 后重新从快照创建。",
    ),
    ErrorCode.PV_CLAIM_REF_UNSET: ErrorSpec(
        ErrorCode.PV_CLAIM_REF_UNSET, Severity.WARNING,
        "PV 缺少 claimRef",
        "动态供给的 PV 应带 claimRef；手工导入的 PV 需补全 claimRef。",
    ),
    ErrorCode.PV_PHASE_INVALID: ErrorSpec(
        ErrorCode.PV_PHASE_INVALID, Severity.ERROR,
        "PV 阶段不是 Bound（Available/Released/Failed）",
        "Released/Failed 的 PV 不可用于恢复；回滚并重新供给。",
    ),
    ErrorCode.PV_VOLUME_HANDLE_MISSING: ErrorSpec(
        ErrorCode.PV_VOLUME_HANDLE_MISSING, Severity.ERROR,
        "PV 缺少 csi.volumeHandle，无法定位后端卷",
        "修复 PV/CSI 供给结果；缺少后端句柄的 PV 不能挂载。",
    ),
    ErrorCode.VOLUME_STALE_CONTENT_ASSOCIATION: ErrorSpec(
        ErrorCode.VOLUME_STALE_CONTENT_ASSOCIATION, Severity.CRITICAL,
        "新恢复 PV 的后端卷仍关联旧 VolumeSnapshotContent（事故根因）",
        "停止并删除使用该 PVC 的 Pod，回滚错误恢复 PVC/PV（保留快照与旧 VSC），"
        "确认供给请求携带当前 VSC 的 snapshotHandle 后重新恢复。",
    ),
    ErrorCode.VOLUME_LINKED_TO_OTHER_SNAPSHOT: ErrorSpec(
        ErrorCode.VOLUME_LINKED_TO_OTHER_SNAPSHOT, Severity.CRITICAL,
        "PV 记录的快照来源句柄与当前 VolumeSnapshotContent.snapshotHandle 不一致",
        "后端卷是从另一个（旧）快照创建的；回滚并使用正确快照句柄重新创建卷。",
    ),
    ErrorCode.PV_REUSES_SOURCE_VOLUME: ErrorSpec(
        ErrorCode.PV_REUSES_SOURCE_VOLUME, Severity.CRITICAL,
        "恢复 PV 的 volumeHandle 等于旧快照的源卷句柄，即复用了原始卷而非新恢复卷",
        "不得把原始业务卷当作恢复卷；回滚错误绑定并从快照创建全新后端卷。",
    ),
    ErrorCode.VOLUME_PROVENANCE_UNVERIFIED: ErrorSpec(
        ErrorCode.VOLUME_PROVENANCE_UNVERIFIED, Severity.WARNING,
        "PV 未记录快照来源，无法证明卷由当前快照恢复",
        "在 PV 的 CSI volumeAttributes 中补充 snapshotHandle / VolumeSnapshotContent 关联后重新对账。",
    ),
    ErrorCode.REQUEST_SMALLER_THAN_SNAPSHOT: ErrorSpec(
        ErrorCode.REQUEST_SMALLER_THAN_SNAPSHOT, Severity.CRITICAL,
        "PVC 申请容量小于快照 restoreSize，CSI 无法把快照恢复到更小的卷",
        "将 PVC requests.storage 扩容到不小于快照容量（PVC 只支持扩容），或改用更小的快照。",
    ),
    ErrorCode.PV_CAPACITY_BELOW_REQUEST: ErrorSpec(
        ErrorCode.PV_CAPACITY_BELOW_REQUEST, Severity.CRITICAL,
        "PV 容量小于 PVC 申请容量",
        "删除错误绑定并按 PVC 申请容量重新供给；检查 StorageClass 容量限制。",
    ),
    ErrorCode.PV_CAPACITY_BELOW_SNAPSHOT: ErrorSpec(
        ErrorCode.PV_CAPACITY_BELOW_SNAPSHOT, Severity.CRITICAL,
        "PV 容量小于快照 restoreSize",
        "恢复卷必须不小于快照；回滚并以 max(PVC 申请, 快照大小) 重新创建。",
    ),
    ErrorCode.PV_CAPACITY_LARGER_THAN_INTENT: ErrorSpec(
        ErrorCode.PV_CAPACITY_LARGER_THAN_INTENT, Severity.ERROR,
        "PV 容量大于恢复意图容量（max(PVC 申请, 快照大小)），疑似绑定到旧卷",
        "核对 PV 来源；若为旧卷复用，按回滚流程重新恢复。",
    ),
    ErrorCode.MOUNT_CAPACITY_MISMATCH: ErrorSpec(
        ErrorCode.MOUNT_CAPACITY_MISMATCH, Severity.CRITICAL,
        "挂载事件上报的容量与恢复意图容量不一致，应用挂载了错误容量",
        "立即隔离工作负载，按错误卷关联流程回滚并重新恢复，重启 Pod 后核对挂载容量。",
    ),
    ErrorCode.MOUNT_VS_PV_CAPACITY: ErrorSpec(
        ErrorCode.MOUNT_VS_PV_CAPACITY, Severity.CRITICAL,
        "挂载事件上报容量与 PV 容量不一致，挂载的可能是错误设备",
        "检查节点挂载/设备映射；回滚错误 PV 并重新挂载正确恢复卷。",
    ),
    ErrorCode.MOUNT_HANDLE_MISMATCH: ErrorSpec(
        ErrorCode.MOUNT_HANDLE_MISMATCH, Severity.CRITICAL,
        "挂载事件的 volumeHandle 与 PV.csi.volumeHandle 不一致",
        "节点挂载了其他后端卷；清理挂载并按恢复顺序重建绑定。",
    ),
    ErrorCode.MOUNT_EVENT_FAILED: ErrorSpec(
        ErrorCode.MOUNT_EVENT_FAILED, Severity.ERROR,
        "最近一次挂载事件失败",
        "查看 MountEvent reason/message（如挂载参数、CSI 节点插件、容量问题），修复后重启 Pod 触发重试。",
    ),
    ErrorCode.POD_NOT_READY: ErrorSpec(
        ErrorCode.POD_NOT_READY, Severity.WARNING,
        "引用恢复 PVC 的 Pod 尚未 Running/Ready",
        "等待调度与挂载；若存在失败挂载事件，按对应错误处理并删除 Pod 触发重建。",
    ),
    ErrorCode.RESTORE_PROGRESS_FAILED: ErrorSpec(
        ErrorCode.RESTORE_PROGRESS_FAILED, Severity.CRITICAL,
        "恢复进度上报为 failed",
        "读取 progress.message/lastError，按阶段错误映射修复后重新触发对账/恢复。",
    ),
    ErrorCode.ROLLBACK_FAILED: ErrorSpec(
        ErrorCode.ROLLBACK_FAILED, Severity.CRITICAL,
        "回滚流程上报失败",
        "人工检查残留 PVC/PV/挂载与后端卷，手动清理后再重新恢复。",
    ),
}


@dataclass
class ErrorFinding:
    """A single detected problem with stable code and locatable references."""

    code: ErrorCode
    stage: str
    message: str
    severity: Optional[Severity] = None
    refs: List[Any] = field(default_factory=list)
    expected: Optional[str] = None
    actual: Optional[str] = None
    remediation: Optional[str] = None

    @property
    def severity_value(self) -> str:
        spec_severity = ERROR_CATALOG[self.code].severity
        return (self.severity or spec_severity).value

    def to_dict(self) -> Dict[str, Any]:
        from .serialize import to_jsonable

        return {
            "code": self.code.value,
            "severity": self.severity_value,
            "stage": self.stage,
            "message": self.message,
            "refs": [to_jsonable(ref) for ref in self.refs],
            "expected": self.expected,
            "actual": self.actual,
            "remediation": self.remediation or ERROR_CATALOG[self.code].remediation,
        }


def catalog_dict() -> Dict[str, Dict[str, str]]:
    """Return the full error mapping catalog as plain JSON-able data."""
    return {
        code.value: {
            "severity": spec.severity.value,
            "summary": spec.summary,
            "remediation": spec.remediation,
        }
        for code, spec in ERROR_CATALOG.items()
    }
