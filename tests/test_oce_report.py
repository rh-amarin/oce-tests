#!/usr/bin/env python3
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import oce_report


class ReportTests(unittest.TestCase):
    def setUp(self):
        pin = 'quay.io/org/image@sha256:' + 'a' * 64
        self.record = {'run_id': 'issue-10-grant-20', 'sequence': 1, 'issue': 7, 'outcome': 'pass',
                       'actions_url': 'https://github.com/rh-amarin/oce-tests/actions/runs/99',
                       'source_commit': 'b' * 40, 'attempts': 2,
                       'pair': {'oce_revision': 'c' * 40, 'controller_image': pin, 'runtime_image': pin,
                                'openshell_version': 'v1.2.3', 'openshell_build': 'abcd'}}

    def test_report_contains_only_bound_fields(self):
        result = oce_report.render(self.record, issue=7, authenticated=True)
        self.assertIn('<!-- oce-run:issue-10-grant-20 -->', result)
        self.assertIn('**PASS**', result)
        self.assertIn('Attempts: 2', result)
        self.assertNotIn('secret text', result)

    def test_untrusted_or_cross_repository_url_is_rejected(self):
        for change in ({'actions_url': 'https://evil.invalid/x'}, {'issue': 8}, {'outcome': 'pass<script>'}):
            with self.assertRaises(oce_report.ReportError):
                oce_report.render({**self.record, **change}, issue=7, authenticated=True)
        with self.assertRaises(oce_report.ReportError):
            oce_report.render(self.record, issue=7, authenticated=False)

    def test_failed_proposal_requires_confirmed_same_issue_and_base(self):
        record = {**self.record, 'outcome': 'fail', 'base_commit': 'b' * 40}
        proposal = {'run_id': record['run_id'], 'issue': 7, 'base_sha': 'b' * 40,
                    'candidate_sha': 'd' * 40, 'status': 'fail', 'branch': 'oce-candidate/issue-7-grant-20-attempt-2'}
        result = oce_report.render(record, issue=7, authenticated=True, proposal=proposal, proposal_authenticated=True)
        self.assertIn('Proposed installer fix', result)
        self.assertIn('https://github.com/rh-amarin/oce-tests/commit/' + 'd' * 40, result)
        for change in ({'issue': 8}, {'base_sha': 'a' * 40}, {'branch': 'untrusted'}, {'status': 'pass'}):
            with self.assertRaises(oce_report.ReportError):
                oce_report.render(record, issue=7, authenticated=True, proposal={**proposal, **change}, proposal_authenticated=True)
        with self.assertRaises(oce_report.ReportError):
            oce_report.render(record, issue=7, authenticated=True, proposal=proposal)

    def test_inconclusive_unresolved_result_does_not_invent_versions(self):
        entry = {k: self.record[k] for k in ('run_id', 'sequence', 'issue', 'actions_url')}
        entry['outcome'] = 'inconclusive'
        self.assertIn('**INCONCLUSIVE**', oce_report.render(entry, issue=7, authenticated=True))
        entry['outcome'] = 'pass'
        with self.assertRaises(oce_report.ReportError):
            oce_report.render(entry, issue=7, authenticated=True)


if __name__ == '__main__':
    unittest.main()
