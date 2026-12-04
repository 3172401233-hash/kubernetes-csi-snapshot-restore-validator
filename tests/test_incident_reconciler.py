# -*- coding: utf-8 -*-
import json
import unittest

from csi_restore import Reconciler, build_scenario
from csi_restore.errors import ErrorCode
from csi_restore.statemachine import RestoreState


class StaleSnapshotContentIncidentTests(unittest.TestCase):
    def setUp(self):
        self.report = Reconciler().reconcile(build_scenario("incident-stale-link"))

    def test_state_fails_at_volume_stage(self):
        self.assertEqual(self.report.state, RestoreState.FAILED.value)
        self.assertEqual(self.report.failure_stage, "volume_ready")
        self.assertFalse(self.report.healthy)
        self.assertEqual(self.report.counts["critical"], 4)

    def test_error_mapping_covers_root_cause_chain(self):
        codes = set(self.report.error_map.keys())
        for code in (
            ErrorCode.VOLUME_STALE_CONTENT_ASSOCIATION.value,
            ErrorCode.VOLUME_LINKED_TO_OTHER_SNAPSHOT.value,
            ErrorCode.PV_REUSES_SOURCE_VOLUME.value,
            ErrorCode.MOUNT_CAPACITY_MISMATCH.value,
            ErrorCode.PV_CAPACITY_LARGER_THAN_INTENT.value,
        ):
            self.assertIn(code, codes, "missing code %s" % code)

        stale = self.report.error_map[
            ErrorCode.VOLUME_STALE_CONTENT_ASSOCIATION.value
        ][0]
        self.assertEqual(stale["expected"], "vsc-db-snap-2026")
        self.assertEqual(stale["actual"], "vsc-db-old-2025")
        refs = [ref["name"] for ref in stale["refs"]]
        self.assertIn("pv-db-restore-new", refs)
        self.assertIn("vsc-db-old-2025", refs)

        # Object-level mapping locates both the new PV and the stale content.
        object_map = self.report.object_error_map
        self.assertIn(
            ErrorCode.VOLUME_STALE_CONTENT_ASSOCIATION.value,
            object_map["persistentvolume/pv-db-restore-new"],
        )
        self.assertIn(
            ErrorCode.VOLUME_STALE_CONTENT_ASSOCIATION.value,
            object_map["volumesnapshotcontent/vsc-db-old-2025"],
        )

    def test_stage_availability_computed_per_stage(self):
        by_stage = {stage.stage: stage for stage in self.report.stage_statuses}
        self.assertTrue(by_stage["snapshot_resolved"].reached)
        self.assertTrue(by_stage["snapshot_ready"].reached)
        self.assertTrue(by_stage["pvc_bound"].reached)
        self.assertFalse(by_stage["volume_ready"].reached)
        self.assertFalse(by_stage["capacity_verified"].reached)
        # The wrong mount is locally consistent with the corrupt PV (handle
        # matches), so the mount stage's own checks pass, but the pipeline
        # never reaches it because the volume/capacity gates failed upstream.
        self.assertTrue(by_stage["mount_verified"].present)
        self.assertTrue(by_stage["mount_verified"].ok)
        self.assertFalse(by_stage["mount_verified"].reached)
        self.assertFalse(by_stage["completed"].reached)

        volume_stage = by_stage["volume_ready"]
        volume_names = {view.name for view in volume_stage.available_volumes}
        snapshot_names = {view.name for view in volume_stage.available_snapshots}
        self.assertIn("pv-db-restore-new", volume_names)
        self.assertIn("vsc-db-old-2025", snapshot_names)
        self.assertIn("vsc-db-snap-2026", snapshot_names)

        # Inventory entities carry the stages where they are usable.
        pv_view = next(v for v in self.report.inventory
                       if v.kind == "PersistentVolume" and v.name == "pv-db-restore-new")
        self.assertIn("pvc_bound", pv_view.available_at)
        self.assertIn("volume_ready", pv_view.available_at)

    def test_running_pod_is_blocked_as_mounted_wrong(self):
        self.assertEqual(len(self.report.blocked_pods), 1)
        pod = self.report.blocked_pods[0]
        self.assertEqual(pod.pod_ref.namespace, "app-ns")
        self.assertEqual(pod.pod_ref.name, "db-app")
        self.assertEqual(pod.phase, "Running")
        self.assertTrue(pod.ready)
        self.assertTrue(pod.mounted_wrong)
        self.assertIn(ErrorCode.VOLUME_STALE_CONTENT_ASSOCIATION.value, pod.reason_codes)
        self.assertIn(ErrorCode.MOUNT_CAPACITY_MISMATCH.value, pod.reason_codes)

    def test_recovery_order_is_ordered_runbook(self):
        actions = self.report.recovery_order
        self.assertGreaterEqual(len(actions), 6)
        self.assertEqual([action.order for action in actions],
                         list(range(1, len(actions) + 1)))
        phases = [action.phase for action in actions]
        self.assertEqual(phases, sorted(phases))

        slugs = [action.action for action in actions]
        self.assertEqual(actions[0].group, "stop_workload")
        self.assertEqual(actions[0].action, "delete_blocked_pod")
        self.assertEqual(actions[0].target.name, "db-app")

        rollback_index = slugs.index("rollback_restore_pvc")
        recreate_index = slugs.index("recreate_restore_pvc")
        provenance_index = slugs.index("verify_volume_provenance")
        remount_index = slugs.index("restart_workload_pods")
        verify_index = slugs.index("verify_mount_events")
        self.assertLess(rollback_index, recreate_index)
        self.assertLess(recreate_index, provenance_index)
        self.assertLess(provenance_index, remount_index)
        self.assertLess(remount_index, verify_index)

        rollback_action = next(a for a in actions if a.action == "rollback_restore_pvc")
        self.assertIn("保留", rollback_action.detail)
        self.assertIn("VolumeSnapshotContent", rollback_action.detail)

        # Rollback steps are exposed as a dedicated subset.
        rollback_slugs = [a.action for a in self.report.rollback_steps]
        self.assertIn("rollback_restore_pvc", rollback_slugs)

    def test_report_is_json_serializable_and_contains_graph_ids(self):
        payload = json.loads(self.report.to_json())
        text = self.report.to_json()
        self.assertIn("vsc-db-old-2025", text)
        self.assertIn("vol-old-db-001", text)
        self.assertIn("snap-db-old-002", text)
        self.assertEqual(payload["state"], "failed")
        self.assertTrue(payload["error_catalog"][
            ErrorCode.VOLUME_STALE_CONTENT_ASSOCIATION.value]["severity"] == "critical")

    def test_state_history_ends_in_failed(self):
        self.assertEqual(self.report.state_history[-1], RestoreState.FAILED.value)
        self.assertIn(RestoreState.PVC_BOUND.value, self.report.state_history)


if __name__ == "__main__":
    unittest.main()
