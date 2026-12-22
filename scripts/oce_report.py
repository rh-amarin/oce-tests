#!/usr/bin/env python3
"""Render a bounded issue report from an authenticated published index entry.

This produces no GitHub writes and never includes raw logs, secrets, or model
text. The caller must authenticate the entry against the protected journal and
reconcile the resulting issue comment before recording its identity.
"""
import re

SHA = re.compile(r'^[0-9a-f]{40,64}$')
RUN = re.compile(r'^issue-[1-9][0-9]*-grant-[1-9][0-9]*$')
SAFE = re.compile(r'^[A-Za-z0-9._:+-]{1,200}$')
DIGEST = re.compile(r'^[A-Za-z0-9._:/-]+@sha256:[0-9a-f]{64}$')
REPOSITORY = 'rh-amarin/oce-tests'


class ReportError(ValueError):
    pass


def render(record, *, issue, authenticated, proposal=None, proposal_authenticated=False):
    if authenticated is not True or not isinstance(record, dict) or type(issue) is not int or issue < 1:
        raise ReportError('authenticated result and issue are required')
    run = record.get('run_id')
    sequence = record.get('sequence')
    url = record.get('actions_url')
    outcome = record.get('outcome')
    if (not isinstance(run, str) or not RUN.fullmatch(run) or record.get('issue') != issue or
            type(sequence) is not int or sequence < 1 or outcome not in ('pass', 'fail', 'inconclusive')):
        raise ReportError('result identity is invalid')
    expected_url = re.compile(r'^https://github\.com/rh-amarin/oce-tests/actions/runs/[1-9][0-9]*$')
    if not isinstance(url, str) or not expected_url.fullmatch(url):
        raise ReportError('result URL is invalid')
    lines = [f'<!-- oce-run:{run} -->', '## OCE compatibility result', '',
             f'- Result: **{outcome.upper()}**', f'- Issue: #{issue}', f'- Sequence: {sequence}']
    pair = record.get('pair')
    if pair is not None:
        if not isinstance(pair, dict) or set(pair) != {'oce_revision', 'controller_image', 'runtime_image', 'openshell_version', 'openshell_build'}:
            raise ReportError('result pair is invalid')
        if not isinstance(pair['oce_revision'], str) or not SHA.fullmatch(pair['oce_revision']):
            raise ReportError('OCE revision is invalid')
        if any(not isinstance(pair[k], str) or not DIGEST.fullmatch(pair[k]) for k in ('controller_image', 'runtime_image')):
            raise ReportError('image identity is invalid')
        if any(not isinstance(pair[k], str) or not SAFE.fullmatch(pair[k]) for k in ('openshell_version', 'openshell_build')):
            raise ReportError('OpenShell identity is invalid')
        source = record.get('source_commit')
        attempts = record.get('attempts')
        if not isinstance(source, str) or not SHA.fullmatch(source) or type(attempts) is not int or not 1 <= attempts <= 3:
            raise ReportError('attempt evidence is invalid')
        lines += [f'- OCE revision: `{pair["oce_revision"]}`',
                  f'- OpenShell: `{pair["openshell_version"]}` (build `{pair["openshell_build"]}`)',
                  f'- Tested source: `{source}`', f'- Attempts: {attempts}',
                  f'- Controller image: `{pair["controller_image"]}`',
                  f'- Runtime image: `{pair["runtime_image"]}`']
    elif outcome != 'inconclusive':
        raise ReportError('a resolved result requires a version pair')
    if proposal is not None:
        grant = run.rsplit('-grant-', 1)[-1]
        if (proposal_authenticated is not True or outcome == 'pass' or not isinstance(proposal, dict) or
                set(proposal) != {'run_id', 'issue', 'base_sha', 'candidate_sha', 'status', 'branch'} or
                proposal.get('run_id') != run or proposal.get('issue') != issue or
                proposal.get('status') not in ('fail', 'inconclusive') or
                proposal.get('base_sha') != record.get('base_commit') or
                not isinstance(proposal.get('candidate_sha'), str) or not SHA.fullmatch(proposal['candidate_sha']) or
                proposal.get('candidate_sha') == proposal.get('base_sha') or
                type(record.get('attempts')) is not int or not 2 <= record['attempts'] <= 3 or
                proposal.get('branch') != ('oce-candidate/issue-' + str(issue) + '-grant-' + grant +
                                           '-attempt-' + str(record['attempts']))):
            raise ReportError('proposed fix is not authenticated')
        lines += [f'- [Proposed installer fix](https://github.com/{REPOSITORY}/commit/{proposal["candidate_sha"]}) '
                  f'(last attempt: {proposal["status"]}; not verified)']
    lines += [f'- [GitHub Actions run]({url})', '',
              'Raw logs and credentials are excluded from this report.', '']
    return '\n'.join(lines)
