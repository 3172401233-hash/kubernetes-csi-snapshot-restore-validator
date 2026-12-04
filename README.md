# kubernetes-csi-snapshot-restore-validator

CSI 快照恢复状态机与离线对账器（Python 3.8.2，仅标准库）。

针对的事故场景：CSI 快照恢复创建了新的 `PVC`，但后端卷仍关联旧的
`VolumeSnapshotContent`（快照来源句柄 / VSC 关联未切换），应用启动后挂载了
错误容量（例如期望 10Gi，实际挂载到旧的 20Gi 卷）。本工具把采集到的
`VolumeSnapshot`、`VolumeSnapshotContent`、`PVC`、`PV`、容量、恢复进度和
`MountEvent` 作为纯数据输入，逐阶段计算“每个阶段可用的卷与快照”，输出：

- 稳定的**错误映射**（错误码、严重度、定位引用、期望/实际值、修复建议）；
- **阻塞 Pod** 列表（含“Running 但挂错卷”的 Pod）；
- 有序的**恢复顺序**（停 workload → 修快照引用 → 容量修正 → 回滚 → 重新恢复
  → 重挂载 → 校验）。

## 重要声明：不连接 Kubernetes

本项目**不连接 Kubernetes**，也不调用任何 CSI / Kubernetes API：

- 不读取 `kubeconfig`，不创建 API client，不发起网络请求；
- 所有输入都是内存中的 dataclass 对象或本地 JSON 夹具；
- 对账与恢复计划是纯函数式的离线分析结果，不会对集群执行任何变更；
- 恢复顺序是给操作者/上游控制器执行的 runbook，工具本身只产出计划。

因此它可以在没有集群、没有凭据的环境中运行，也适合作为 CI 中的回归校验。

## 环境与运行

- 目标运行时：**Python 3.8.2**（代码仅使用 3.8 兼容语法与标准库：
  `dataclasses`、`enum`、`json`、`argparse`、`unittest` 等；无第三方依赖）。
- 在更高版本 Python（如 3.14）上同样可以运行测试。

运行全部测试（任务要求的命令）：

```bash
python -m unittest -v
```

只跑某个测试模块：

```bash
python -m unittest tests.test_incident_reconciler -v
```

命令行演示（内置事故场景，输出 JSON 报告）：

```bash
python -m csi_restore --demo --scenario incident-stale-link
python -m csi_restore examples/incident.json
python -m csi_restore examples/healthy-cross-namespace.json --strict
```

`--strict` 时报告非健康则退出码为 1，可用于 CI 门禁；默认退出码为 0
（仅输出报告）。可用 `--output report.json` 写文件。

## 目录结构

```
csi_restore/
  quantity.py       # Kubernetes quantity 解析（10Gi/500Mi/...）与字节格式化
  models.py         # VolumeSnapshot/VolumeSnapshotContent/PVC/PV/Pod/MountEvent/Progress
  errors.py         # ErrorCode、Severity、错误目录（摘要 + 修复建议）、ErrorFinding
  statemachine.py   # RestoreState / RestoreEvent / 合法迁移表 / RestoreStateMachine
  report.py         # StageStatus、EntityView、BlockedPod、RecoveryAction、ReconcileReport
  reconciler.py     # Reconciler：八阶段评估、状态推导、阻塞 Pod、恢复顺序规划
  loader.py         # 本地 JSON -> RestoreInput（离线）
  scenarios.py      # 内置场景（测试与 CLI demo 共用）
  cli.py            # `python -m csi_restore`
examples/           # 由场景序列化的 JSON 输入夹具
tests/              # unittest 测试（40+ 用例）
```

## 输入模型

所有容量字段内部统一为**字节整数**；JSON 中可写 `"10Gi"` 这类 quantity 字符串，
加载器会自动解析。

