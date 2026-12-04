# -*- coding: utf-8 -*-
import unittest

from csi_restore import Reconciler, build_scenario
from csi_restore.errors import ErrorCode
from csi_restore.quantity import GIB
from csi_restore.statemachine import RestoreState


def reconcile(name):
    return Reconciler().reconcile(build_scenario(name))


class CapacityChainTests(unittest.TestCase):
    def test_restore_expansion_snapshot_smaller_than_request_is_healthy(self):
        report = reconcile("healthy-expansion")
        self.assertEqual(report.state, RestoreState.COMPLETED.value)
        self.assertTrue(report.healthy)
        chain = report.capacity_chain
        self.assertEqual(chain["snapshot_size_bytes"], 5 * GIB)
        self.assertEqual(chain["pvc_request_bytes"], 10 * GIB)
        self.assertEqual(chain["pv_capacity_bytes"], 10 * GIB)
        self.assertEqual(chain["mounted_capacity_bytes"], 10 * GIB)
        self.assertEqual(chain["expected_intent_bytes"], 10 * GIB)
        self.assertNotIn(ErrorCode.REQUEST_SMALLER_THAN_SNAPSHOT.value, report.error_map)

    def test_request_smaller_than_snapshot_requires_expansion_not_rollback(self):
        report = reconcile("capacity-request-smaller")
        code = ErrorCode.REQUEST_SMALLER_THAN_SNAPSHOT.value
        self.assertEqual(report.state, RestoreState.FAILED.value)
        self.assertIn(code, report.error_map)
        finding = report.error_map[code][0]
        self.assertEqual(finding["actual"], "10Gi")
        self.assertIn("20Gi", finding["expected"])

        slugs = [action.action for action in report.recovery_order]
        self.assertIn("expand_pvc_request", slugs)
        # Provenance is correct: expanding the PVC is the root-cause fix, no
        # rollback / re-restore is needed.
        self.assertNotIn("rollback_restore_pvc", slugs)
        expand = next(a for a in report.recovery_order if a.action == "expand_pvc_request")
        self.assertEqual(expand.phase, 30)
        self.assertEqual(expand.target.name, "db-cap")

    def test_pv_smaller_than_request_triggers_rollback(self):
        report = reconcile("capacity-pv-too-small")
        self.assertIn(ErrorCode.PV_CAPACITY_BELOW_REQUEST.value, report.error_map)
        self.assertIn(ErrorCode.PV_CAPACITY_BELOW_SNAPSHOT.value, report.error_map)
        self.assertEqual(report.failure_stage, "capacity_verified")
        slugs = [action.action for action in report.recovery_order]
        self.assertIn("rollback_restore_pvc", slugs)
        self.assertIn("recreate_restore_pvc", slugs)
        rollback_index = slugs.index("rollback_restore_pvc")
        recreate_index = slugs.index("recreate_restore_pvc")
        self.assertLess(rollback_index, recreate_index)

    def test_mounted_wrong_capacity_and_handle_detected(self):
        report = reconcile("mount-wrong-capacity")
        self.assertEqual(report.state, RestoreState.FAILED.value)
        for code in (
            ErrorCode.MOUNT_CAPACITY_MISMATCH.value,
            ErrorCode.MOUNT_VS_PV_CAPACITY.value,
            ErrorCode.MOUNT_HANDLE_MISMATCH.value,
        ):
            self.assertIn(code, report.error_map, "expected %s in error map" % code)

        capacity_finding = report.error_map[ErrorCode.MOUNT_CAPACITY_MISMATCH.value][0]
        self.assertEqual(capacity_finding["expected"], "10Gi")
        self.assertEqual(capacity_finding["actual"], "20Gi")

        blocked = report.blocked_pods
        self.assertEqual(len(blocked), 1)
        self.assertTrue(blocked[0].mounted_wrong)
        self.assertIn(ErrorCode.MOUNT_HANDLE_MISMATCH.value, blocked[0].reason_codes)

        slugs = [action.action for action in report.recovery_order]
        self.assertEqual(slugs[0], "delete_blocked_pod")
        self.assertIn("rollback_restore_pvc", slugs)
        self.assertIn("verify_mount_events", slugs)

    def test_capacity_chain_values_are_bytes(self):
        report = reconcile("incident-stale-link")
        chain = report.capacity_chain
        self.assertEqual(chain["pvc_request_bytes"], 10 * GIB)
        self.assertEqual(chain["snapshot_size_bytes"], 10 * GIB)
        self.assertEqual(chain["pv_capacity_bytes"], 20 * GIB)
        self.assertEqual(chain["mounted_capacity_bytes"], 20 * GIB)
        self.assertEqual(chain["expected_intent_bytes"], 10 * GIB)


if __name__ == "__main__":
    unittest.main()
