#!/usr/bin/env python3
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_manifest
import oce_proposal
from test_oce_manifest import sample


class ProposalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name).resolve()
        self.env = os.environ.copy()
        self.env.update({'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@invalid',
                         'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@invalid'})
        self.git('init', '-q')
        (self.repo / 'install-oce.sh').write_text('baseline\n')
        (self.repo / 'other').write_text('protected\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD')
        (self.repo / 'install-oce.sh').write_text('fix\n')
        self.git('add', 'install-oce.sh')
        self.git('commit', '-qm', 'candidate')
        self.candidate = self.git('rev-parse', 'HEAD')
        manifest = sample()
        manifest['source_commit'] = self.base
        self.run_id = 'issue-10-grant-20'
        self.branch = 'oce-candidate/issue-7-grant-20-attempt-2'
        self.journal = {'version': 1, 'owner': None, 'runs': {self.run_id: {
            'state': 'publishing', 'interrupt': None,
            'grant': {'issue_id': 10, 'issue_number': 7, 'grant_id': 20},
            'manifest': {'inputs': manifest, 'sha256': oce_manifest.identity(manifest)},
            'attempts': [{'ordinal': 1, 'candidate_sha': self.base, 'status': 'fail'},
                         {'ordinal': 2, 'candidate_sha': self.candidate, 'status': 'fail'}],
            'candidates': {'2': {'state': 'ready', 'ordinal': 2, 'branch': self.branch,
                                 'candidate_sha': self.candidate}}}}}

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, env=self.env).decode().strip()

    def test_selects_only_validated_failed_candidate_and_confirmed_ref(self):
        proposal = oce_proposal.select(str(self.repo), self.journal, self.run_id)
        self.assertEqual(proposal['candidate_sha'], self.candidate)
        self.assertEqual(proposal['branch'], self.branch)
        self.assertEqual(oce_proposal.confirm(proposal, self.candidate, journal=self.journal), proposal)
        with self.assertRaises(oce_proposal.ProposalError):
            oce_proposal.confirm(proposal, self.base, journal=self.journal)
        self.journal['runs'][self.run_id]['interrupt'] = 'revoked'
        with self.assertRaises(oce_proposal.ProposalError):
            oce_proposal.confirm(proposal, self.candidate, journal=self.journal)

    def test_baseline_or_success_has_no_proposal(self):
        run = self.journal['runs'][self.run_id]
        run['attempts'] = run['attempts'][:1]
        self.assertIsNone(oce_proposal.select(str(self.repo), self.journal, self.run_id))
        run['attempts'].append({'ordinal': 2, 'candidate_sha': self.candidate, 'status': 'pass'})
        self.assertIsNone(oce_proposal.select(str(self.repo), self.journal, self.run_id))

    def test_changed_files_or_unconfirmed_ref_are_rejected(self):
        run = self.journal['runs'][self.run_id]
        run['candidates']['2']['state'] = 'creating'
        with self.assertRaises(oce_proposal.ProposalError):
            oce_proposal.select(str(self.repo), self.journal, self.run_id)
        run['candidates']['2']['state'] = 'ready'
        (self.repo / 'other').write_text('unapproved\n')
        self.git('add', 'other')
        self.git('commit', '-qm', 'unapproved')
        run['attempts'][-1]['candidate_sha'] = self.git('rev-parse', 'HEAD')
        with self.assertRaises(oce_proposal.ProposalError):
            oce_proposal.select(str(self.repo), self.journal, self.run_id)


if __name__ == '__main__':
    unittest.main()
