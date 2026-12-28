#!/usr/bin/env python3
"""Native lifecycle contract tests, including disposable real Git/Manna/tmux."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('manna_dispatch', ROOT / 'tools/agent-manna/dispatch.py')
d = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(d)


def options(**kw):
    return argparse.Namespace(runtime=None, model=None, level=None, isolation=None, **kw)


class Plans(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.item = {'id': 'mn-abc123', 'type': 'item', 'title': 'Build fixture', 'status': 'open',
                     'prompt': '.handoff/fixture.md'}
        path = self.root / self.item['prompt']
        path.parent.mkdir()
        blank = "---\nworkflow: 2\nmanna: mn-abc123\nbinding: ''\n---\nFixture work.\n"
        self.item['handoff_digest'] = 'sha256:' + hashlib.sha256(blank.encode()).hexdigest()
        path.write_text(blank.replace("binding: ''", 'binding: ' + self.item['handoff_digest']))
        self.row = {'kind': 'item', 'effective': 'ready'}
        self.shown = {'issue': self.item, 'dispatch_resolved': {}}
        self.patch = patch.object(d, 'locate_runtime', side_effect=lambda r: '/fixture/bin/' + {'antigravity': 'agy'}.get(r, r))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.preflight = patch.object(d, 'antigravity_preflight')
        self.preflight.start()
        self.addCleanup(self.preflight.stop)

    def plan(self, **profile):
        self.shown['dispatch_resolved'] = profile
        return d.launch_plan(self.root, self.row, self.shown, options())

    def test_plan_only_json_profiles(self):
        for runtime, level, expected in [('codex', 'med', 'medium'), ('claude', 'max', 'max'), ('antigravity', 'max', 'xhigh')]:
            self.shown['dispatch_resolved'] = {'runtime': runtime, 'level': level, 'model': 'staffed-model'}
            state = {'root': str(self.root), 'all': [{'id': self.item['id'], **self.row}]}
            output = io.StringIO()
            with patch.object(d, 'checkout_root', return_value=self.root), patch.object(d, 'core_binary', return_value='fixture-core'), patch.object(d, 'core', side_effect=[state, self.shown]), patch.object(d, 'dispatch_one') as live, redirect_stdout(output):
                self.assertEqual(d.main(['dispatch', self.item['id'], '--plan-only', '--json']), 0)
            payload = json.loads(output.getvalue())
            plan = payload['items'][0]
            self.assertEqual((payload['contract'], payload['mode']), ('manna-dispatch/1', 'plan'))
            self.assertEqual(plan['effort'], expected)
            self.assertEqual(plan['model'], 'staffed-model')
            self.assertIn('; exec ', plan['command'])
            self.assertIn('MANNA_SESSION_TOKEN', plan['clear_env'])
            self.assertIn('CODEX_THREAD_ID', plan['clear_env'])
            self.assertIn('ANTIGRAVITY_CONVERSATION_ID', plan['clear_env'])
            exec_argv = shlex.split(plan['command'].split('; exec ')[-1])
            if runtime == 'antigravity':
                self.assertEqual(exec_argv[1], '--settings')
                self.assertEqual(json.loads(exec_argv[2]), {
                    'agentMode': '', 'enableTerminalSandbox': False,
                    'altScreenMode': 'always', 'copyOnSelect': True,
                })
                self.assertEqual([exec_argv[0], *exec_argv[3:]], plan['argv'])
                self.assertNotIn('--settings', plan['argv'])
                self.assertEqual(Path(plan['argv'][0]).name, 'agy')
                self.assertEqual(plan['argv'][-2:], ['--prompt-interactive', plan['brief']])
                self.assertEqual(d.worker_command(plan), plan['command'])
            else:
                self.assertEqual(exec_argv, plan['argv'])
            self.assertIn('Never steal a claim', plan['brief'])
            self.assertIn(str(self.root), plan['brief'])
            self.assertFalse((self.root / '.dev').exists())
            live.assert_not_called()
        self.assertEqual(self.plan()['model'], 'gpt-6-astra')
        self.assertEqual(self.plan()['level'], 'max')
        self.assertEqual(self.plan(runtime='claude')['model'], 'fable')
        self.assertEqual(self.plan(runtime='antigravity')['level'], 'high')
        self.assertEqual(self.plan(runtime='antigravity')['model'], '')
        self.assertIn('unset SSH_CLIENT SSH_CONNECTION SSH_TTY', self.plan(runtime='antigravity')['command'])
        self.assertIn('--no-daemon', self.plan()['argv'])

    def test_overrides_track_and_ready_selection(self):
        self.shown['dispatch_resolved'] = {'runtime': 'claude', 'model': 'staffed', 'level': 'med', 'isolation': 'checkout'}
        args = options()
        args.runtime, args.model, args.level, args.isolation = 'codex', 'override', 'high', 'worktree'
        plan = d.launch_plan(self.root, self.row, self.shown, args)
        self.assertEqual((plan['runtime'], plan['model'], plan['level'], plan['isolation']), ('codex', 'override', 'high', 'worktree'))
        self.item['type'] = 'track'
        self.assertEqual(self.plan(isolation='worktree')['isolation'], 'checkout')
        self.assertIn('Work the whole track', self.plan()['brief'])
        self.assertEqual(d.launch_plan(self.root, self.row, self.shown, args)['isolation'], 'worktree')

    def test_ready_selection_and_runtime_absence(self):
        row = {**self.item, **self.row, 'status': 'open'}
        state = {'root': str(self.root), 'all': [row,
                 {**row, 'id': 'mn-bbbbbb', 'status': 'in_progress'},
                 {**row, 'id': 'mn-cccccc', 'kind': 'dream'},
                 {**row, 'id': 'mn-dddddd', 'effective': 'blocked'},
                 {**row, 'id': 'mn-eeeeee', 'claimed_by': 'someone'}]}
        with patch.object(d, 'checkout_root', return_value=self.root), patch.object(d, 'core_binary', return_value='fixture-core'), patch.object(d, 'core', side_effect=[state, self.shown]), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(d.main(['dispatch', '--ready', '--plan-only', '--json']), 0)
        self.assertEqual([p['id'] for p in json.loads(output.getvalue())['items']], ['mn-abc123'])
        with patch.object(d, 'locate_runtime', side_effect=d.Refused('executable absent')):
            with self.assertRaisesRegex(d.Refused, 'executable absent'):
                self.plan()
        self.assertFalse((self.root / '.dev').exists())

    def test_refusals(self):
        for field, value, message in [('type', 'dream', 'Dreams cannot'), ('type', 'other', 'unsupported kind'),
                                      ('status', 'blocked', 'open and unclaimed'), ('claimed_by', 'someone', 'open and unclaimed'),
                                      ('handoff_digest', '', 'sealed')]:
            old = self.item.get(field)
            self.item[field] = value
            with self.assertRaisesRegex(d.Refused, message):
                self.plan()
            if old is None:
                self.item.pop(field)
            else:
                self.item[field] = old
        self.row['effective'] = 'blocked'
        with self.assertRaisesRegex(d.Refused, 'not ready'):
            self.plan()
        self.row['effective'] = 'ready'
        with (self.root / self.item['prompt']).open('a') as stream:
            stream.write('unsealed edit')
        with self.assertRaisesRegex(d.Refused, 'binding changed'):
            self.plan()

    def test_missing_target_and_bad_id(self):
        for command in ('dispatch', 'reap'):
            with redirect_stdout(io.StringIO()), patch.object(d, 'core_binary') as core:
                self.assertEqual(d.main([command, '--json']), 2)
                core.assert_not_called()
        for value in ('../../escape', 'mn-ABC123', 'mn-abc123;id'):
            with self.assertRaises(d.Refused):
                d.validate_id(value)

    def test_dispatch_joins_steward_and_launches_the_resealed_digest(self):
        (self.root / '.manna').mkdir()
        old_digest = self.item['handoff_digest']
        board_file = self.root / '.manna/issues.jsonl'
        board_file.write_text(json.dumps(self.item) + '\n')
        joined = []

        def intake(argv, **kwargs):
            self.assertEqual(kwargs['timeout'], 180)
            self.assertFalse(kwargs['check'])
            joined.append(argv)
            path = self.root / self.item['prompt']
            text = path.read_text().replace(old_digest, "''") + 'Upgraded owner work.\n'
            digest = 'sha256:' + hashlib.sha256(text.encode()).hexdigest()
            path.write_text(text.replace("binding: ''", 'binding: ' + digest))
            self.item['handoff_digest'] = digest
            board_file.write_text(json.dumps(self.item) + '\n')
            catalog = d.steward.empty_catalog()
            catalog['items'][self.item['id']] = {
                'content_hash': d.steward.item_content_hash(self.item),
                'codebase_hash': d.steward.item_codebase_hash(self.root, [], d.steward.RepoIndex.from_files([])),
                'codebase_paths': [], 'work_kind': 'build', 'readiness': 'ready',
                'display_title': self.item['title'], 'footprint': {'paths': []},
            }
            (self.root / d.steward.CATALOG_REL).write_text(json.dumps(catalog))
            return subprocess.CompletedProcess(argv, 0, '{}', '')

        def core(binary, verb, *args, **kwargs):
            if verb == 'state':
                return {'root': str(self.root), 'all': [{'id': self.item['id'], **self.row}]}
            return self.shown

        with patch.object(d, 'checkout_root', return_value=self.root), \
             patch.object(d, 'core_binary', return_value='fixture-core'), \
             patch.object(d, 'core', side_effect=core), \
             patch.object(d, 'caller_lead', return_value=(None, None)), \
             patch.object(d.steward, '_ai_enabled', return_value=True), \
             patch.object(d, 'run', side_effect=intake), \
             patch.object(d, 'dispatch_one', return_value={}) as launch, redirect_stdout(io.StringIO()):
            self.assertEqual(d.main(['dispatch', self.item['id'], '--json']), 0)
        self.assertEqual(len(joined), 1)
        plan = launch.call_args.args[1]
        self.assertIn(self.item['handoff_digest'], plan['brief'])
        self.assertNotIn(old_digest, plan['brief'])

    def test_failed_steward_join_refuses_before_launch(self):
        state = {'root': str(self.root), 'all': [{'id': self.item['id'], **self.row}]}
        with patch.object(d, 'checkout_root', return_value=self.root), \
             patch.object(d, 'core_binary', return_value='fixture-core'), \
             patch.object(d, 'core', return_value=state), \
             patch.object(d, 'caller_lead', return_value=(None, None)), \
             patch.object(d.steward, '_ai_enabled', return_value=True), \
             patch.object(d, 'run', return_value=subprocess.CompletedProcess([], 1, '', 'failed')), \
             patch.object(d, 'dispatch_one') as launch, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(d.main(['dispatch', self.item['id'], '--json']), 2)
        launch.assert_not_called()
        self.assertIn('Steward intake', json.loads(out.getvalue())['error'])
        self.assertIn('failed', json.loads(out.getvalue())['error'])

    def test_steward_join_reports_json_errors_and_stderr(self):
        for stdout, stderr, code, expected in (
            (json.dumps({'intake': {'errors': [{'id': self.item['id'], 'error': 'input budget exceeded'}]}}), '', 1, 'input budget exceeded'),
            (json.dumps({'error': 'catalog lock refused'}), '', 1, 'catalog lock refused'),
            (json.dumps({'board': {'error': 'board review failed'}}), '', 0, 'board review failed'),
            ('not json', 'missing module yaml', 1, 'missing module yaml'),
            ('startup failed', '', 1, 'startup failed'),
            (json.dumps({'intake': {'errors': [None]}, 'fresh': False}), '', 0, 'current catalog entry'),
        ):
            with self.subTest(expected=expected), \
                 patch.object(d.steward, '_ai_enabled', return_value=True), \
                 patch.object(d.steward, 'load_board_issues', return_value=[]), \
                 patch.object(d.steward, 'load_catalog', return_value={'items': {}}), \
                 patch.object(d, 'run', return_value=subprocess.CompletedProcess([], code, stdout, stderr)):
                with self.assertRaisesRegex(d.Refused, expected):
                    d.join_steward(self.root, self.item['id'])

    def test_caller_socket_selection_for_dispatch_and_reap(self):
        path = self.root / 'caller.sock'
        server = socket.socket(socket.AF_UNIX)
        self.addCleanup(server.close)
        server.bind(str(path))
        ordinary = self.root / 'ordinary'
        ordinary.write_text('not a socket')
        cases = [({}, [], None),
                 ({'TMUX': f' {path} ,123,0'}, [], str(path)),
                 ({'TMUX': f'{path},123,0', 'AGENT_DO_TMUX_SOCKET': 'configured'}, [], 'configured'),
                 ({'TMUX': f'{path},123,0', 'AGENT_DO_TMUX_SOCKET': 'configured'}, ['--socket', 'explicit'], 'explicit'),
                 ({'TMUX': f'{self.root / "missing"},123,0'}, [], None),
                 ({'TMUX': f'{ordinary},123,0'}, [], None),
                 ({'TMUX': ',123,0'}, [], None)]
        state = {'root': str(self.root), 'all': [{'id': self.item['id'], **self.row}]}
        for verb in ('dispatch', 'reap'):
            for env, extra, expected in cases:
                with self.subTest(verb=verb, env=env, extra=extra), \
                     patch.dict(os.environ, env, clear=True), \
                     patch.object(d, 'checkout_root', return_value=self.root), \
                     patch.object(d, 'core_binary', return_value='fixture-core'), \
                     patch.object(d, 'core', side_effect=[state, self.shown, state, self.shown]), \
                     patch.object(d, 'caller_lead', return_value=(None, None)), \
                     patch.object(d, 'dispatch_one', return_value={}) as dispatch, \
                     patch.object(d, 'reap_one', return_value={}) as reap, redirect_stdout(io.StringIO()):
                    self.assertEqual(d.main([verb, self.item['id'], '--json', *extra]), 0)
                    self.assertEqual((dispatch if verb == 'dispatch' else reap).call_args.args[-1], expected)
                    self.assertNotIn('TMUX', d.clean_environment())
                    self.assertIsNone(d.caller_tmux_socket({}))

    def test_caller_identity_before_cleaning_and_across_repos(self):
        principal = {'session': 'codex-authenticated', 'proof': 'sha256:fixture'}
        for source in ('explicit', 'host', 'environment'):
            for name in d.NATIVE_SESSION_NAMES:
                with self.subTest(source=source, marker=name):
                    token = 'ses_native-nonhex.123:lead'
                    answer = {**principal, 'success': True, 'resolution': {'source': source}}
                    result = subprocess.CompletedProcess([], 0, json.dumps(answer), '')
                    with patch.dict(os.environ, {name: token, 'PWD': '/another/repository'}, clear=True), patch.object(d, 'run', return_value=result) as invoke:
                        self.assertEqual(d.caller_lead('core', self.root), (token, principal))
                        self.assertEqual(d.clean_environment(), {'PWD': '/another/repository'})
                        self.assertEqual(invoke.call_args.kwargs['env'][name], token)
                        self.assertEqual(invoke.call_args.kwargs['cwd'], self.root)
                        self.assertEqual(d.caller_lead('core', self.root, 'override'), ('override', principal))
        with patch.dict(os.environ, {}, clear=True), patch.object(d, 'run', return_value=result):
            self.assertEqual(d.caller_lead('core', self.root), (principal['session'], principal))

    def test_operator_unavailable_and_invalid_parent(self):
        for answer, code in [({'session': 'operator', 'proof': 'sha256:fixture', 'resolution': {'source': 'operator'}}, 0),
                             ({'resolution': {'source': 'host'}}, 0), ({}, 2), ([], 0)]:
            with patch.object(d, 'run', return_value=subprocess.CompletedProcess([], code, json.dumps(answer), '')):
                self.assertEqual(d.caller_lead('core', self.root), (None, None))
                self.assertEqual(d.caller_lead('core', self.root, 'explicit-parent'), ('explicit-parent', None))
        with patch.object(d, 'run', side_effect=FileNotFoundError):
            self.assertEqual(d.caller_lead('core', self.root), (None, None))
        for token in ('', 'a' * 129, 'bad id', 'bad;command', 'newline\n'):
            with self.assertRaises(d.Refused):
                d.caller_lead('core', self.root, token)

    def test_parent_in_plan_without_binding_or_proof(self):
        state = {'root': str(self.root), 'all': [{'id': self.item['id'], **self.row}]}
        with patch.object(d, 'checkout_root', return_value=self.root), patch.object(d, 'core_binary', return_value='core'), \
             patch.object(d, 'core', side_effect=[state, self.shown]), \
             patch.object(d, 'caller_lead', return_value=('ses_parent', {'session': 'lead', 'proof': 'never-in-plan'})), \
             patch.object(d, 'dispatch_one') as live, redirect_stdout(io.StringIO()) as output:
            self.assertEqual(d.main(['dispatch', self.item['id'], '--plan-only', '--json']), 0)
        self.assertEqual(json.loads(output.getvalue())['items'][0]['parent_lead'], 'ses_parent')
        self.assertNotIn('never-in-plan', output.getvalue())
        live.assert_not_called()

    def test_antigravity_mcp_and_readiness(self):
        self.preflight.stop()
        response = subprocess.CompletedProcess([], 0, json.dumps({'registration': {'ok': True}, 'ready': True}), '')
        config = self.root / '.agents/mcp_config.json'
        config.parent.mkdir()
        with patch.object(Path, 'home', return_value=self.root), patch.object(d, 'run', return_value=response):
            config.write_text(json.dumps({'mcpServers': {'enabled': {}}}))
            with self.assertRaisesRegex(d.Refused, 'Enabled MCP server enabled'):
                d.antigravity_preflight(self.root)
            config.write_text(json.dumps({'mcpServers': {'disabled': {'disabled': True}}}))
            d.antigravity_preflight(self.root)
            for raw in ('{', '[]', '123', 'null', '{"mcpServers": []}'):
                with self.subTest(raw=raw):
                    config.write_text(raw)
                    with self.assertRaisesRegex(d.Refused, 'Unreadable MCP config'):
                        d.antigravity_preflight(self.root)
            response.stdout = json.dumps({'registration': {'ok': True}, 'ready': False,
                                          'effective_chain': {'gaps': [{'reason': 'exact readiness gap'}]}})
            with self.assertRaisesRegex(d.Refused, 'exact readiness gap'):
                d.antigravity_preflight(self.root)

    def test_antigravity_empty_user_mcp_config(self):
        self.preflight.stop()
        response = subprocess.CompletedProcess([], 0, json.dumps({'registration': {'ok': True}, 'ready': True}), '')
        config = self.root / '.gemini/config/mcp_config.json'
        config.parent.mkdir(parents=True)
        with patch.object(Path, 'home', return_value=self.root), patch.object(d, 'run', return_value=response):
            for raw in ('', ' \n\t\r\n'):
                with self.subTest(raw=raw):
                    config.write_text(raw, encoding='utf-8')
                    self.assertEqual(self.plan(runtime='antigravity')['runtime'], 'antigravity')

    def test_antigravity_mcp_symlinks_fail_closed(self):
        self.preflight.stop()
        response = subprocess.CompletedProcess([], 0, json.dumps({'registration': {'ok': True}, 'ready': True}), '')
        directory = self.root / '.gemini/config'
        directory.mkdir(parents=True)
        with patch.object(Path, 'home', return_value=self.root), patch.object(d, 'run', return_value=response):
            link = directory / 'cycle'
            link.symlink_to(directory, target_is_directory=True)
            with self.assertRaisesRegex(d.Refused, 'symlink cycle'):
                d.antigravity_preflight(self.root)
            link.unlink()
            for name in ('broken', 'mcp_config.json'):
                with self.subTest(name=name):
                    link = directory / name
                    link.symlink_to(directory / 'missing')
                    with self.assertRaisesRegex(d.Refused, 'Unreadable MCP config'):
                        d.antigravity_preflight(self.root)
                    link.unlink()

    def opencode_home(self, version='opencode v2.5.1'):
        """A home with OpenCode, agent-do's plugin and its adapter, and nothing of this machine's."""
        home = self.root / 'oc-home'
        binary = home / '.opencode/bin/opencode'
        binary.parent.mkdir(parents=True)
        binary.write_text(f'#!/bin/sh\necho "{version}"\n')
        binary.chmod(0o755)
        plugin = home / '.config/opencode/plugins/agent-do.ts'
        plugin.parent.mkdir(parents=True)
        plugin.write_text((ROOT / 'hooks/opencode/agent-do.ts').read_text())
        adapter = home / '.agent-do/hooks/opencode/agent-do-opencode-hook.py'
        adapter.parent.mkdir(parents=True)
        adapter.write_text('')
        env = {k: v for k, v in os.environ.items() if not k.startswith(('OPENCODE', 'XDG_')) and k != 'AGENT_DO_HOME'}
        for patcher in (patch.object(Path, 'home', return_value=home), patch.dict(os.environ, {**env, 'HOME': str(home)}, clear=True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        return home, binary, plugin, adapter

    def test_opencode_plan(self):
        home, binary, _plugin, _adapter = self.opencode_home()
        self.patch.stop()
        with patch.dict(os.environ, {'SHELL': '/bin/sh', 'PATH': '/usr/bin:/bin'}):
            self.assertEqual(d.locate_runtime('opencode'), str(binary))
            plan = self.plan(runtime='opencode')
            self.assertEqual((plan['model'], plan['level'], plan['isolation']), ('openai/gpt-6-astra', 'high', 'worktree'))
            self.assertEqual(plan['argv'], [str(binary), '--standalone', '--auto', '--prompt', plan['brief']])
            setup, launched = plan['command'].split('; exec ')
            self.assertEqual(shlex.split(launched), plan['argv'])
            exported = {}
            for part in shlex.split(setup.replace('; ', ' ')):
                name, _, value = part.partition('=')
                exported[name] = value.rstrip(';')
            # The TUI takes the effort from the top-level model only, so both carry it.
            self.assertEqual(json.loads(exported['OPENCODE_CONFIG_CONTENT']),
                             {'model': 'openai/gpt-6-astra#high', 'agents': {'build': {'model': 'openai/gpt-6-astra#high'}}})
            self.assertNotIn('OPENCODE_CONFIG_DIR', exported)
            for name in ('OPENCODE_SESSION_ID', 'OPENCODE', 'OPENCODE_CLIENT'):
                self.assertIn(name, plan['clear_env'])
            seen = subprocess.run(['sh', '-c', setup + '; printf %s "$OPENCODE_CONFIG_CONTENT"'], env={'PATH': '/usr/bin:/bin'},
                                  text=True, capture_output=True, check=True)
            self.assertEqual(json.loads(seen.stdout)['model'], 'openai/gpt-6-astra#high')
            self.assertIn('#medium', self.plan(runtime='opencode', level='med')['command'])
            with self.assertRaisesRegex(d.Refused, 'provider/model'):
                self.plan(runtime='opencode', model='gpt-6-astra')
        self.assertEqual(json.loads(d.opencode_config('openai/x')), {'model': 'openai/x'})

    def test_opencode_preflight_refusals(self):
        home, binary, plugin, adapter = self.opencode_home()
        def check(effort='high'):
            return d.opencode_preflight(str(binary), 'openai/gpt-6-astra', effort)
        check()
        for version in ('1.14.3', 'opencode v1.99.0'):
            binary.write_text(f'#!/bin/sh\necho "{version}"\n')
            with self.subTest(version=version), self.assertRaisesRegex(d.Refused, 'OpenCode v2 required'):
                check()
        for body in ('echo nonsense', 'exit 1'):
            binary.write_text(f'#!/bin/sh\n{body}\n')
            with self.subTest(body=body), self.assertRaisesRegex(d.Refused, 'version unavailable'):
                check()
        binary.write_text('#!/bin/sh\necho "opencode v10.0.0"\n')
        check()
        saved = home / '.local/state/opencode/model.json'
        saved.parent.mkdir(parents=True)
        saved.write_text(json.dumps({'variant': {'openai/gpt-6-astra': 'low', 'openai/other': 'max'}}))
        with self.assertRaisesRegex(d.Refused, "remembers effort 'low'"):
            check()
        check('low')
        saved.write_text('{')
        with self.assertRaisesRegex(d.Refused, 'Unreadable OpenCode model preferences'):
            check()
        saved.unlink()
        # OPENCODE_CONFIG_DIR replaces the global directory, and the worker is given the same one.
        other = home / 'elsewhere'
        with patch.dict(os.environ, {'OPENCODE_CONFIG_DIR': str(other)}):
            with self.assertRaisesRegex(d.Refused, 'plugin not installed at .*elsewhere'):
                check()
            (other / 'plugins').mkdir(parents=True)
            (other / 'plugins/agent-do.ts').write_text(plugin.read_text())
            with patch.object(d, 'locate_runtime', return_value=str(binary)):
                self.assertIn(f'export OPENCODE_CONFIG_DIR={other}; ', self.plan(runtime='opencode')['command'])
        adapter.unlink()
        with self.assertRaisesRegex(d.Refused, 'adapter not installed'):
            check()
        plugin.write_text('export default {}\n')
        with self.assertRaisesRegex(d.Refused, 'plugin not installed'):
            check()
        plugin.unlink()
        with self.assertRaisesRegex(d.Refused, 'plugin not installed'):
            check()

    def test_router(self):
        router = runpy.run_path(str(ROOT / 'hooks/claude/agent-do-prompt-router.py'))['manna_lifecycle_command']
        for text, command in [('launch the agents', 'dispatch --ready'), ('dispatch wave', 'dispatch --ready'),
                              ('claim and build mn-abc123', 'dispatch mn-abc123'), ('reap done workers', 'reap --done')]:
            self.assertEqual(router(text), 'agent-do manna ' + command)
        for text in ('Do not launch the agents', 'What does dispatch wave mean?', 'Claim and build mn-abc123\nFirst run: agent-do manna claim mn-abc123'):
            self.assertIsNone(router(text))


class Lifecycle(unittest.TestCase):
    def setUp(self):
        if not shutil.which('tmux'):
            self.fail('tmux is required: this suite must execute the real lifecycle')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "project quote's"
        self.root.mkdir()
        self.home = self.base / 'home'
        self.home.mkdir()
        self.socket = 'manna-test-' + os.urandom(6).hex()
        self.env = d.clean_environment()
        self.env.update(HOME=str(self.home), AGENT_DO_HOME=str(self.home / '.agent-do'),
                        MANNA_SESSION_ID='dispatch-fixture', MANNA_SESSION_TOKEN='dispatch-fixture-secret-token-32-chars',
                        AGENT_DO_AI='0', AGENT_DO_HOOK_AI='off', AGENT_DO_PYTHON=sys.executable)
        self.binary = d.core_binary()
        self.git('init', '-q')
        self.git('config', 'user.name', 'Dispatch Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.git('config', 'core.hooksPath', str(self.base / 'no-hooks'))
        self.core('init')
        self.item = self.core('create', 'Native worker fixture')['issue']['id']
        (self.root / '.gitignore').write_text('.dev/\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'Fixture initial')
        (self.root / '.zpc').mkdir()
        self.bin = self.home / '.local/bin'
        self.bin.mkdir(parents=True)
        # The native process writes only fixture identity names and stays alive.
        self.capture = self.base / 'runtime.json'
        stub = self.bin / 'codex'
        stub.write_text('#!' + sys.executable + '\nimport json, os, sys, time\nfrom pathlib import Path\n'
                        'Path(' + repr(str(self.capture)) + ').write_text(json.dumps({"argv":sys.argv, "cwd":os.getcwd(), "env": {k:v for k,v in os.environ.items() if k.startswith(("MANNA_", "CODEX_", "CLAUDE", "ANTIGRAVITY_", "OPENCODE", "AGENT_DO_COORD_", "DIRENV_"))}}))\ntime.sleep(120)\n')
        stub.chmod(0o755)
        shell = self.base / 'login-shell'
        shell.write_text('#!/bin/sh\nprintf "%s" ' + shlex.quote(str(self.bin) + ':' + self.env['PATH']) + '\n')
        shell.chmod(0o755)
        self.env['SHELL'] = str(shell)
        self.addCleanup(self.cleanup_socket, self.socket)

    @staticmethod
    def cleanup_socket(socket):
        subprocess.run(['tmux', '-L', socket, 'kill-server'], capture_output=True)
        (Path(f'/tmp/tmux-{os.getuid()}') / socket).unlink(missing_ok=True)

    def call(self, argv, code=0, cwd=None, env=None):
        result = subprocess.run([str(a) for a in argv], cwd=cwd or self.root, env=env or self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, code, f'{argv}: {result.stdout}\n{result.stderr}')
        return result.stdout

    def git(self, *args):
        return self.call(['git', *args]).strip()

    def core(self, *args):
        text = self.call([self.binary, *args, *(['--json'] if args[0] not in {'init', 'claim', 'done'} else [])])
        return json.loads(text) if text.startswith('{') else text

    def cli(self, *args, code=0, cwd=None, env=None):
        return json.loads(self.call([ROOT / 'tools/agent-manna/agent-manna', *args, '--socket', self.socket, '--json'], code=code, cwd=cwd, env=env))

    def test_real_lifecycle(self):
        # Existing server has stale identity as well as the launcher environment.
        self.call(['tmux', '-L', self.socket, '-f', '/dev/null', 'new-session', '-d', '-s', 'fixture-anchor', 'sleep 120'], env={**self.env, 'SHELL': '/bin/sh'})
        for key in ('ANTIGRAVITY_CONVERSATION_ID', 'CLAUDE_SESSION_ID', 'CODEX_THREAD_ID', 'MANNA_SESSION_TOKEN', 'CODEX_STALE_SERVER_ONLY'):
            self.call(['tmux', '-L', self.socket, 'set-environment', '-g', key, 'fixture-leak'])
        launch_env = {**self.env, 'ANTIGRAVITY_CONVERSATION_ID': 'fixture-leak', 'CLAUDE_SESSION_ID': 'fixture-leak', 'CODEX_THREAD_ID': 'fixture-leak'}
        # Keep the deliberate Manna pin only for reading the fixture board.
        nested = self.root / 'nested'
        nested.mkdir()
        plan = self.cli('dispatch', self.item, '--plan-only', cwd=nested, env=launch_env)
        self.assertEqual(plan['board_root'], str(self.root))
        self.assertFalse((self.root / '.dev/worktrees').exists())
        result = self.cli('dispatch', self.item, cwd=nested, env=launch_env)
        receipt = result['launched'][0]
        self.assertEqual(receipt['parent_lead'], 'fixture-leak')
        self.assertEqual(self.call(['tmux', '-L', self.socket, 'show-options', '-qv', '-t',
                                   receipt['session_name'], '@holy_parent_lead_v1']).strip(), 'fixture-leak')
        updated = self.call(['tmux', '-L', self.socket, 'show-options', '-qv', '-t',
                            receipt['session_name'], '@holy_parent_lead_updated_at_v1'])
        self.assertLess(abs(int(updated) - int(time.time() * 1000)), 10000)
        bound = json.loads(self.call([sys.executable, ROOT / 'tools/agent-coord', 'lead', 'directory', '--json']))
        self.assertEqual(bound['work'][self.item]['appointment_source'], 'dispatched_by')
        self.assertEqual(bound['work'][self.item]['routing_principal']['session'], 'dispatch-fixture')
        wt = Path(receipt['working_directory'])
        self.assertTrue(wt.is_dir())
        self.assertTrue((wt / '.zpc').is_symlink())
        self.assertEqual((wt / '.zpc').resolve(), self.root / '.zpc')
        self.assertTrue(receipt['session_name'].startswith('manna-worker-' + self.item + '-'))
        deadline = time.monotonic() + 5
        while not self.capture.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertTrue(self.capture.exists(), 'native stub must run')
        captured = json.loads(self.capture.read_text())
        self.assertEqual(captured['env'], {})
        self.assertEqual(captured['cwd'], str(wt))
        self.assertEqual(self.core('show', self.item)['issue']['status'], 'open')
        self.assertIn('live tmux worker', self.cli('dispatch', self.item, code=2)['error'])
        self.assertIn('unfinished', self.cli('reap', self.item, code=2)['refused'][0]['reason'])
        self.core('claim', self.item)
        self.assertIn('unfinished', self.cli('reap', self.item, code=2)['refused'][0]['reason'])
        # Real completion requires a trailer commit on the canonical branch.
        self.git('commit', '--allow-empty', '-qm', 'Fixture done\n\nManna: ' + self.item)
        self.core('done', self.item)
        (wt / 'dirty.txt').write_text('Keep me')
        self.assertIn('Dirty worktree', self.cli('reap', self.item, code=2)['refused'][0]['reason'])
        self.call(['git', 'add', 'dirty.txt'], cwd=wt)
        self.call(['git', 'commit', '-qm', 'Unmerged fixture work'], cwd=wt)
        self.assertIn('unmerged', self.cli('reap', self.item, code=2)['refused'][0]['reason'])
        self.git('merge', '--no-edit', 'manna/' + self.item)
        extra = self.socket + '-extra'
        self.addCleanup(self.cleanup_socket, extra)
        self.call(['tmux', '-L', extra, '-f', '/dev/null', 'new-session', '-d', '-s',
                   'manna-worker-' + self.item + '-extra', '-c', str(wt), 'sleep 120'],
                  env={**self.env, 'SHELL': '/bin/sh'})
        reaped = self.cli('reap', '--done')
        self.assertEqual([r['id'] for r in reaped['reaped']], [self.item])
        self.assertFalse(wt.exists())
        self.assertEqual(len(reaped['reaped'][0]['sessions']), 2)
        self.call(['git', 'show-ref', '--verify', '--quiet', 'refs/heads/manna/' + self.item], code=1)
        remaining = self.call(['tmux', '-L', self.socket, 'list-sessions', '-F', '#{session_name}'])
        self.assertNotIn(receipt['session_name'], remaining)

    def test_orphan_branch_reap_requires_merge(self):
        self.core('claim', self.item)
        self.git('commit', '--allow-empty', '-qm', 'Fixture done\n\nManna: ' + self.item)
        self.core('done', self.item)
        parent = self.git('rev-parse', 'HEAD')
        tree = self.git('rev-parse', 'HEAD^{tree}')
        commit = self.git('commit-tree', tree, '-p', parent, '-m', 'Orphan branch fixture')
        self.git('branch', 'manna/' + self.item, commit)
        self.assertIn('unmerged branch', self.cli('reap', self.item, code=2)['refused'][0]['reason'])
        self.git('merge', '--ff-only', 'manna/' + self.item)
        self.assertEqual(self.cli('reap', self.item)['reaped'][0]['id'], self.item)
        self.call(['git', 'show-ref', '--verify', '--quiet', 'refs/heads/manna/' + self.item], code=1)

    def test_new_runtime_workers_through_real_tmux(self):
        """Real dispatcher and terminal lifecycle, with local non-model executables."""
        self.call(['tmux', '-L', self.socket, '-f', '/dev/null', 'new-session', '-d', '-s',
                   'fixture-anchor', '-c', str(self.home), 'sleep 120'], env={**self.env, 'SHELL': '/bin/sh'})
        for variable in ('DROID_SESSION_ID', 'FACTORY_SESSION_ID', 'CURSOR_SESSION_ID',
                         'AMP_THREAD_ID', 'AMP_CURRENT_THREAD_ID'):
            self.call(['tmux', '-L', self.socket, 'set-environment', '-g', variable, 'fixture-parent'])
        chats = self.base / 'created-chats'
        for runtime, name in [('droid', 'droid'), ('cursor', 'cursor-agent'), ('amp', 'amp')]:
            capture = self.base / (runtime + '.json')
            stub = self.bin / name
            stub.write_text('#!' + sys.executable + '\n' + '''import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
if args == ['--version']:
    print('2026-12-19'); sys.exit(0)
if args == ['status', '--format', 'json']:
    print(json.dumps({'isAuthenticated': True})); sys.exit(0)
if args == ['account', 'list', '--json']:
    print(json.dumps({'accounts': [{'userID': 'fixture'}]})); sys.exit(0)
if args == ['create-chat']:
    with open(CHATS, 'a') as handle: handle.write('created\\n')
    print('12345678-abcd-4abc-8def-123456789abc'); sys.exit(0)
stdin = sys.stdin.read() if RUNTIME == 'amp' else None
settings = json.loads(Path(args[args.index('--settings') + 1]).read_text()) if '--settings' in args else None
env = {key: value for key, value in os.environ.items() if key.startswith(
    ('MANNA_', 'CODEX_', 'CLAUDE', 'DROID_SESSION_', 'FACTORY_SESSION_', 'CURSOR_SESSION_',
     'AMP_THREAD_', 'AMP_CURRENT_THREAD_', 'AGENT_DO_COORD_'))}
Path(CAPTURE).write_text(json.dumps({'argv': args, 'stdin': stdin, 'tty': os.isatty(1),
                                  'env': env, 'settings': settings}))
time.sleep(120)
'''.replace('CHATS', repr(str(chats))).replace('RUNTIME', repr(runtime)).replace('CAPTURE', repr(str(capture))))
            stub.chmod(0o755)
            plan = self.cli('dispatch', self.item, '--runtime', runtime, '--isolation', 'checkout', '--plan-only')
            self.assertFalse(capture.exists())
            if runtime != 'amp':
                self.assertFalse(chats.exists())
            receipt = self.cli('dispatch', self.item, '--runtime', runtime, '--isolation', 'checkout')['launched'][0]
            deadline = time.monotonic() + 5
            while not capture.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(capture.exists(), runtime + ' fixture must execute in tmux')
            captured = json.loads(capture.read_text())
            self.assertTrue(captured['tty'])
            if runtime == 'droid':
                self.assertEqual(set(captured['env']), {'DROID_SESSION_ID'})
                self.assertEqual(captured['settings'], {'model': 'claude-opus-5-5', 'reasoningEffort': 'high'})
                self.assertRegex(captured['env']['DROID_SESSION_ID'], r'^[0-9a-f-]{36}$')
            elif runtime == 'cursor':
                self.assertEqual(captured['env'], {'CURSOR_SESSION_ID': '12345678-abcd-4abc-8def-123456789abc'})
                self.assertEqual(captured['argv'][:2], ['--resume', captured['env']['CURSOR_SESSION_ID']])
                self.assertEqual(chats.read_text(), 'created\n')
            else:
                self.assertEqual(captured['env'], {})
                self.assertEqual(captured['stdin'], plan['items'][0]['brief'] + '\n')
                self.assertNotIn('--execute', captured['argv'])
            self.call(['tmux', '-L', self.socket, 'kill-session', '-t', '=' + receipt['session_name']])

    def test_session_options_without_parent_and_with_override(self):
        self.call(['tmux', '-L', self.socket, '-f', '/dev/null', 'new-session', '-d', '-s',
                   'fixture-anchor', 'sleep 120'], env={**self.env, 'SHELL': '/bin/sh'})
        row = next(row for row in self.core('state')['all'] if row['id'] == self.item)
        with patch.dict(os.environ, self.env, clear=True), patch.object(d, 'locate_runtime', return_value=str(self.bin / 'codex')):
            for token in (None, '--explicit-parent'):
                plan = d.launch_plan(self.root, row, self.core('show', self.item), options(parent_lead=token))
                identity = self.core('identity')
                principal = {key: identity[key] for key in ('session', 'proof')} if token else None
                receipt = d.dispatch_one(self.root, plan, self.socket, caller_principal=principal)
                self.assertEqual(receipt['parent_lead'], token)
                value = self.call(['tmux', '-L', self.socket, 'show-options', '-qv', '-t',
                                   receipt['session_name'], '@holy_parent_lead_v1']).strip()
                self.assertEqual(value, token or '')
                self.call(['tmux', '-L', self.socket, 'kill-session', '-t', '=' + receipt['session_name']])

    def test_failed_parent_stamp_rolls_back_worker(self):
        self.call(['tmux', '-L', self.socket, '-f', '/dev/null', 'new-session', '-d', '-s',
                   'fixture-anchor', 'sleep 120'], env={**self.env, 'SHELL': '/bin/sh'})
        row = next(row for row in self.core('state')['all'] if row['id'] == self.item)
        with patch.dict(os.environ, self.env, clear=True), patch.object(d, 'locate_runtime', return_value=str(self.bin / 'codex')):
            plan = d.launch_plan(self.root, row, self.core('show', self.item), options(parent_lead='ses_parent'))
            real_run = d.run
            def refuse_stamp(argv, **kwargs):
                if 'set-option' in argv:
                    raise d.Refused('fixture parent stamp failure')
                return real_run(argv, **kwargs)
            with patch.object(d, 'run', side_effect=refuse_stamp):
                with self.assertRaisesRegex(d.Refused, 'parent stamp failure'):
                    d.dispatch_one(self.root, plan, self.socket)
        self.assertFalse(Path(plan['working_directory']).exists())
        sessions = self.call(['tmux', '-L', self.socket, 'list-sessions', '-F', '#{session_name}'])
        self.assertEqual(sessions.strip(), 'fixture-anchor')

    def test_copy_options_only_on_holy_socket(self):
        # Isolate named holy/default sockets from the user's running servers.
        self.env.update(TMUX_TMPDIR=str(self.base), SHELL='/bin/sh')
        row = next(row for row in self.core('state')['all'] if row['id'] == self.item)
        with patch.dict(os.environ, self.env, clear=True), patch.object(d, 'locate_runtime', return_value=str(self.bin / 'codex')):
            # Production clears TMUX* identity; retain only this fixture's socket directory.
            worker_env = {**d.clean_environment(), 'TMUX_TMPDIR': str(self.base)}
            clean_env = patch.object(d, 'clean_environment', return_value=worker_env)
            clean_env.start()
            self.addCleanup(clean_env.stop)
            plan = d.launch_plan(self.root, row, self.core('show', self.item), options())
            for target in ('holy', str(self.base / 'holy'), None, self.socket):
                with self.subTest(target=target):
                    prefix = d.tmux_prefix(target)
                    self.call([*prefix, '-f', '/dev/null', 'new-session', '-d', '-s',
                               'fixture-anchor', '-c', self.home, 'sleep 120'])
                    try:
                        options_to_check = ('mouse', 'allow-passthrough', 'set-clipboard')
                        for option in options_to_check:
                            self.call([*prefix, 'set-option', '-g', option, 'off'])
                        receipt = d.dispatch_one(self.root, plan, target)
                        expected = 'on' if target in ('holy', str(self.base / 'holy')) else 'off'
                        for option in options_to_check:
                            self.assertEqual(self.call([*prefix, 'show-options', '-gv', option]).strip(), expected)
                        self.call([*prefix, 'kill-session', '-t', '=' + receipt['session_name']])
                    finally:
                        self.call([*prefix, 'kill-server'])

    def test_failed_spawn_rollback_and_leftover_guards(self):
        state = self.core('state')
        row = next(row for row in state['all'] if row['id'] == self.item)
        with patch.object(d, 'locate_runtime', return_value=str(self.bin / 'codex')):
            plan = d.launch_plan(self.root, row, self.core('show', self.item), options())
        real_run = d.run
        def fail_spawn(argv, **kwargs):
            if 'new-session' in argv:
                raise d.Refused('fixture spawn failure')
            return real_run(argv, **kwargs)
        with patch.object(d, 'run', side_effect=fail_spawn):
            with self.assertRaisesRegex(d.Refused, 'fixture spawn failure'):
                d.dispatch_one(self.root, plan, self.socket)
        wt = Path(plan['working_directory'])
        self.assertFalse(wt.exists())
        self.call(['git', 'show-ref', '--verify', '--quiet', 'refs/heads/manna/' + self.item], code=1)
        # A pre-existing clean branch is retained on rollback.
        self.git('branch', plan['branch'])
        with patch.object(d, 'run', side_effect=fail_spawn):
            with self.assertRaises(d.Refused):
                d.dispatch_one(self.root, plan, self.socket)
        self.call(['git', 'show-ref', '--verify', '--quiet', 'refs/heads/manna/' + self.item])
        self.assertFalse(wt.exists())
        d.prepare_worktree(self.root, plan)
        (wt / 'uncommitted').write_text('must survive')
        with self.assertRaisesRegex(d.Refused, 'Dirty worktree'):
            d.prepare_worktree(self.root, plan)
        self.assertTrue((wt / 'uncommitted').exists())


class Boundary(unittest.TestCase):
    def test_no_terminal_product_coupling(self):
        paths = subprocess.check_output(['git', '-C', str(ROOT), 'ls-files', '--cached', '--others', '--exclude-standard', '-z', '--', 'tools', 'hooks', 'lib']).decode().split('\0')
        # Lead ruling drp-ed24dbccf4ee: signed GUI operator verification is
        # intentionally host-specific. mn-f2b1d4 adds exactly two session options
        # for the sealed cross-product parentage wire contract.
        signed_gui_authority = 'tools/agent-manna/src/host.rs'
        product_names = ('holy-ghostty', 'Holy Ghostty')
        found = []
        for name in paths:
            path = ROOT / name
            if name and path.is_file():
                text = path.read_text(errors='replace')
                for number, line in enumerate(text.splitlines(), 1):
                    if name == 'tools/agent-manna/dispatch.py':
                        line = line.replace('@holy_parent_lead_v1', '').replace('@holy_parent_lead_updated_at_v1', '')
                    if '@holy_' in line or (name != signed_gui_authority and any(needle in line for needle in product_names)):
                        found.append(f'{name}:{number}')
        self.assertEqual(found, [], 'Prohibited existing product coupling: ' + ', '.join(found))


if __name__ == '__main__':
    unittest.main(verbosity=2)
