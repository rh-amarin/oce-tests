#!/usr/bin/env python3
"""Connect a confirmed installer failure to the isolated Fullsend fixer.

Inputs are fixed stage names and protected Git objects. Model output is
untrusted; only a validated installer-only patch can become a candidate. The
caller still owns fencing, credentials, testing, publication and cleanup.
"""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

import oce_candidate
import oce_grpc_exec
import oce_manifest
import oce_patch
import redact


class RepairError(ValueError):
    pass


def _regular(path, limit):
    try:
        info = path.lstat()
        if path.parent.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError
        return path.read_bytes()
    except (OSError, ValueError):
        raise RepairError('fixer input or output is invalid') from None


def _git_file(repo, sha, path, limit):
    entry = oce_candidate._git(repo, 'ls-tree', '-z', sha, '--', path).stdout
    if not (entry.startswith(b'100644 blob ') or entry.startswith(b'100755 blob ')) or not entry.endswith(b'\t' + path.encode() + b'\0'):
        raise RepairError('fixer source is not a regular Git file')
    size = int(oce_candidate._git(repo, 'cat-file', '-s', sha + ':' + path).stdout.strip())
    if size > limit:
        raise RepairError('fixer source exceeds limit')
    result = oce_candidate._git(repo, 'show', sha + ':' + path).stdout
    if len(result) != size:
        raise RepairError('fixer source changed')
    return result


class FullsendRunner:
    """Run the protected fixer launcher using a pre-verified shared gateway."""
    def __init__(self, protected_repo, protected_sha, gateway_dir, gateway_id, project, region='global'):
        if (not all(isinstance(x, str) and os.path.isabs(x) for x in (protected_repo, gateway_dir)) or
                not isinstance(gateway_id, str) or not re.fullmatch(r'[A-Za-z0-9]{10,64}', gateway_id) or
                not isinstance(project, str) or not re.fullmatch(r'[a-z][a-z0-9-]{4,61}[a-z0-9]', project) or
                not isinstance(region, str) or not re.fullmatch(r'[a-z0-9-]{1,40}', region)):
            raise RepairError('invalid protected fixer configuration')
        try:
            oce_candidate._commit(protected_repo, protected_sha)
            head = oce_candidate._git(protected_repo, 'rev-parse', '--verify', 'HEAD^{commit}').stdout.decode('ascii').strip()
            dirty = oce_candidate._git(protected_repo, 'status', '--porcelain', '--untracked-files=all').stdout
            if head != protected_sha or dirty:
                raise ValueError
            directory = Path(gateway_dir)
            info = directory.lstat()
            if (directory.is_symlink() or str(directory.resolve()) != str(directory) or
                    not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077):
                raise ValueError
            name = _regular(directory / 'name', 200).decode('utf-8').strip()
            record = json.loads(_regular(directory / 'gateway.json', 100_000))
            _regular(directory / 'ready', 1000)
            if (name != 'oce-tests' or record.get('name') != name or record.get('id') != gateway_id or
                    record.get('phase') != 'Running' or record.get('status') != 'Healthy'):
                raise ValueError
        except (OSError, ValueError, UnicodeError, oce_candidate.CandidateError, RepairError):
            raise RepairError('protected fixer gateway or checkout is invalid') from None
        self.repo, self.sha, self.gateway_dir, self.gateway_id = protected_repo, protected_sha, gateway_dir, gateway_id
        self.project, self.region = project, region

    def run(self, directory):
        try:
            path = Path(directory)
            info = path.lstat()
            if (not path.is_absolute() or path.is_symlink() or str(path.resolve()) != str(path) or
                    not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077):
                raise ValueError
        except (OSError, ValueError, TypeError):
            raise RepairError('private fixer directory is required') from None
        required = ('PATH', 'HOME', 'ACTIONS_ID_TOKEN_REQUEST_URL', 'ACTIONS_ID_TOKEN_REQUEST_TOKEN')
        if any(not os.environ.get(key) for key in required):
            raise RepairError('fixer identity is unavailable')
        env = {key: os.environ[key] for key in required}
        env.update({'GITHUB_ACTIONS': 'true', 'OCE_GW_DIR': self.gateway_dir,
                    'HYPERSHELL_API_URL': 'https://api.hyp0.infra.hypershell.app',
                    'CI_PROVIDER': 'github-actions', 'FLEET_AUD': 'openshell-fleet',
                    'BROKER_SERVICE_ACCOUNT': 'oce-fixer', 'ANTHROPIC_VERTEX_PROJECT_ID': self.project,
                    'CLOUD_ML_REGION': self.region})
        try:
            proc = subprocess.run(['/bin/bash', str(Path(self.repo) / 'scripts/fixer-fullsend.sh'), directory],
                                  cwd=self.repo, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=1000, check=False)
            if proc.returncode:
                raise ValueError
            result = json.loads(_regular(Path(directory) / 'out/result.json', 20_000))
            patch = _regular(Path(directory) / 'out/patch.diff', oce_patch.MAX_PATCH_BYTES).decode('utf-8')
            if (not isinstance(result, dict) or set(result) != {'cause', 'summary', 'fix', 'fresh'} or
                    result['cause'] not in ('script', 'upstream', 'environment', 'unknown') or
                    any(not isinstance(result[key], str) or len(result[key]) > 500 for key in ('summary', 'fix')) or
                    type(result['fresh']) is not bool or result['fresh'] is not False or
                    (result['cause'] != 'script' and (result['fix'] or patch.strip()))):
                raise ValueError
            return {'cause': result['cause'], 'patch': patch}
        except (OSError, UnicodeError, ValueError, subprocess.TimeoutExpired, RepairError):
            raise RepairError('fixer did not return a valid result') from None


    def guard_patch(self, directory, patch):
        """Use the protected guard and reject secret-shaped added text."""
        if not isinstance(patch, str) or not patch.strip() or len(patch.encode('utf-8')) > oce_patch.MAX_PATCH_BYTES:
            return False
        added = '\n'.join(line[1:] for line in patch.splitlines() if line.startswith('+') and not line.startswith('+++'))
        if any(regex.sub(replacement, added) != added for regex, replacement in redact.PATTERNS + redact.WEAK):
            return False
        path = Path(directory) / 'candidate.patch'
        created = False
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
            created = True
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                stream.write(patch)
            proc = subprocess.run(['/bin/bash', str(Path(self.repo) / 'scripts/guard-patch.sh'), str(path)],
                                  cwd=self.repo, env={'PATH': os.environ.get('PATH', '/usr/bin:/bin')},
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=30, check=False)
            return proc.returncode == 0
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False
        finally:
            if created:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass


class WorkerRepair:
    def __init__(self, directory, store, run_id, worker_id, generation, execution, runner):
        root = Path(directory)
        try:
            info = root.lstat()
            if (not root.is_absolute() or root.is_symlink() or str(root.resolve()) != str(root) or
                    not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077):
                raise ValueError
        except (OSError, ValueError):
            raise RepairError('private repair directory is required') from None
        if not isinstance(worker_id, str) or not worker_id or type(generation) is not int or generation < 1:
            raise RepairError('valid worker ownership is required')
        self.root, self.store, self.run_id = root, store, run_id
        self.worker_id, self.generation = worker_id, generation
        self.execution, self.runner = execution, runner
        self.candidates = []

    def repair(self, repo, sha, manifest):
        destination, created = None, False
        try:
            _, state = self.store.read()
            run = state['runs'][self.run_id]
            attempt = run['attempts'][-1]
            if (state.get('owner') != {'run_id': self.run_id, 'worker_id': self.worker_id, 'generation': self.generation} or
                    run['state'] != 'preparing' or run.get('interrupt') is not None or
                    attempt['status'] != 'fail' or attempt['candidate_sha'] != sha or
                    run['manifest']['sha256'] != oce_manifest.identity(manifest) or
                    (state.get('gateway') or {}).get('id') != self.runner.gateway_id):
                raise ValueError
            evidence = self.execution.failure_for(attempt['execution_id'])
            step = evidence['failed_step']
            if not isinstance(step, str) or not oce_grpc_exec.STAGE.fullmatch(
                    ('OCE installation: FAIL (failed step: ' + step + ')').encode('utf-8')):
                return None
            oce_candidate.source_identity(repo, manifest['source_commit'], sha)
            with tempfile.TemporaryDirectory(prefix='oce-fixer-', dir=self.root) as tmp:
                base = Path(tmp)
                inputs = base / 'input'
                target = inputs / 'repo'
                (target / 'knowledge').mkdir(parents=True, mode=0o700)
                for name, limit in (('install-oce.sh', 500_000), ('keycloak.sh', 500_000), ('knowledge/gotchas.md', 500_000)):
                    (target / name).write_bytes(_git_file(repo, sha, name, limit))
                (inputs / 'log.txt').write_text('Installer failed at stage: ' + step + '\n', encoding='utf-8')
                metadata = {'failed_step': step, 'oce_revision': manifest['oce_revision'],
                            'openshell_version': manifest['openshell_version'], 'openshell_build': manifest['openshell_build']}
                (inputs / 'meta.json').write_text(json.dumps(metadata, sort_keys=True) + '\n', encoding='utf-8')
                result = self.runner.run(tmp)
                if not isinstance(result, dict) or result.get('cause') != 'script' or not result.get('patch', '').strip():
                    return None
                if self.runner.guard_patch(tmp, result['patch']) is not True:
                    raise RepairError('fixer patch failed protected checks')
                destination = str(self.root / ('candidate-' + os.urandom(16).hex()))
                identity = oce_patch.prepare(repo, sha, result, destination)
                created = True
            oce_candidate.validate_candidate(destination, manifest['source_commit'], identity['candidate_sha'])
            self.candidates.append(destination)
            return destination, identity['candidate_sha']
        except (KeyError, TypeError, ValueError, OSError, oce_candidate.CandidateError, oce_patch.PatchError):
            if created and destination is not None and destination not in self.candidates:
                shutil.rmtree(destination, ignore_errors=True)
            raise RepairError('fixer could not produce a valid candidate') from None