| 输入 | 关键字段 | 校验作用 |
| --- | --- | --- |
| `VolumeSnapshot`（命名空间） | `ready_to_use`、`bound_content_name`、`restore_size`、`uid` | 快照是否存在/就绪、绑定哪个 VSC |
| `VolumeSnapshotContent`（集群级） | `driver`、`ready_to_use`、`snapshot_handle`、`restore_size`、`volumeSnapshotRef(namespace/name/uid)`、`source_volume_handle` | 后端快照句柄、跨命名空间引用、旧源卷关联 |
| `PersistentVolumeClaim` | `phase`、`requested`、`volume_name`、`data_source` | 恢复 PVC 的数据源与申请容量、绑定关系 |
| `PersistentVolume` | `phase`、`capacity`、`claimRef`、`csi.driver`、`volumeHandle`、`source_snapshot_handle`、`linked_snapshot_content` | 绑定合法性与**快照来源溯源**（事故根因检测） |
| `Pod` | `phase`、`ready`、`pvc_volumes`（volume→PVC）、`node` | 找出引用恢复 PVC 的阻塞 Pod |
| `MountEvent` | `success`、`volume_handle`、`mounted_capacity`、`reason/message`、`sequence` | 实际挂载句柄与容量、挂载失败 |
| `RestoreProgress` | `reported_state`、`stage`、`percent`、`last_error`、`rollback_state` | 控制器进度与回滚状态（可与对象事实矛盾，以对账为准） |

JSON 顶层结构示例（完整文件见 `examples/incident.json`）：

```json
{
  "target_namespace": "app-ns",
  "target_pvc_name": "db-restore",
  "volume_snapshots": [{"name": "db-snap", "namespace": "app-ns",
                        "ready_to_use": true, "bound_content_name": "vsc-db-snap-2026",
                        "restore_size": "10Gi"}],
  "snapshot_contents": [{"name": "vsc-db-snap-2026", "driver": "csi.example.com",
                         "ready_to_use": true, "snapshot_handle": "snap-db-0001",
                         "restore_size": "10Gi", "ref_namespace": "app-ns",
                         "ref_name": "db-snapshot"}],
  "pvcs": [{"name": "db-restore", "namespace": "app-ns", "phase": "Bound",
            "requested": "10Gi", "volume_name": "pv-db-restore-new",
            "data_source_name": "db-snap"}],
  "pvs": [{"name": "pv-db-restore-new", "phase": "Bound", "capacity": "20Gi",
           "claim_ref_namespace": "app-ns", "claim_ref_name": "db-restore",
           "driver": "csi.example.com", "volume_handle": "vol-old-db-001",
           "source_snapshot_handle": "snap-db-old-002",
           "linked_snapshot_content": "vsc-db-old-2025"}],
  "pods": [{"name": "db-app", "namespace": "app-ns", "phase": "Running",
            "ready": true, "pvc_volumes": {"data": "db-restore"}}],
  "mount_events": [{"pod_name": "db-app", "namespace": "app-ns",
                    "pvc_name": "db-restore", "success": true,
                    "volume_handle": "vol-old-db-001", "mounted_capacity": "20Gi"}]
}
```

## 状态机与阶段可用性

恢复管线被建模为 8 个顺序阶段。对账器对每个阶段给出本地评估
`present`（阶段产物是否存在）与 `ok`（该阶段自身检查是否通过），
`reached` 表示该阶段及其所有前置闸门均通过（流水线实际到达）；即使上游失败，
后续阶段仍会独立评估以便定位（例如错误挂载事件与错误 PV 句柄自洽）。
每个阶段还输出**可用的快照与卷**（`StageStatus.available_snapshots` /
`available_volumes`，并在报告 `inventory` 中汇总每个实体出现在哪些阶段）：

1. `request_received`：PVC 存在且 `dataSource` 为 `snapshot.storage.k8s.io/VolumeSnapshot`；
2. `snapshot_resolved`：按 PVC 命名空间解析 VS → `boundVolumeSnapshotContentName`
   → VSC，并校验集群级 VSC 的 `volumeSnapshotRef`；
3. `snapshot_ready`：VS/VSC `readyToUse`、`snapshotHandle` 非空、`restoreSize` 已知；
4. `pvc_bound`：PVC `Bound`、`volumeName` 指向 PV、`claimRef` 与 PVC 一致、PV 阶段合法；
5. `volume_ready`：PV 有 `volumeHandle`、driver 一致、**来源句柄/关联 VSC 指向当前快照**、
   未复用旧源卷句柄；
6. `capacity_verified`：容量链
   `意图容量 = max(PVC 申请, 快照大小)`，满足
   `PV ≥ 申请`、`PV ≥ 快照`，且挂载容量与 PV/意图一致；
7. `mount_verified`：最新 MountEvent 成功，`volumeHandle` 等于 PV；
8. `completed`：至少一个引用 PVC 的 Pod `Running/Ready` 且挂载校验通过。

