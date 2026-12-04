# -*- coding: utf-8 -*-
import json
import unittest

from csi_restore import Reconciler, build_scenario
from csi_restore.errors import ErrorCode
from csi_restore.statemachine import RestoreState


def reconcile(name):
    return Reconciler().reconcile(build_scenario(name))


class CrossNamespaceSnapshotTests(unittest.TestCase):
    def test_cross_namespace_binding_restores_healthy(self):
        report = reconcile("healthy-cross-namespace")

        self.assertEqual(report.state, RestoreState.COMPLETED.value)
        self.assertTrue(report.healthy)
        self.assertEqual(report.findings, [])
        self.assertEqual(report.blocked_pods, [])
        self.assertEqual(report.recovery_order, [])

        resolved = next(s for s in report.stage_statuses
                        if s.stage == "snapshot_resolved")
        self.assertTrue(resolved.reached)
        snapshot_views = resolved.available_snapshots
        kinds = {(view.kind, view.name) for view in snapshot_views}
        self.assertIn(("VolumeSnapshot", "db-snapshot"), kinds)
        self.assertIn(("VolumeSnapshotContent", "vsc-db-snap-2026"), kinds)

        # The cluster-scoped VSC explicitly refs the restore namespace; the
        # source PVC lives in a different namespace and is not part of the
        # target chain.
        vsc = build_scenario("healthy-cross-namespace").snapshot_contents[0]
        self.assertEqual(vsc.ref_namespace, "restore-ns")
        self.assertEqual(vsc.ref_name, "db-snapshot")
        self.assertIn("data-ns", vsc.annotations["csi.example.com/source-namespace"])

        payload = json.loads(report.to_json())
        self.assertEqual(payload["state"], "completed")
        self.assertEqual(payload["target"]["namespace"], "restore-ns")

    def test_cross_namespace_ref_mismatch_is_mapped_and_blocks_pod(self):
        report = reconcile("cross-namespace-ref-mismatch")

        self.assertEqual(report.state, RestoreState.FAILED.value)
        self.assertEqual(report.failure_stage, "snapshot_resolved")
        code = ErrorCode.CROSS_NS_REF_MISMATCH.value
        self.assertIn(code, report.error_map)
        finding = report.error_map[code][0]
        self.assertEqual(finding["expected"], "restore-ns/db-snapshot")
        self.assertEqual(finding["actual"], "wrong-ns/db-snapshot")

        # The wrong VSC is located through the VS binding and appears in the
        # object error map.
        object_map = report.object_error_map
        self.assertIn("volumesnapshotcontent/vsc-cross-2026", object_map)
        self.assertIn(code, object_map["volumesnapshotcontent/vsc-cross-2026"])

        self.assertEqual(len(report.blocked_pods), 1)
        blocked = report.blocked_pods[0]
        self.assertEqual(blocked.pod_ref.name, "db-app")
        self.assertEqual(blocked.pod_ref.namespace, "restore-ns")
        self.assertIn(code, blocked.reason_codes)

        actions = report.recovery_order
        slugs = [action.action for action in actions]
        self.assertIn("fix_snapshot_content_ref", slugs)
        fix = next(action for action in actions if action.action == "fix_snapshot_content_ref")
        self.assertEqual(fix.target.name, "vsc-cross-2026")
        # Ref repair must happen before waiting for PVC binding / remount.
        self.assertLess(
            slugs.index("fix_snapshot_content_ref"),
            slugs.index("wait_pvc_binding"),
        )
        self.assertEqual([a.order for a in actions], list(range(1, len(actions) + 1)))

    def test_cross_namespace_mismatch_plan_has_no_rollback(self):
        report = reconcile("cross-namespace-ref-mismatch")
        groups = {action.group for action in report.recovery_order}
        self.assertNotIn("rollback", groups)
        self.assertNotIn("rollback_restore_pvc",
                         [a.action for a in report.recovery_order])


if __name__ == "__main__":
    unittest.main()
