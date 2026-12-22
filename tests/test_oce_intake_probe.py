#!/usr/bin/env python3
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import oce_intake_probe as p
from test_oce_intake import fixture


class ProbeTests(unittest.TestCase):
    def test_existing_grant_is_checked_and_marked_synthetic(self):
        snapshot, responses = fixture()
        issue, events, permission = responses
        repo = {'id': 5, 'full_name': p.REPOSITORY}
        read = mock.Mock(side_effect=[repo, issue, events, issue, events, permission,
                                     repo, issue, events, permission])
        self.assertEqual(p.probe(p.REPOSITORY, 7, read),
                         {'issue': 7, 'result': 'accepted', 'synthetic_webhook': True})

    def test_revoked_grant_and_other_repository_are_rejected(self):
        snapshot, responses = fixture()
        issue, events, _ = responses
        events[0]['event'] = 'unlabeled'
        with self.assertRaises(ValueError):
            p.probe(p.REPOSITORY, 7, mock.Mock(side_effect=[{}, issue, events]))
        with self.assertRaises(ValueError):
            p.probe('other/repo', 7)


if __name__ == '__main__':
    unittest.main()