FSM 状态包括：`init`、各里程碑状态、`in_progress`、`partial`（部分恢复/被阻塞）、
`failed`（完整性矛盾或进度上报失败）、`rollback_requested`、`rolling_back`、
`rolled_back`。非法迁移抛出 `InvalidTransition`；报告中的 `state_history` 记录
实际迁移轨迹。

状态推导规则：

- 回滚进度 `rollback_state=completed/requested/in_progress/failed` 优先映射到
  `rolled_back / rollback_requested / rolling_back / failed`；
- 存在 `critical` 级问题（快照缺失、跨命名空间引用错配、旧 VSC 关联、容量不可能、
  挂载容量/句柄错误、进度失败等）→ `failed`，并给出 `failure_stage`；
- 仅有 `error/warning` 级阻塞（挂载失败、Pod 未就绪、进度 `partial` 等）→ `partial`；
- 八阶段全部达成 → `completed`；否则停在当前里程碑状态（进行中）。

## 错误映射

报告同时提供：

- `error_map`：`ErrorCode -> ErrorFinding[]`（含 stage、message、refs、expected/actual、
  remediation）；
- `object_error_map`：对象键（如 `persistentvolume/pv-db-restore-new`）→ 错误码列表；
- `error_catalog`：全部错误码的严重度、中文摘要与修复建议；
- `findings`：按检测顺序排列的扁平问题列表。

主要错误码（完整目录见 `csi_restore/errors.py`）：

| 错误码 | 严重度 | 含义与典型恢复动作 |
| --- | --- | --- |
| `E_SNAPSHOT_NOT_FOUND` | critical | PVC dataSource 的 VS 不存在 → 创建 VS / 正确跨命名空间 VSC |
| `E_SNAPSHOT_CONTENT_NOT_FOUND` | critical | VS 未绑定或 VSC 缺失 → 修复绑定 |
| `E_CROSS_NS_REF_MISMATCH` | critical | VSC.volumeSnapshotRef 指向错误命名空间/名称/UID → 修正引用 |
| `E_SNAPSHOT_NOT_READY` / `E_CONTENT_NOT_READY` | error | 快照未就绪 → 等待 |
| `E_SNAPSHOT_HANDLE_MISSING` | critical | 后端 snapshotHandle 缺失 → 重新快照 |
| `E_PVC_NOT_BOUND` / `E_PV_NOT_FOUND` / `E_PV_CLAIM_REF_MISMATCH` | error/critical | 绑定链断裂或 claimRef 属于旧声明 |
| `E_VOLUME_STALE_CONTENT_ASSOCIATION` | critical | **事故根因**：新 PV 后端仍关联旧 VSC → 停 Pod、回滚、用当前句柄重恢复 |
| `E_VOLUME_LINKED_TO_OTHER_SNAPSHOT` | critical | PV 来源 snapshotHandle 与当前 VSC 不一致 |
| `E_PV_REUSES_SOURCE_VOLUME` | critical | PV.volumeHandle 等于旧快照源卷，复用了原始卷 |
| `E_REQUEST_SMALLER_THAN_SNAPSHOT` | critical | PVC 申请 < 快照大小 → 扩容 PVC 到 ≥ 快照（无需回滚） |
| `E_PV_CAPACITY_BELOW_REQUEST/SNAPSHOT` | critical | PV 容量不足 → 回滚并按 `max(申请, 快照)` 重建 |
| `E_PV_CAPACITY_LARGER_THAN_INTENT` | error | PV 大于意图容量，疑似旧卷 |
| `E_MOUNT_CAPACITY_MISMATCH` / `E_MOUNT_VS_PV_CAPACITY` | critical | 应用挂载了错误容量 |
| `E_MOUNT_HANDLE_MISMATCH` | critical | 挂载句柄与 PV 不一致（挂错设备） |
| `E_MOUNT_EVENT_FAILED` | error | 最近挂载失败 → 查 reason 后删 Pod 重试 |
| `E_POD_NOT_READY` | warning/error | 引用 PVC 的 Pod 未 Running/Ready |
| `E_RESTORE_PROGRESS_FAILED` | critical | 恢复进度上报 failed → 按阶段映射重试 |
| `E_ROLLBACK_FAILED` | critical | 回滚失败 → 人工清理残留 |

## 恢复顺序

`recovery_order` 是按阶段相位排序、编号连续的动作列表（`phase` 递增、同相位保持
依赖顺序）：

