#!/usr/bin/env python3
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import oce_manifest
import oce_coordinator as c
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
        self.journal = {'version': 1, 'owner': None, 'runs': {self.run_id: {
            'state': 'publishing', 'interrupt': None,
            'grant': {'issue_id': 10, 'issue_number': 7, 'grant_id': 20},
            'manifest': {'inputs': manifest, 'sha256': oce_manifest.identity(manifest)},
            'attempts': [{'ordinal': 1, 'candidate_sha': self.base, 'status': 'fail'},
                         {'ordinal': 2, 'candidate_sha': self.candidate, 'status': 'fail'}]}}}

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.repo, env=self.env).decode().strip()

    def test_selects_only_validated_failed_candidate_and_confirmed_ref(self):
        proposal = oce_proposal.select(str(self.repo), self.journal, self.run_id)
        self.assertEqual(proposal['candidate_sha'], self.candidate)
        self.assertEqual(proposal['branch'], 'oce-proposal/issue-7-grant-20')
        journal = c.reserve_proposal(self.journal, self.run_id)
        journal = c.record_proposal(journal, self.run_id, proposal['branch'], self.candidate)
        self.assertEqual(oce_proposal.confirm(proposal, self.candidate, journal=journal), proposal)
        with self.assertRaises(oce_proposal.ProposalError):
            oce_proposal.confirm(proposal, self.base, journal=journal)
        journal['runs'][self.run_id]['interrupt'] = 'revoked'
        with self.assertRaises(oce_proposal.ProposalError):
            oce_proposal.confirm(proposal, self.candidate, journal=journal)

    def test_push_reserves_a_new_ref_and_reconciles_exact_remote_head(self):
        journal = c.reserve_proposal(self.journal, self.run_id)
        proposal = oce_proposal.select(str(self.repo), journal, self.run_id)
        ref = 'refs/heads/' + proposal['branch']
        remote_result = SimpleNamespace(returncode=0, stdout=(self.candidate + '\t' + ref + '\n').encode())
        with mock.patch('oce_proposal._remote', side_effect=[SimpleNamespace(returncode=1), remote_result]) as remote:
            self.assertEqual(oce_proposal.push(str(self.repo), journal, self.run_id,
                                               askpass='/tmp/askpass', authenticated=True, authorized=True), proposal)
            args = remote.call_args_list[0].args[2]
            self.assertIn('--force-with-lease=' + ref + ':', args)
            self.assertEqual(args[-1], self.candidate + ':' + ref)
        with mock.patch('oce_proposal._remote') as remote:
            with self.assertRaises(oce_proposal.ProposalError):
                oce_proposal.push(str(self.repo), journal, self.run_id,
                                  askpass='/tmp/askpass', authenticated=True, authorized=False)
            remote.assert_not_called()
        with mock.patch('oce_proposal._remote', side_effect=[SimpleNamespace(returncode=0),
                        SimpleNamespace(returncode=0, stdout=(self.base + '\t' + ref + '\n').encode())]):
            with self.assertRaises(oce_proposal.ProposalError):
                oce_proposal.push(str(self.repo), journal, self.run_id,
                                  askpass='/tmp/askpass', authenticated=True, authorized=True)

    def test_real_git_lease_creates_ref_without_overwriting_an_existing_head(self):
        remote = self.repo / 'remote.git'
        subprocess.run(['git', 'init', '--bare', '-q', str(remote)], check=True)
        journal = c.reserve_proposal(self.journal, self.run_id)
        proposal = oce_proposal.select(str(self.repo), journal, self.run_id)
        ref = 'refs/heads/' + proposal['branch']
        original = oce_proposal._remote
        def local(repo, env, args, *, collect, timeout):
            args = [str(remote) if item == 'https://github.com/rh-amarin/oce-tests.git' else item for item in args]
            return original(repo, env, args, collect=collect, timeout=timeout)
        with mock.patch('oce_proposal._remote', side_effect=local):
            self.assertEqual(oce_proposal.push(str(self.repo), journal, self.run_id,
                                               askpass='/tmp/askpass', authenticated=True, authorized=True), proposal)
        self.assertEqual(subprocess.check_output(['git', '--git-dir', str(remote), 'rev-parse', ref]).decode().strip(), self.candidate)
        subprocess.run(['git', '--git-dir', str(remote), 'update-ref', ref, self.base], check=True)
        with mock.patch('oce_proposal._remote', side_effect=local), self.assertRaises(oce_proposal.ProposalError):
            oce_proposal.push(str(self.repo), journal, self.run_id,
                              askpass='/tmp/askpass', authenticated=True, authorized=True)
        self.assertEqual(subprocess.check_output(['git', '--git-dir', str(remote), 'rev-parse', ref]).decode().strip(), self.base)

    def test_secret_shaped_patch_is_not_pushed(self):
        (self.repo / 'install-oce.sh').write_text('password=private-value\n')
        self.git('add', 'install-oce.sh')
        self.git('commit', '-qm', 'unsafe')
        self.journal['runs'][self.run_id]['attempts'][-1]['candidate_sha'] = self.git('rev-parse', 'HEAD')
        journal = c.reserve_proposal(self.journal, self.run_id)
        with mock.patch('oce_proposal._remote') as remote:
            with self.assertRaises(oce_proposal.ProposalError):
                oce_proposal.push(str(self.repo), journal, self.run_id,
                                  askpass='/tmp/askpass', authenticated=True, authorized=True)
            remote.assert_not_called()

    def test_unconfirmed_proposal_can_be_reconciled_after_result_publication(self):
        journal = c.reserve_proposal(self.journal, self.run_id)
        journal['runs'][self.run_id]['state'] = 'finalizing'
        with self.assertRaises(c.CoordinationError):
            c.complete(journal, self.run_id, 123)
        proposal = oce_proposal.select(str(self.repo), journal, self.run_id)
        journal = c.record_proposal(journal, self.run_id, proposal['branch'], self.candidate)
        journal = c.complete(journal, self.run_id, 123)
        self.assertEqual(journal['runs'][self.run_id]['state'], 'complete')

    def test_baseline_or_success_has_no_proposal(self):
        run = self.journal['runs'][self.run_id]
        run['attempts'] = run['attempts'][:1]
        self.assertIsNone(oce_proposal.select(str(self.repo), self.journal, self.run_id))
        run['attempts'].append({'ordinal': 2, 'candidate_sha': self.candidate, 'status': 'pass'})
        self.assertIsNone(oce_proposal.select(str(self.repo), self.journal, self.run_id))

    def test_changed_files_or_running_owner_are_rejected(self):
        (self.repo / 'other').write_text('unapproved\n')
        self.git('add', 'other')
        self.git('commit', '-qm', 'unapproved')
        self.journal['runs'][self.run_id]['attempts'][-1]['candidate_sha'] = self.git('rev-parse', 'HEAD')
        with self.assertRaises(oce_proposal.ProposalError):
            oce_proposal.select(str(self.repo), self.journal, self.run_id)
        self.journal['owner'] = {'run_id': self.run_id}
        with self.assertRaises(oce_proposal.ProposalError):
            oce_proposal.select(str(self.repo), self.journal, self.run_id)


if __name__ == '__main__':
    unittest.main()
