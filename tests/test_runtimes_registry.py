#!/usr/bin/env python3
"""Runtime registry, real identity readers, and isolated worker launch contracts.

No vendor worker, desktop app, or model job is started by this suite.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pty
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = json.loads((ROOT / 'lib/runtimes.json').read_text())
HOOK = runpy.run_path(str(ROOT / 'lib/hook_identity.py'))
COORD = runpy.run_path(str(ROOT / 'tools/agent-coord'))
SPEC = importlib.util.spec_from_file_location('runtime_dispatch', ROOT / 'tools/agent-manna/dispatch.py')
d = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(d)
NEW = REGISTRY['identity_variables'][1:6]
SESSION = '12345678-abcd-4abc-8def-123456789abc'


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='runtime-registry-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.env = {'PATH': os.environ['PATH'], 'HOME': str(self.root),
                    'AGENT_DO_HOME': str(self.root / 'agent-home'), 'AGENT_DO_REPO': str(ROOT),
                    'MANNA_OPERATOR': '0', 'AGENT_DO_BOOTSTRAP_PROMPT_MODE': 'disabled',
                    'AGENT_DO_HOOK_AI': 'off', 'AGENT_DO_SUGGEST_AI': 'off',
                    'AGENT_DO_COORD_ISOLATION_NUDGE': '0'}
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True, env=self.env)

    def answer(self, command, env):
        result = subprocess.run([str(x) for x in command], cwd=self.root, env=self.env | env,
                                text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def test_registry_parity(self):
        self.assertEqual(REGISTRY['contract'], 'agent-do-runtimes/1')
        self.assertEqual(set(REGISTRY['runtimes']), {'codex', 'claude', 'antigravity', 'opencode', 'droid', 'cursor', 'amp'})
        self.assertEqual(HOOK['IDENTITY_CANDIDATES'], tuple(tuple(row) for row in REGISTRY['identity_variables']))
        self.assertEqual(COORD['THREAD_CANDIDATES'], [(rt, var) for var, rt in REGISTRY['identity_variables']])
        self.assertEqual(set(COORD['RUNTIMES']) - {'human', 'other'}, set(d.RUNTIMES))
        self.assertEqual(COORD['RUNTIME_EXECUTABLES'], {name: rt for rt, row in REGISTRY['runtimes'].items()
                                                     for name in row['executables'] if name != 'agent'})
        for path in ('host.rs', 'managed_cli.rs'):
            source = (ROOT / 'tools/agent-manna/src' / path).read_text()
            for variable, _ in REGISTRY['identity_variables']:
                self.assertIn('"' + variable + '"', source)

    def test_each_native_identity_and_matching_coord_override(self):
        for variable, runtime in NEW:
            with self.subTest(variable=variable):
                label = runtime + '-' + re.sub('[^a-z0-9]', '', SESSION)[:16]
                for extra in ({}, {'AGENT_DO_COORD_SESSION': SESSION}):
                    env = {variable: SESSION, **extra}
                    manna = self.answer([d.core_binary(), 'identity', '--json'], env)
                    self.assertEqual(manna['session'], label)
                    self.assertEqual(manna['resolution']['source'], 'environment')
                    self.assertEqual(manna['resolution']['runtime'], runtime)
                    self.assertEqual(manna['resolution']['variable'], variable)
                    self.assertTrue(manna['identity_health']['ready'])
                    self.assertEqual(manna['identity_health']['issues'], [])
                    coord = self.answer([ROOT / 'tools/agent-coord', 'whoami', '--json'], env)
                    self.assertEqual((coord['agent_id'], coord['runtime']), (label, runtime))
                    self.assertTrue(coord['identity_health']['ready'])

    def test_priority_agrees_across_readers(self):
        for index, (variable, runtime) in enumerate(REGISTRY['identity_variables']):
            env = {name: SESSION for name, _ in REGISTRY['identity_variables'][index:]}
            manna = self.answer([d.core_binary(), 'identity', '--json'], env)
            coord = self.answer([ROOT / 'tools/agent-coord', 'whoami', '--json'], env)
            self.assertEqual(manna['resolution']['variable'], variable)
            self.assertEqual(coord['runtime'], runtime)
            self.assertEqual(coord['agent_id'], manna['session'])

    def test_hooks_and_shells_share_native_rows(self):
        for variable, runtime in NEW:
            env = {variable: SESSION, 'AGENT_DO_COORD_SESSION': SESSION}
            shell = self.answer([ROOT / 'tools/agent-coord', 'touch', '--json'], env)
            result = subprocess.run([str(ROOT / 'tools/agent-coord'), 'touch', '--from-hook', '--json'],
                                    cwd=self.root, env=self.env | env, text=True, capture_output=True,
                                    input=json.dumps({'session_id': SESSION, 'cwd': str(self.root)}), timeout=20)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            hook = json.loads(result.stdout)
            self.assertEqual(hook['agent']['agent_id'], shell['agent']['agent_id'])
            self.assertEqual(hook['agent']['runtime'], runtime)
        records = json.loads(next((self.root / '.git/agent-do').rglob('agents.json')).read_text())
        self.assertEqual(len(records.get('agents', records)), 3)

    def test_new_runtime_health_reports_coord_mismatch_and_pinned_basis(self):
        for variable, runtime in NEW:
            for pin in ({}, {'MANNA_SESSION_ID': 'fixture', 'MANNA_SESSION_TOKEN': 'x' * 32}):
                env = {variable: SESSION, 'AGENT_DO_COORD_SESSION': 'another-session', **pin}
                report = self.answer([d.core_binary(), 'identity', '--json'], env)['identity_health']
                self.assertFalse(report['ready'])
                self.assertEqual(report['runtime'], runtime)
                self.assertEqual(report['basis'], 'pinned' if pin else 'consistent')
                self.assertEqual(report['issues'][0]['kind'], 'coord-runtime-mismatch')

    def test_hook_normalizes_foreign_identity_and_preserves_auth(self):
        inherited = {name: 'foreign' for name, _ in REGISTRY['identity_variables']}
        auth = {key: 'fixture-not-a-secret' for key in ('FACTORY_API_KEY', 'CURSOR_API_KEY', 'CURSOR_API_KEY_FILE',
                                                       'AMP_API_KEY', 'AMP_URL', 'AMP_SETTINGS_FILE')}
        for runtime, variable in [('cursor', 'CURSOR_SESSION_ID'), ('droid', 'DROID_SESSION_ID'), ('amp', 'AMP_THREAD_ID')]:
            env = HOOK['session_environment'](SESSION, inherited | auth, runtime)
            self.assertEqual(env[variable], SESSION)
            self.assertEqual(env['AGENT_DO_COORD_SESSION'], SESSION)
            self.assertTrue(all(not env[name] for name in inherited if name != variable))
            self.assertEqual({key: env[key] for key in auth}, auth)
            answer = self.answer([d.core_binary(), 'identity', '--json'], env)
            self.assertTrue(answer['identity_health']['ready'])
            self.assertEqual(answer['resolution']['runtime'], runtime)
            blank = HOOK['session_environment']('', inherited, runtime)
            self.assertTrue(all(not blank[name] for name in inherited))
            pin = {'MANNA_SESSION_ID': 'fixture-lane', 'MANNA_SESSION_TOKEN': 'x' * 32,
                   'AGENT_DO_COORD_SESSION': 'fixture-coord'}
            pinned = HOOK['session_environment'](SESSION, pin, runtime)
            self.assertEqual({key: pinned[key] for key in pin}, pin)

    def test_preflight_digest_and_new_identity_leaks(self):
        for variable, _ in NEW:
            result = subprocess.run([d.core_binary(), 'identity', '--preflight', '--json'],
                                    env=self.env | {variable: ''}, text=True, capture_output=True, check=False)
            report = json.loads(result.stdout)
            self.assertEqual(result.returncode, 2)
            self.assertEqual([row['name'] for row in report['leaks']], [variable])
            self.assertEqual(report['launch_contract_digest'], 'sha256:' + hashlib.sha256(
                (ROOT / 'lib/launch-identity.json').read_bytes()).hexdigest())


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='runtime-dispatch-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.item = {'id': 'mn-abc123', 'type': 'item', 'title': 'Runtime fixture', 'status': 'open',
                     'prompt': '.handoff/fixture.md'}
        blank = "---\nmanna: mn-abc123\nbinding: ''\n---\nFixture.\n"
        self.item['handoff_digest'] = 'sha256:' + hashlib.sha256(blank.encode()).hexdigest()
        path = self.root / self.item['prompt']
        path.parent.mkdir()
        path.write_text(blank.replace("binding: ''", 'binding: ' + self.item['handoff_digest']))

    def plan(self, runtime, model=None, profile=None):
        args = argparse.Namespace(runtime=runtime, model=model, level=None, isolation='checkout', plan_only=True)
        with patch.object(d, 'locate_runtime', return_value='/fixture/bin/' + runtime), patch.object(d, 'run') as calls:
            plan = d.launch_plan(self.root, {'effective': 'ready'},
                                 {'issue': self.item, 'dispatch_resolved': profile or {}}, args)
            calls.assert_not_called()
        return plan

    def test_plans_are_deterministic_and_have_no_live_effects(self):
        for runtime, model in [('droid', 'claude-opus-5-5'), ('cursor', 'gpt-5'), ('amp', 'openai/gpt-6-astra')]:
            plan = self.plan(runtime)
            self.assertEqual(plan, self.plan(runtime))
            self.assertEqual((plan['model'], plan['effort']), (model, 'high'))
            self.assertFalse((self.root / '.dev').exists())
            self.assertNotIn('-x', plan['argv'])
            self.assertNotIn('--execute', plan['argv'])
        cursor = self.plan('cursor', profile={'runtime': 'codex', 'model': 'wrong-lab', 'level': 'max'})
        self.assertEqual(cursor['model'], 'gpt-5')
        self.assertEqual(self.plan('amp', 'high')['argv'][3:5], ['--mode', 'high'])

    def test_droid_settings_and_identity_are_realized_once(self):
        plan = self.plan('droid')
        prepared = d.prepare_runtime(plan)
        self.assertNotEqual(prepared['worker_session'], plan['worker_session'])
        settings = Path(prepared['settings_path'])
        self.assertEqual(json.loads(settings.read_text()), {'model': 'claude-opus-5-5', 'reasoningEffort': 'high'})
        self.assertEqual(settings.stat().st_mode & 0o777, 0o600)
        self.assertIn('export DROID_SESSION_ID=' + prepared['worker_session'], prepared['command'])
        self.assertIn(str(settings), prepared['argv'])
        self.assertNotEqual(d.prepare_runtime(plan)['worker_session'], prepared['worker_session'])

    def test_droid_settings_refuse_an_escaped_directory(self):
        outside = self.root / 'outside'
        outside.mkdir()
        checkout = self.root / 'checkout'
        checkout.mkdir()
        (checkout / '.dev').symlink_to(outside, target_is_directory=True)
        plan = self.plan('droid')
        plan['working_directory'] = str(checkout)
        plan['settings_path'] = str(checkout / '.dev/<worker-session-id>.json')
        with self.assertRaisesRegex(d.Refused, 'escapes'):
            d.prepare_runtime(plan)
        self.assertEqual(list(outside.iterdir()), [])

    def test_cursor_refuses_before_chat_creation(self):
        for response in ('{"isAuthenticated": false}', '{}', 'not json'):
            with patch.object(d, 'run', return_value=subprocess.CompletedProcess([], 0, response, '')) as run:
                with self.assertRaisesRegex(d.Refused, 'cursor-agent login'):
                    d.prepare_runtime(self.plan('cursor'))
                self.assertEqual(run.call_count, 1)
        with patch.object(d, 'run', side_effect=d.Refused('timed out')):
            with self.assertRaisesRegex(d.Refused, 'cursor-agent login'):
                d.cursor_preflight('/fixture/cursor-agent')

    def test_cursor_chat_and_worker_identity_agree(self):
        plan = self.plan('cursor')
        answers = [subprocess.CompletedProcess([], 0, '{"isAuthenticated": true}', ''),
                   subprocess.CompletedProcess([], 0, SESSION + '\n', '')]
        with patch.object(d, 'run', side_effect=answers) as run:
            prepared = d.prepare_runtime(plan)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(prepared['argv'][1:3], ['--resume', SESSION])
        self.assertIn('export CURSOR_SESSION_ID=' + SESSION, prepared['command'])
        self.assertEqual(plan['worker_session'], '<cursor-chat-id>')
        for text in ('', 'error: offline', '$(touch unsafe)'):
            answers[1] = subprocess.CompletedProcess([], 0, text, '')
            with patch.object(d, 'run', side_effect=answers), self.assertRaisesRegex(d.Refused, 'create-chat failed'):
                d.prepare_runtime(plan)

    def test_amp_auth_gate(self):
        def answers(accounts, code=0):
            return [subprocess.CompletedProcess([], 0, '2026-12-19', ''),
                    subprocess.CompletedProcess([], code, json.dumps({'accounts': accounts}), '')]
        for accounts in ([], {}, None):
            with patch.dict(os.environ, {}, clear=True), patch.object(d, 'run', side_effect=answers(accounts)):
                with self.assertRaisesRegex(d.Refused, 'amp login'):
                    d.amp_preflight('/fixture/amp')
        with patch.dict(os.environ, {}, clear=True), patch.object(d, 'run', side_effect=answers([{'userID': 'fixture'}])):
            d.amp_preflight('/fixture/amp')
        with patch.dict(os.environ, {'AMP_API_KEY': 'fixture-only'}, clear=True), patch.object(d, 'run', side_effect=answers([], 1)):
            d.amp_preflight('/fixture/amp')

    def test_amp_prompt_stdin_retains_terminal_stdout(self):
        plan = self.plan('amp')
        capture = self.root / 'capture.json'
        fixture = self.root / 'amp-fixture'
        fixture.write_text('#!' + sys.executable + '\nimport json,sys,os\n'
                           + 'open(' + repr(str(capture)) + ',"w").write(json.dumps({"stdin":sys.stdin.read(),'
                           '"tty":os.isatty(1),"argv":sys.argv[1:]}))\n')
        fixture.chmod(0o755)
        plan['executable'] = str(fixture)
        plan['argv'][0] = str(fixture)
        plan['stdin'] = "literal `value` $(exit 99) 'quotes'\nsecond line"
        master, slave = pty.openpty()
        try:
            result = subprocess.run(['/bin/sh', '-c', d.worker_command(plan)], stdin=subprocess.DEVNULL,
                                    stdout=slave, stderr=slave, timeout=10)
        finally:
            os.close(slave)
            os.close(master)
        self.assertEqual(result.returncode, 0)
        report = json.loads(capture.read_text())
        self.assertEqual(report['stdin'], plan['stdin'] + '\n')
        self.assertTrue(report['tty'])
        self.assertEqual(report['argv'], plan['argv'][1:])

    def test_identity_scrub_keeps_auth_and_amp_settings(self):
        preserved = {key: 'fixture' for key in ('FACTORY_API_KEY', 'CURSOR_API_KEY', 'CURSOR_API_KEY_FILE',
                                                'AMP_API_KEY', 'AMP_URL', 'AMP_SETTINGS_FILE')}
        identities = {name: SESSION for name, _ in REGISTRY['identity_variables']}
        with patch.dict(os.environ, identities | preserved, clear=True):
            self.assertEqual(d.clean_environment(), preserved)
            self.assertIn('export AMP_SETTINGS_FILE=fixture;', self.plan('amp')['command'])
        with patch.dict(os.environ, {'OPENCODE_CONFIG_DIR': '/fixture/config'}, clear=True):
            self.assertNotIn('OPENCODE_CONFIG_DIR', d.clean_environment())
            plan = {'runtime': 'opencode', 'executable': '/fixture/opencode', 'model': 'provider/model',
                    'effort': 'high', 'argv': ['/fixture/opencode']}
            self.assertIn('export OPENCODE_CONFIG_DIR=/fixture/config;', d.worker_command(plan))

    def test_generic_agent_requires_cursor_vendor_evidence(self):
        binary = self.root / 'agent'
        binary.write_text('#!/bin/sh\nexit 0\n')
        binary.chmod(0o755)
        registry = {**REGISTRY, 'extra_search_dirs': []}
        with patch.object(d, 'REGISTRY', registry), patch.object(d.Path, 'home', return_value=self.root):
            for help_text, accepted in [('Unrelated agent', False), ('Cursor Agent command line', True)]:
                responses = [subprocess.CompletedProcess([], 0, str(self.root), ''),
                             subprocess.CompletedProcess([], 0, help_text, '')]
                with patch.object(d, 'run', side_effect=responses):
                    if accepted:
                        self.assertEqual(d.locate_runtime('cursor'), str(binary))
                    else:
                        with self.assertRaisesRegex(d.Refused, 'not found'):
                            d.locate_runtime('cursor')


if __name__ == '__main__':
    unittest.main(verbosity=2)