1. `phase=10 stop_workload`：删除/停止正在使用错误卷的 Pod（先缩容工作负载避免
   Deployment 立即重建）；Pending 且无挂载的 Pod 不在此列；
2. `phase=15 retry`：仅进度上报失败且无数据损坏时，重新触发对账/重试；
3. `phase=20-22 repair_snapshot`：创建缺失 VS、绑定 VSC、修正跨命名空间 ref、
   等待就绪、对齐 driver；
4. `phase=30 capacity`：可通过扩容解决的容量问题（`expand_pvc_request`）；
5. `phase=40-42 rollback`：`rollback_restore_pvc`（删除错误 PVC/PV，**保留快照与
   VSC**）、Retain PV 人工清理、确认回滚残留；
6. `phase=50-53 re_restore`：`recreate_restore_pvc`（携带正确 snapshotHandle 与
   容量）→ `wait_pvc_bound` → `verify_volume_provenance` → `verify_capacity_chain`；
7. `phase=60 verify`：修复后恢复/滚动重启工作负载；
8. `phase=70 verify`：核对新 MountEvent 的成功状态、句柄与容量、Pod Ready。

`rollback_steps` 是其中回滚动作的子集；当 `progress.rollback_state=completed`
（或状态为 `rolled_back`）时不再重复回滚，计划直接从重新创建 PVC 开始。

## Python API

```python
from csi_restore import Reconciler, build_scenario

report = Reconciler().reconcile(build_scenario("incident-stale-link"))
print(report.state, report.failure_stage, report.healthy)
print(report.error_map)              # 错误映射
for pod in report.blocked_pods:      # 阻塞 Pod
    print(pod.pod_ref.display(), pod.reason_codes, pod.mounted_wrong)
for action in report.recovery_order:  # 恢复顺序
    print(action.order, action.phase, action.action, action.reason_code)
print(report.to_json())              # 完整 JSON 报告
```

也可以从本地 JSON 加载：`from csi_restore import load_input_file; Reconciler().reconcile(load_input_file("examples/incident.json"))`。

## 测试覆盖

`python -m unittest` 会发现 `tests/` 下全部用例（40+），重点覆盖任务要求的三类场景：

- **跨命名空间快照**（`tests/test_cross_namespace.py`）：集群级 VSC 的
  `volumeSnapshotRef` 正确指向 `restore-ns` 时恢复 `completed`；ref 指向
  `wrong-ns` 时产出 `E_CROSS_NS_REF_MISMATCH`、阻塞 Pod 与
  `fix_snapshot_content_ref` 优先动作，且不产生回滚；
- **容量差异**（`tests/test_capacity.py`）：5Gi 快照恢复到 10Gi PVC 健康；
  PVC 申请 10Gi < 快照 20Gi 时要求扩容而非回滚；PV 8Gi < 申请 10Gi 触发回滚；
  PV 正确但挂载上报 20Gi/错误句柄时同时命中挂载容量与句柄错误；
- **恢复失败与回滚**（`tests/test_restore_failure_rollback.py`、
  `tests/test_incident_reconciler.py`）：进度 failed 映射与重试顺序；挂载失败进入
  `partial`；部分恢复停在 `capacity_verified`；事故场景完整断言旧 VSC 关联根因链、
  Running 但挂错的阻塞 Pod、`停 Pod → 回滚 → 重建 → 溯源校验 → 重启 → 校验`
  的顺序；`rolled_back` 后重新对账健康场景收敛到 `completed`；回滚进行中状态。

另有 `tests/test_statemachine.py`（合法/非法迁移、失败-回滚-重试链路）、
`tests/test_quantity.py`（quantity 解析）、`tests/test_cli_and_contract.py`
（CLI 子进程、JSON 夹具加载、README 离线契约）。

## 设计边界

- 本工具是**离线校验/计划生成器**：不模拟 CSI 后端，不执行删除/创建；真实集群中的
  扩容、挂载文件系统容量取整、StorageClass 最小容量等差异需在执行 runbook 时结合
  实际事件判断。
- 溯源字段（`PV.source_snapshot_handle`、`PV.linked_snapshot_content` 等）对应
  CSI `volumeContentSource` 与 PV `csi.volumeAttributes` 中可采集的关联信息；
  若输入完全缺少溯源字段，工具给出 `E_VOLUME_PROVENANCE_UNVERIFIED` 警告而非误判。
- 所有时间与顺序由输入中的 `timestamp/sequence` 决定，对账结果确定性、可重放。
