#!/usr/bin/env python3
import copy
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import oce_admit
import oce_coordinator
from test_oce_intake import fixture


class Store:
    def __init__(self):
        self.state = oce_coordinator.initial_state()
        self.sha = 'base'
    def read(self):
        return self.sha, copy.deepcopy(self.state)
    def publish(self, parent, state):
        if parent != self.sha:
            raise ValueError('stale')
        self.sha = 'next'
        self.state = copy.deepcopy(state)
        return self.sha


class AdmissionTests(unittest.TestCase):
    def test_authorized_event_is_recorded_once(self):
        snapshot, responses = fixture()
        snapshot['repository']['full_name'] = 'rh-amarin/oce-tests'
        store = Store()
        first = oce_admit.admit(snapshot, 'rh-amarin/oce-tests', store, mock.Mock(side_effect=responses))
        again = oce_admit.admit(snapshot, 'rh-amarin/oce-tests', store, mock.Mock(side_effect=responses))
        self.assertEqual(first, again)
        self.assertEqual(first['sequence'], 1)
        self.assertEqual(len(store.state['runs']), 1)
        self.assertIsNone(store.state['owner'])

    def test_untrusted_event_cannot_write_journal(self):
        snapshot, responses = fixture()
        snapshot['repository']['full_name'] = 'rh-amarin/oce-tests'
        snapshot['sender']['type'] = 'Bot'
        store = Store()
        with self.assertRaises(oce_intake_error()):
            oce_admit.admit(snapshot, 'rh-amarin/oce-tests', store, mock.Mock(side_effect=responses))
        self.assertEqual(store.state, oce_coordinator.initial_state())

    def test_other_repository_is_rejected(self):
        snapshot, responses = fixture()
        with self.assertRaises(oce_intake_error()):
            oce_admit.admit(snapshot, 'other/repo', Store(), mock.Mock(side_effect=responses))


def oce_intake_error():
    return oce_admit.oce_intake.IntakeError


if __name__ == '__main__':
    unittest.main()
