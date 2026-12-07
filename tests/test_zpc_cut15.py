#!/usr/bin/env python3
"""Cut 1.5 acceptance with disposable homes, repositories and a stubbed miner."""
from datetime import date, datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_zpc_v2 as fixtures

curator, triggers, ROOT = fixtures.curator, fixtures.triggers, fixtures.ROOT


class Cut15(unittest.TestCase):
    def setUp(self):
        fixtures.V2.setUp(self)
        self.home = Path(self.tmp.name) / 'home'
        self.home.mkdir()
        self.env['HOME'] = str(self.home)
        self.state = Path(self.env['AGENT_DO_HOME']) / 'zpc'
        self.candidate = dict(self.row, sessions=['lead'], evidence='Check the trap before editing')
        self.sessions = [{'session': 'lead', 'turns': [{'role': 'user', 'text': self.candidate['evidence']}]}]

    def cli(self, *args):
        return subprocess.run([str(ROOT / 'agent-do'), 'zpc', *args], cwd=self.root,
                              env=self.env, text=True, capture_output=True, timeout=30)

    def model(self, stage, evidence):
        if stage == 'extraction':
            return {'tripwires': [self.candidate]}
        return {'verified_trap': True, 'covered_by_tests': False, 'evidence': 'trap = True'}

    def mine(self, model=None):
        return curator.curate_repo(self.root, self.sessions, '24 hours ago', call=model or self.model, state=self.state)

    def pending(self):
        result = self.cli('harvest', '--pending')
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def transcript(self, path, cwd=None, malformed=False):
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [{'type': 'session_meta', 'payload': {'cwd': str(cwd or self.root)}},
                {'timestamp': datetime.now(timezone.utc).isoformat(), 'type': 'user',
                 'content': self.candidate['evidence'] + ' invalid-byte: X'}]
        body = ''.join(json.dumps(r) + '\n' for r in rows).encode().replace(b'invalid-byte: X', b'invalid-byte: \xff')
        path.write_bytes(b'{bad-json}\n' if malformed else body)

    def main(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, self.env), patch.object(sys, 'argv', ['curator', *args]), \
                patch.object(sys, 'stdout', stdout), patch.object(sys, 'stderr', stderr):
            rc = curator.main()
        return rc, json.loads(stdout.getvalue()), stderr.getvalue()

    def test_legacy_refuses_without_creating_or_changing_store(self):
        for options in ((), ('--tags', 'old'), ('--json',)):
            result = self.cli('learn', 'ctx', 'prob', 'sol', 'takeaway', *options)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn('operator-approved when:', result.stderr)
            self.assertFalse(self.store.exists())
        self.store.write_text(json.dumps(self.row) + '\n')
        before = self.store.read_bytes()
        self.assertEqual(self.cli('learn', 'ctx', 'prob', 'sol', 'takeaway').returncode, 2)
        self.assertEqual(self.store.read_bytes(), before)

    def test_mine_then_cli_approve_reject_calibrates_future_mining(self):
        (self.root / '.zpc/memory').rmdir()
        (self.root / '.zpc').rmdir()
        first = self.mine()
        self.assertFalse((self.root / '.zpc').exists(), 'proposals must write zero active-store bytes')
        proposed = self.pending()[0]
        self.assertEqual(proposed['status'], 'pending')
        self.assertEqual(first['proposed'], [proposed['id']])
        result = self.cli('harvest', '--approve', proposed['id'], '--reason', 'high-signal-trap', '--note', 'repeat trap')
        self.assertEqual(result.returncode, 0, result.stderr)
        active = curator.read_rows(self.store)
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]['id'], proposed['candidate']['id'])
        for kind, value in [('command', 'pytest'), ('path', 'code.py'), ('prompt', 'trap')]:
            fired = self.cli('inject', '--trigger', kind, value, '--json')
            self.assertEqual(fired.returncode, 0, fired.stderr)
            self.assertIn('Check the trap', fired.stdout)
        before = self.store.read_bytes()
        self.candidate['rule'] = 'Second trap'
        rejected = self.mine()['proposed'][0]
        result = self.cli('harvest', '--reject', rejected, '--reason', 'belongs-in-code', '--note', 'add a check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.store.read_bytes(), before)
        rulings = curator.read_rows(self.state / 'calibration.jsonl')
        self.assertEqual([(r['decision'], r['reason']) for r in rulings],
                         [('approved', 'high-signal-trap'), ('rejected', 'belongs-in-code')])
        self.assertEqual(rulings[1]['note'], 'add a check')
        def calibrated(stage, evidence):
            self.assertEqual(evidence['calibration'], rulings)
            return {'tripwires': []}
        self.mine(calibrated)
        self.assertEqual(self.pending(), [])
        # Re-mining the same rejected candidate does not spam the queue.
        self.assertEqual(self.mine()['proposed'], [])

    def test_malformed_and_quality_filtered_candidates_do_not_stop_later_candidate(self):
        invalid = [None, [], {}, dict(self.candidate, sessions=['missing']),
                   dict(self.candidate, evidence='invented'), dict(self.candidate, when=['always']),
                   dict(self.candidate, code_anchor='not-an-anchor'),
                   dict(self.candidate, expires_at='bad-date'), dict(self.candidate, rule='')]
        covered = dict(self.candidate, rule='Already covered')
        def model(stage, evidence):
            if stage == 'extraction':
                return {'tripwires': invalid + [covered, self.candidate]}
            return {'verified_trap': True, 'covered_by_tests': evidence['candidate']['rule'] == 'Already covered',
                    'evidence': 'trap = True'}
        result = self.mine(model)
        self.assertEqual(result['new'], 1)
        self.assertEqual(result['skipped_candidates'], len(invalid) + 1)
        self.assertFalse(self.store.exists())

    def test_invalid_utf8_source_and_all_transcript_providers_plus_optional_library(self):
        (self.root / 'code.py').write_bytes(b'trap = True\n# invalid: \xff\n')
        paths = ['.claude/projects/p/s.jsonl', '.codex/sessions/y/s.jsonl',
                 '.gemini/antigravity-cli/brain/s/.system_generated/logs/transcript.jsonl',
                 'Library/Application Support/OptionalApp/transcripts/s.jsonl']
        for path in paths:
            self.transcript(self.home / path)
        extra = self.home / 'exported-library'
        self.transcript(extra / 'session.jsonl')
        self.transcript(self.home / '.claude/projects/p/bad.jsonl', malformed=True)
        grouped, skipped = curator.discover(self.home, datetime.now(timezone.utc) - timedelta(hours=24), [extra])
        self.assertEqual(len(grouped[self.root]), 5)
        self.assertEqual(len(skipped), 1)
        self.assertIn('\ufffd', grouped[self.root][0]['turns'][0]['text'])
        self.assertEqual(self.mine()['new'], 1)

    def test_main_propose_since_isolates_bad_repository_and_never_activates(self):
        bad = Path(self.tmp.name) / 'a-malformed'
        bad.mkdir()
        subprocess.run(['git', 'init', '-q', str(bad)], check=True)
        broken = bad / '.zpc/memory/lessons.jsonl'
        broken.parent.mkdir(parents=True)
        broken.write_text('[]\n')
        self.transcript(self.home / '.codex/sessions/bad.jsonl', bad)
        self.transcript(self.home / '.codex/sessions/good.jsonl')
        def model(stage, evidence):
            if stage == 'extraction':
                return {'tripwires': [dict(self.candidate, sessions=[evidence['sessions'][0]['session']])]}
            return self.model(stage, evidence)
        with patch.object(curator, 'model_spec'), patch.object(curator, 'model_call', side_effect=model):
            rc, receipt, _ = self.main('--propose', '--since', '7d')
        self.assertEqual(rc, 2)  # Partial receipt, not an aborted scan.
        self.assertEqual([r['status'] for r in receipt['repos']], ['failed', 'complete'])
        self.assertEqual(len(self.pending()), 1)
        self.assertFalse(self.store.exists())
        self.assertEqual(broken.read_text(), '[]\n')

    def test_shell_propose_dry_run_needs_no_model_or_terminal_app(self):
        self.transcript(self.home / '.claude/projects/p/s.jsonl')
        result = self.cli('harvest', '--propose', '--since', '24h', '--dry-run')
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt['repos'][0]['model_calls'], 0)
        self.assertFalse(self.store.exists())
        self.assertFalse(self.state.exists())

    def test_archive_cli_is_lossless_idempotent_and_isolates_malformed_repo(self):
        raw = json.dumps(self.row, indent=None, separators=(', ', ': ')).encode() + b'\r\n'
        original = b'{"id":"les-old","takeaway":"diary"}\n' + raw
        self.store.write_bytes(original)
        bad = self.root.parent / 'broken/.zpc/memory/lessons.jsonl'
        bad.parent.mkdir(parents=True)
        bad.write_text('{bad}\n')
        result = self.cli('harvest', '--archive-legacy', '--archive-root', str(self.root.parent))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)['status'], 'partial')
        self.assertEqual(self.store.read_bytes(), raw)
        archive = self.root / '.zpc/archive' / curator.ARCHIVE / 'lessons.jsonl'
        self.assertEqual(archive.read_bytes(), original)
        result = self.cli('harvest', '--archive-legacy', '--archive-root', str(self.root.parent))
        self.assertEqual(json.loads(result.stdout)['archives'], [])
        self.assertEqual(self.store.read_bytes(), raw)
        self.assertEqual(archive.read_bytes(), original)

    def test_retired_schedules_never_write_or_call_launchctl(self):
        for options in [('--daily',), ('--install-schedule',), ('--auto',)]:
            result = self.cli('harvest', *options)
            self.assertEqual(result.returncode, 2)
            self.assertIn('retired', result.stderr)
        self.assertFalse(self.state.exists())
        self.assertFalse((self.home / 'Library/LaunchAgents').exists())
        self.assertNotIn('_maybe_auto_harvest', (ROOT / 'tools/agent-zpc/lib/integration.sh').read_text())

    def test_approval_requires_reason_and_valid_live_anchor(self):
        identifier = self.mine()['proposed'][0]
        self.assertEqual(self.cli('harvest', '--approve', identifier).returncode, 2)
        self.assertEqual(self.cli('harvest', '--approve', identifier, '--reason', 'Too Broad').returncode, 2)
        (self.root / 'code.py').write_text('trap = False\n')
        self.assertEqual(self.cli('harvest', '--approve', identifier, '--reason', 'high-signal-trap').returncode, 2)
        self.assertFalse(self.store.exists())
        self.assertFalse((self.state / 'calibration.jsonl').exists())
        self.assertEqual(self.pending()[0]['status'], 'pending')
        self.assertEqual(self.cli('harvest', '--reject', identifier, '--reason', 'already-tested').returncode, 0)

    def test_approval_recovers_crash_after_activation_without_duplicate_rows(self):
        identifier = self.mine()['proposed'][0]
        write = curator.write_rows
        def fail_calibration(path, rows):
            if path.name == 'calibration.jsonl':
                raise OSError('simulated crash after active-store commit')
            return write(path, rows)
        with patch.object(curator, 'write_rows', side_effect=fail_calibration):
            with self.assertRaises(OSError):
                curator.rule_proposal(self.state, identifier, 'approved', 'high-signal-trap')
        self.assertEqual(len(curator.read_rows(self.store)), 1)
        self.assertEqual(self.pending()[0]['status'], 'approving')
        for _ in range(2):
            result = self.cli('harvest', '--approve', identifier, '--reason', 'high-signal-trap')
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(curator.read_rows(self.store)), 1)
        self.assertEqual(len(curator.read_rows(self.state / 'calibration.jsonl')), 1)
        self.assertEqual(self.pending(), [])
        self.assertEqual(self.cli('harvest', '--reject', identifier, '--reason', 'too-broad').returncode, 2)

    def test_parallel_approval_is_idempotent(self):
        identifier = self.mine()['proposed'][0]
        cmd = [str(ROOT / 'tools/agent-zpc/agent-zpc'), 'harvest', '--approve', identifier, '--reason', 'high-signal-trap']
        workers = [subprocess.Popen(cmd, cwd=self.root, env=self.env, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True) for _ in range(2)]
        for worker in workers:
            out, err = worker.communicate(timeout=30)
            self.assertEqual(worker.returncode, 0, err + out)
        self.assertEqual(len(curator.read_rows(self.store)), 1)
        self.assertEqual(len(curator.read_rows(self.state / 'calibration.jsonl')), 1)

    def test_review_recovers_crashes_before_activation_and_after_calibration(self):
        identifier = self.mine()['proposed'][0]
        with patch.object(triggers, 'append_tripwire', side_effect=OSError('before activation')):
            with self.assertRaises(OSError):
                curator.rule_proposal(self.state, identifier, 'approved', 'high-signal-trap')
        self.assertFalse(self.store.exists())
        write = curator.write_rows
        def fail_completion(path, rows):
            if path.name == 'proposals.jsonl' and rows[0]['status'] == 'approved':
                raise OSError('after calibration')
            return write(path, rows)
        with patch.object(curator, 'write_rows', side_effect=fail_completion):
            with self.assertRaises(OSError):
                curator.rule_proposal(self.state, identifier, 'approved', 'high-signal-trap')
        self.assertEqual(len(curator.read_rows(self.store)), 1)
        self.assertEqual(len(curator.read_rows(self.state / 'calibration.jsonl')), 1)
        # Recovery must not renew or revalidate an already committed approval.
        (self.root / 'code.py').write_text('trap = False\n')
        result = self.cli('harvest', '--approve', identifier, '--reason', 'high-signal-trap')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(curator.read_rows(self.store)), 1)
        self.assertEqual(len(curator.read_rows(self.state / 'calibration.jsonl')), 1)
        self.assertEqual(self.pending(), [])

    def test_calibration_reaches_actual_model_prompt(self):
        import ai_router
        from types import SimpleNamespace
        examples = [{'decision': 'approved', 'reason': 'high-signal-trap', 'candidate': self.candidate},
                    {'decision': 'rejected', 'reason': 'belongs-in-code', 'candidate': self.candidate}]
        with patch.object(curator, 'model_spec'), patch.dict(os.environ, {'GOOGLE_API_KEY': 'fixture-only'}), \
                patch.object(ai_router, 'llm_call', return_value=SimpleNamespace(text='{"tripwires": []}')) as call:
            curator.model_call('extraction', {'calibration': examples})
        messages = call.call_args.args[1]
        self.assertIn('human must approve', messages[0]['content'])
        self.assertEqual(json.loads(messages[1]['content'])['calibration'], examples)

    def test_archive_failure_never_removes_unarchived_bytes(self):
        original = b'{"id":"les-old","takeaway":"diary"}\n' + json.dumps(self.row).encode() + b'\n'
        self.store.write_bytes(original)
        with patch.object(triggers, 'atomic_bytes', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                curator.archive_store(self.root / '.zpc')
        self.assertEqual(self.store.read_bytes(), original)

    def test_approval_enforces_capacity_at_accept_time(self):
        identifier = self.mine()['proposed'][0]
        for number in range(triggers.TRIPWIRE_CAP):
            triggers.append_tripwire(self.store, dict(self.row, id=f'les-{number:08x}'), self.root)
        before = self.store.read_bytes()
        result = self.cli('harvest', '--approve', identifier, '--reason', 'high-signal-trap')
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.store.read_bytes(), before)
        self.assertFalse((self.state / 'calibration.jsonl').exists())
        self.assertEqual(self.pending()[0]['status'], 'pending')

    def test_miner_never_bypasses_store_ownership_refusal(self):
        with patch.object(curator, 'store_for', return_value=None):
            with self.assertRaisesRegex(ValueError, 'ownership'):
                self.mine()
        self.assertFalse(self.store.exists())

    def test_model_response_cannot_smuggle_approval_or_correction(self):
        self.candidate.update(id='les-bad', retracts='les-abc123', approval=True, status='approved')
        self.mine()
        candidate = self.pending()[0]['candidate']
        for field in ('retracts', 'approval', 'status'):
            self.assertNotIn(field, candidate)
        self.assertNotEqual(candidate['id'], 'les-bad')
        self.assertFalse(self.store.exists())


if __name__ == '__main__':
    unittest.main()
