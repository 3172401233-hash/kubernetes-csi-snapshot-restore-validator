# -*- coding: utf-8 -*-
import unittest

from csi_restore import Reconciler, build_scenario
from csi_restore.errors import ErrorCode
from csi_restore.statemachine import RestoreState


def reconcile(name):
    return Reconciler().reconcile(build_scenario(name))


class RestoreFailureTests(unittest.TestCase):
    def test_progress_failure_maps_and_orders_retry(self):
        report = reconcile("restore-progress-failed")
        self.assertEqual(report.state, RestoreState.FAILED.value)
        self.assertEqual(report.failure_stage, "pvc_bound")
        code = ErrorCode.RESTORE_PROGRESS_FAILED.value
        self.assertIn(code, report.error_map)
        finding = report.error_map[code][0]
        self.assertIn("deadline exceeded", finding["message"])

        slugs = [action.action for action in report.recovery_order]
        self.assertIn("retrigger_restore_reconcile", slugs)
        self.assertIn("wait_pvc_binding", slugs)
        # No corrupted volume exists, so no rollback action is emitted.
        self.assertNotIn("rollback_restore_pvc", slugs)
        self.assertEqual(report.blocked_pods[0].reason_codes[-1],
                         ErrorCode.POD_NOT_READY.value)

    def test_failed_mount_event_is_partial_with_pod_remediation(self):
        report = reconcile("mount-event-failed")
        self.assertEqual(report.state, RestoreState.PARTIAL.value)
        self.assertIn(ErrorCode.MOUNT_EVENT_FAILED.value, report.error_map)
        mount_finding = report.error_map[ErrorCode.MOUNT_EVENT_FAILED.value][0]
        self.assertIn("exit status 32", mount_finding["message"])

        self.assertEqual(len(report.blocked_pods), 1)
        pod = report.blocked_pods[0]
        self.assertIn(ErrorCode.MOUNT_EVENT_FAILED.value, pod.reason_codes)
        self.assertIn(ErrorCode.POD_NOT_READY.value, pod.reason_codes)

        slugs = [action.action for action in report.recovery_order]
        self.assertTrue(any(slug.startswith("delete_") for slug in slugs))
        self.assertIn("restart_workload_pods", slugs)
        self.assertIn("verify_mount_events", slugs)

    def test_partial_restore_waits_at_mount_stage(self):
        report = reconcile("partial-restore")
        self.assertEqual(report.state, RestoreState.PARTIAL.value)
        self.assertEqual(report.current_stage, "capacity_verified")
        self.assertFalse(
            next(s for s in report.stage_statuses if s.stage == "mount_verified").reached
        )
        self.assertEqual(len(report.blocked_pods), 1)
        self.assertEqual(report.blocked_pods[0].phase, "Pending")
        slugs = [a.action for a in report.recovery_order]
        self.assertIn("verify_mount_events", slugs)


class RollbackFlowTests(unittest.TestCase):
    def test_incident_plan_includes_rollback_before_rerestore(self):
        report = reconcile("incident-stale-link")
        slugs = [a.action for a in report.recovery_order]
        self.assertIn("rollback_restore_pvc", slugs)
        self.assertIn("recreate_restore_pvc", slugs)
        rollback = report.rollback_steps
        self.assertTrue(any(a.action == "rollback_restore_pvc" for a in rollback))
        self.assertEqual(report.rollback_state, "none")

    def test_rollback_completed_transitions_to_rolled_back_and_plans_rerestore(self):
        report = reconcile("rollback-completed")
        self.assertEqual(report.state, RestoreState.ROLLED_BACK.value)
        self.assertEqual(report.rollback_state, "completed")
        self.assertEqual(report.findings, [])

        slugs = [a.action for a in report.recovery_order]
        self.assertEqual(slugs[0], "recreate_restore_pvc")
        self.assertIn("wait_pvc_bound", slugs)
        self.assertIn("verify_volume_provenance", slugs)
        self.assertIn("verify_capacity_chain", slugs)
        # Rollback itself is already done: no rollback action is re-planned.
        self.assertNotIn("rollback_restore_pvc", slugs)

    def test_rollback_then_healthy_rerestore_converges(self):
        reconciler = Reconciler()

        incident = reconciler.reconcile(build_scenario("incident-stale-link"))
        self.assertEqual(incident.state, RestoreState.FAILED.value)

        post_rollback = reconciler.reconcile(build_scenario("rollback-completed"))
        self.assertEqual(post_rollback.state, RestoreState.ROLLED_BACK.value)

        rerestored = reconciler.reconcile(build_scenario("healthy-cross-namespace"))
        self.assertEqual(rerestored.state, RestoreState.COMPLETED.value)
        self.assertTrue(rerestored.healthy)
        self.assertEqual(rerestored.recovery_order, [])

    def test_rollback_in_progress_state(self):
        source = build_scenario("incident-stale-link")
        source.progress.rollback_state = "in_progress"
        report = Reconciler().reconcile(source)
        self.assertEqual(report.state, RestoreState.ROLLING_BACK.value)
        slugs = [a.action for a in report.recovery_order]
        self.assertIn("complete_rollback_cleanup", slugs)


if __name__ == "__main__":
    unittest.main()
