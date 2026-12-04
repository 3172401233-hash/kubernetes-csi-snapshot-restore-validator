# -*- coding: utf-8 -*-
import unittest

from csi_restore.statemachine import (
    InvalidTransition,
    RestoreEvent,
    RestoreState,
    RestoreStateMachine,
)


class StateMachineHappyPathTests(unittest.TestCase):
    def test_full_milestone_chain(self):
        machine = RestoreStateMachine()
        self.assertEqual(machine.state, RestoreState.INIT)
        for event, expected in (
            (RestoreEvent.SNAPSHOT_RESOLVED, RestoreState.SNAPSHOT_RESOLVED),
            (RestoreEvent.SNAPSHOT_READY, RestoreState.SNAPSHOT_READY),
            (RestoreEvent.PVC_BOUND, RestoreState.PVC_BOUND),
            (RestoreEvent.VOLUME_READY, RestoreState.VOLUME_READY),
            (RestoreEvent.CAPACITY_VERIFIED, RestoreState.CAPACITY_VERIFIED),
            (RestoreEvent.MOUNT_SUCCEEDED, RestoreState.MOUNT_VERIFIED),
            (RestoreEvent.POD_READY, RestoreState.COMPLETED),
        ):
            machine.handle(event)
            self.assertEqual(machine.state, expected)
        self.assertEqual(len(machine.history), 8)

    def test_replay_milestones_prefix(self):
        machine = RestoreStateMachine()
        machine.replay_milestones(4)  # request + resolved + ready + bound
        self.assertEqual(machine.state, RestoreState.PVC_BOUND)

    def test_illegal_transition_raises(self):
        machine = RestoreStateMachine(RestoreState.ROLLED_BACK)
        with self.assertRaises(InvalidTransition):
            machine.handle(RestoreEvent.POD_READY)

    def test_can_handle(self):
        machine = RestoreStateMachine(RestoreState.PVC_BOUND)
        self.assertTrue(machine.can_handle(RestoreEvent.VOLUME_READY))
        self.assertTrue(machine.can_handle(RestoreEvent.CHECK_FAILED))
        self.assertFalse(machine.can_handle(RestoreEvent.ROLLBACK_COMPLETED))


class StateMachineFailureRollbackTests(unittest.TestCase):
    def test_failure_then_rollback_to_rolled_back(self):
        machine = RestoreStateMachine(RestoreState.VOLUME_READY)
        machine.handle(RestoreEvent.CHECK_FAILED)
        self.assertEqual(machine.state, RestoreState.FAILED)
        machine.handle(RestoreEvent.REQUEST_ROLLBACK)
        self.assertEqual(machine.state, RestoreState.ROLLBACK_REQUESTED)
        machine.handle(RestoreEvent.ROLLBACK_STARTED)
        self.assertEqual(machine.state, RestoreState.ROLLING_BACK)
        machine.handle(RestoreEvent.ROLLBACK_COMPLETED)
        self.assertEqual(machine.state, RestoreState.ROLLED_BACK)
        machine.handle(RestoreEvent.RETRY)
        self.assertEqual(machine.state, RestoreState.IN_PROGRESS)

    def test_rollback_failure_returns_to_failed(self):
        machine = RestoreStateMachine(RestoreState.FAILED)
        machine.handle(RestoreEvent.REQUEST_ROLLBACK)
        machine.handle(RestoreEvent.ROLLBACK_STARTED)
        machine.handle(RestoreEvent.ROLLBACK_FAILED)
        self.assertEqual(machine.state, RestoreState.FAILED)

    def test_partial_can_resume_forward(self):
        machine = RestoreStateMachine(RestoreState.CAPACITY_VERIFIED)
        machine.handle(RestoreEvent.MARK_PARTIAL)
        self.assertEqual(machine.state, RestoreState.PARTIAL)
        machine.handle(RestoreEvent.MOUNT_SUCCEEDED)
        self.assertEqual(machine.state, RestoreState.MOUNT_VERIFIED)
        machine.handle(RestoreEvent.POD_READY)
        self.assertEqual(machine.state, RestoreState.COMPLETED)


if __name__ == "__main__":
    unittest.main()
