#!/usr/bin/env python3
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import oce_index as index
import oce_manifest
from test_oce_manifest import sample


class IndexTests(unittest.TestCase):
    def setUp(self):
        self.empty = {'version': 1, 'pairs': {}}
        self.args = {'run_id': 'run-1', 'sequence': 2, 'issue': 7, 'action_run': 8,
                     'repository': 'rh-amarin/oce-tests', 'outcome': 'pass', 'attempts': 2,
                     'tested_commit': 'e' * 40, 'authenticated': True}

    def test_records_only_bounded_fields_and_latest_sequence(self):
        value = index.update(self.empty, sample(), **self.args)
        record = next(iter(value['pairs'].values()))
        self.assertEqual(record['outcome'], 'pass')
        self.assertEqual(record['source_commit'], 'e' * 40)
        self.assertEqual(record['actions_url'], 'https://github.com/rh-amarin/oce-tests/actions/runs/8')
        self.assertNotIn('openshell_gateway_id', str(record))
        older = dict(self.args, run_id='older', sequence=1, outcome='fail')
        self.assertEqual(index.update(value, sample(), **older), value)
        newer = dict(self.args, run_id='newer', sequence=3, outcome='fail')
        self.assertEqual(next(iter(index.update(value, sample(), **newer)['pairs'].values()))['outcome'], 'fail')

    def test_same_sequence_is_idempotent_only_for_identical_result(self):
        value = index.update(self.empty, sample(), **self.args)
        self.assertEqual(index.update(value, sample(), **self.args), value)
        with self.assertRaises(index.IndexError):
            index.update(value, sample(), **dict(self.args, outcome='fail'))

    def test_preparation_failure_records_request_level_inconclusive(self):
        run = {'state': 'publishing', 'sequence': 4, 'grant': {'issue_number': 7},
               'manifest': None, 'attempts': []}
        journal = {'version': 1, 'owner': None, 'runs': {'run-1': run}}
        value = index.update_from_journal(self.empty, journal, 'run-1', repository='rh-amarin/oce-tests', action_run=8)
        self.assertEqual(value['unresolved']['7']['outcome'], 'inconclusive')
        self.assertEqual(value['pairs'], {})

    def test_journal_preserves_baseline_failure_after_failed_repair(self):
        inputs = sample()
        run = {'state': 'publishing', 'sequence': 3, 'grant': {'issue_number': 7},
               'manifest': {'inputs': inputs, 'sha256': oce_manifest.identity(inputs)},
               'attempts': [{'ordinal': 1, 'status': 'fail', 'candidate_sha': 'a' * 40},
                            {'ordinal': 2, 'status': 'fail', 'candidate_sha': 'b' * 40}]}
        journal = {'version': 1, 'owner': None, 'runs': {'run-1': run}}
        value = index.update_from_journal(self.empty, journal, 'run-1', repository='rh-amarin/oce-tests', action_run=8)
        record = next(iter(value['pairs'].values()))
        self.assertEqual(record['outcome'], 'fail')
        self.assertEqual(record['source_commit'], 'a' * 40)
        self.assertEqual(record['attempts'], 2)

    def test_journal_pass_without_bound_evidence_is_rejected(self):
        inputs = sample()
        run = {'state': 'publishing', 'sequence': 3, 'grant': {'issue_number': 7},
               'manifest': {'inputs': inputs, 'sha256': oce_manifest.identity(inputs)},
               'attempts': [{'ordinal': 1, 'status': 'pass', 'candidate_sha': 'a' * 40}]}
        journal = {'version': 1, 'owner': None, 'runs': {'run-1': run}}
        with self.assertRaises(index.IndexError):
            index.update_from_journal(self.empty, journal, 'run-1', repository='rh-amarin/oce-tests', action_run=8)

    def test_untrusted_or_unpinned_evidence_is_rejected(self):
        with self.assertRaises(index.IndexError):
            index.update(self.empty, sample(), **dict(self.args, authenticated=False))
        bad = sample()
        bad['runtime_image'] = 'example.invalid/floating:latest'
        with self.assertRaises(index.IndexError):
            index.update(self.empty, bad, **self.args)


if __name__ == '__main__':
    unittest.main()
