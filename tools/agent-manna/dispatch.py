#!/usr/bin/env python3
"""Stateless native worker launch and conservative cleanup from canonical Manna."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import stat
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools/agent-manna/serve'))
import steward  # noqa: E402

REGISTRY = json.loads((ROOT / 'lib/runtimes.json').read_text())
if REGISTRY['contract'] != 'agent-do-runtimes/1':
    raise ValueError('Unsupported runtime registry')
PREFIXES = tuple(REGISTRY['clear_prefixes'])
RUNTIMES = tuple(REGISTRY['runtimes'])
# First line of the plugin install.sh writes (OPENCODE_PLUGIN_STAMP there).
OPENCODE_PLUGIN_STAMP = '// agent-do-opencode-plugin '
PARENT_LEAD_PATTERN = r'[A-Za-z0-9._:-]{1,128}'
NATIVE_SESSION_NAMES = ('ANTIGRAVITY_CONVERSATION_ID', *(row[0] for row in REGISTRY['identity_variables']))
ANTIGRAVITY_SESSION_SETTINGS = '{"agentMode":"","enableTerminalSandbox":false,"altScreenMode":"always","copyOnSelect":true}'



class Refused(Exception):
    pass


def run(argv, *, cwd=None, env=None, check=True, timeout=None):
    try:
        result = subprocess.run([str(x) for x in argv], cwd=cwd, env=env,
                                text=True, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise Refused(f"{Path(argv[0]).name} readiness command timed out; check connectivity and authentication") from exc
    if check and result.returncode:
        raise Refused(f"{shlex.join([str(x) for x in argv[:4]])}: {result.stderr.strip() or result.stdout.strip()}")
    return result


def core_binary():
    for path in (ROOT / 'tools/agent-manna/target/release/manna-core',
                 ROOT / 'tools/agent-manna/target/debug/manna-core'):
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    found = shutil.which('manna-core')
    if not found:
        raise Refused('manna-core executable not found')
    return found


def checkout_root():
    # Core intentionally treats ordinary subdirectories as independent board
    # locations. Dispatch is a Git worker operation, so enter the checkout first;
    # core state then owns canonical linked-worktree board resolution.
    return Path(run(['git', 'rev-parse', '--show-toplevel']).stdout.strip()).resolve()


def core(binary, *args, cwd=None):
    value = json.loads(run([binary, *args, '--json'], cwd=cwd).stdout)
    if value.get('success') is False:
        raise Refused(value.get('error', 'Manna read refused'))
    return value


def validate_id(item_id):
    if not re.fullmatch(r'mn-[0-9a-f]{6}', item_id):
        raise Refused(f'Invalid item id: {item_id}')
    return item_id


def clear_names(env):
    contract = json.loads((ROOT / 'lib/launch-identity.json').read_text())
    if contract.get('contract') != 'launch-identity/2':
        raise Refused('Unsupported launch identity contract')
    return sorted({row['name'] for row in contract['clear']} |
                  {key for key in env if key.startswith(PREFIXES)})


def clean_environment():
    env = dict(os.environ)
    for name in clear_names(env):
        env.pop(name, None)
    return env


def caller_tmux_socket(environ=None) -> str | None:
    """Capture the caller's existing server before cleaning worker identity."""
    env = os.environ if environ is None else environ
    candidate = env.get('TMUX', '').split(',', 1)[0].strip()
    if candidate:
        try:
            if stat.S_ISSOCK(Path(candidate).stat().st_mode):
                return candidate
        except OSError:
            pass
    return None


def caller_lead(binary, root, override=None):
    """Capture process identity before any worker environment is cleaned, across repos."""
    if override is not None and not re.fullmatch(PARENT_LEAD_PATTERN, override):
        raise Refused('Invalid --parent-lead: expected 1-128 letters, digits, dots, underscores, colons or hyphens')
    try:
        result = run([binary, 'identity', '--json'], cwd=root, env=os.environ, check=False)
        answer = json.loads(result.stdout)
        if (result.returncode or answer.get('success') is False or answer.get('operator')
                or (answer.get('resolution') or {}).get('source') not in {'explicit', 'host', 'environment'}):
            return override, None
        # manna-identity/1 calls this field session, not session_id.
        principal = {key: answer.get(key) for key in ('session', 'proof')}
        if not all(isinstance(value, str) and value for value in principal.values()):
            return override, None
        token = override or next((os.environ[name] for name in NATIVE_SESSION_NAMES
                                  if os.environ.get(name) and re.fullmatch(PARENT_LEAD_PATTERN, os.environ[name])),
                                 principal['session'])
        if not re.fullmatch(PARENT_LEAD_PATTERN, token):
            return None, None
        return token, principal
    except (OSError, ValueError, TypeError, AttributeError):
        return override, None


def locate_runtime(runtime):
    names = REGISTRY['runtimes'][runtime]['executables']
    env = clean_environment()
    # Login configuration supplies the normal user PATH, without caller identity.
    shell = env.get('SHELL', '/bin/sh')
    result = run([shell, '-lc', 'printf "%s" "$PATH"'], env=env, check=False)
    paths = result.stdout.strip().split(os.pathsep) if result.returncode == 0 else []
    home = Path.home()
    versions = sorted((home / '.nvm/versions/node').glob('v*/bin'),
                      key=lambda p: tuple(int(n) for n in re.findall(r'\d+', p.parent.name)), reverse=True)
    paths += [str(p) for p in versions] + [str(Path(p).expanduser()) for p in REGISTRY['extra_search_dirs']]
    for name in names:
        for directory in paths:
            candidate = Path(directory) / name
            if not directory or not candidate.is_file() or not os.access(candidate, os.X_OK):
                continue
            if name == 'agent':
                # A generic executable name is not sufficient vendor evidence.
                result = run([candidate, '--help'], env=env, check=False, timeout=20)
                if result.returncode or not re.search(r'Cursor(?:\s+AI)?\s+Agent', result.stdout + result.stderr, re.I):
                    continue
            return str(candidate.absolute())
    raise Refused(f"Runtime executable {' or '.join(names)} not found in clean login PATH or supported locations")


def verify_handoff(root, issue):
    prompt, digest = issue.get('prompt'), issue.get('handoff_digest')
    if not prompt or not digest:
        raise Refused(f"{issue['id']}: attached, sealed dispatch work order required")
    path = (root / prompt).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise Refused(f"{issue['id']}: missing or escaped handoff {prompt}")
    text = path.read_bytes().decode('utf-8')
    if not text.startswith('---\n') or '\n---\n' not in text[4:]:
        raise Refused(f"{issue['id']}: malformed handoff")
    front, body = text[4:].split('\n---\n', 1)
    lines = front.splitlines()
    if sum(line.startswith('binding:') for line in lines) != 1:
        raise Refused(f"{issue['id']}: unsealed handoff")
    metadata = yaml.safe_load(front)
    material = '---\n' + '\n'.join("binding: ''" if line.startswith('binding:') else line for line in lines) + '\n---\n' + body
    actual = 'sha256:' + hashlib.sha256(material.encode()).hexdigest()
    if not isinstance(metadata, dict) or metadata.get('manna') != issue['id'] or metadata.get('binding') != digest or actual != digest:
        raise Refused(f"{issue['id']}: handoff binding changed or unsealed")


def antigravity_preflight(root):
    home = Path.home()
    agent_home = Path(os.environ.get('AGENT_DO_HOME', home / '.agent-do'))
    result = run([sys.executable, ROOT / 'hooks/antigravity/agent-do-antigravity-register.py',
                  'status', '--command', agent_home / 'hooks/antigravity/agent-do-antigravity-hook.py',
                  '--project', root, '--json'], check=False)
    try:
        report = json.loads(result.stdout)
    except ValueError as exc:
        raise Refused(f'Antigravity readiness unavailable: {result.stderr or result.stdout}') from exc
    if result.returncode or not report.get('registration', {}).get('ok') or not report.get('ready'):
        raise Refused('Antigravity not ready: ' + json.dumps(report))
    roots = [home / '.gemini/config', home / '.gemini/antigravity-cli/builtin/plugins']
    roots += [parent / folder for parent in (root, *root.parents)
              for folder in ('.agents', '.agent', '_agents', '_agent')]
    seen = set()
    def inspect(directory, ancestors=frozenset()):
        if not directory.exists() and not directory.is_symlink():
            return
        resolved = directory.resolve()
        if resolved in ancestors:
            raise Refused(f'Unreadable MCP config tree: symlink cycle at {directory}')
        if resolved in seen:
            return
        seen.add(resolved)
        try:
            for child in directory.iterdir():
                if child.name == 'mcp_config.json':
                    raw = child.read_text(encoding='utf-8').strip()
                    config = json.loads(raw) if raw else {}
                    if not isinstance(config, dict):
                        raise ValueError('mcp_config.json must be an object')
                    servers = config.get('mcpServers', {})
                    if not isinstance(servers, dict):
                        raise ValueError('mcpServers must be an object')
                    for name, server in servers.items():
                        if not isinstance(server, dict) or server.get('disabled') is not True:
                            raise Refused(f'Enabled MCP server {name} in {child}')
                elif child.is_dir():
                    inspect(child, ancestors | {resolved})
                elif child.is_symlink() and not child.exists():
                    raise Refused(f'Unreadable MCP config tree: {child}')
        except (OSError, ValueError, AttributeError) as exc:
            raise Refused(f'Unreadable MCP config under {directory}: {exc}') from exc
    for directory in roots:
        inspect(directory)


def opencode_preflight(executable, model, effort):
    """Refuse a worker that would start without agent-do, or at another effort than the plan says."""
    result = run([executable, '--version'], env=clean_environment(), check=False)
    version = re.search(r'(\d+)\.\d+\.\d+', result.stdout)
    if result.returncode or not version:
        raise Refused(f'OpenCode version unavailable from {executable}: {(result.stderr or result.stdout).strip()}')
    if int(version[1]) < 2:
        raise Refused(f'OpenCode {version[0]} at {executable}: OpenCode v2 required (2.0.0 or later)')
    home = Path.home()
    config = os.environ.get('OPENCODE_CONFIG_DIR') or Path(os.environ.get('XDG_CONFIG_HOME') or home / '.config') / 'opencode'
    plugin = Path(config) / 'plugins/agent-do.ts'
    adapter = Path(os.environ.get('AGENT_DO_HOME') or home / '.agent-do') / 'hooks/opencode/agent-do-opencode-hook.py'
    if not plugin.is_file() or not plugin.read_text(encoding='utf-8').startswith(OPENCODE_PLUGIN_STAMP):
        raise Refused(f'agent-do OpenCode plugin not installed at {plugin}; run ./install.sh --opencode-only')
    if not adapter.is_file():
        raise Refused(f'agent-do OpenCode adapter not installed at {adapter}; run ./install.sh --opencode-only')
    # OpenCode remembers the last effort picked for a model and prefers it to any config.
    saved = Path(os.environ.get('XDG_STATE_HOME') or home / '.local/state') / 'opencode/model.json'
    try:
        remembered = json.loads(saved.read_text(encoding='utf-8')).get('variant', {}).get(model) if saved.is_file() else None
    except (OSError, ValueError, AttributeError) as exc:
        raise Refused(f'Unreadable OpenCode model preferences {saved}: {exc}') from exc
    if remembered is not None and remembered != effort:
        raise Refused(f"OpenCode remembers effort '{remembered}' for {model} and would run it instead of '{effort}'; "
                      f"pass the matching --level, or pick '{effort}' for that model in OpenCode")


def opencode_config(model, effort=None):
    """The model and effort as OpenCode reads them: the variant counts only on the top-level model in its TUI."""
    if '/' not in model:
        raise Refused(f"OpenCode models are named provider/model, not '{model}'")
    if not effort:
        return json.dumps({'model': model})
    chosen = f'{model}#{effort}'
    return json.dumps({'model': chosen, 'agents': {'build': {'model': chosen}}})


def startup_brief(root, issue, plan):
    item_id = issue['id']
    brief = f'''Claim and build {item_id} in {root}.
Worker profile: {plan['runtime']}, intelligence level {plan['level']}, model {plan['model']}.
First run: agent-do manna claim {item_id}
If the claim fails or another worker owns the item, stop and report the refusal. Never steal a claim.
Then read and verify the sealed handoff {issue['prompt']} from canonical board root {root}; expected binding {issue['handoff_digest']}. Verify against canonical Manna state and stop if missing, changed or unsealed.
'''
    if plan['isolation'] == 'worktree':
        brief += f"Do all edits, tests and commits in {plan['working_directory']} on branch {plan['branch']}. Never switch branches or edit the canonical board root directly. Read the sealed handoff from the canonical root; Manna commands resolve there automatically.\n"
    brief += f'''Read the nearest AGENTS.md and establish agent-do coord focus before editing.
Ask mid-build rulings through agent-do coord work ask {item_id} --operation <op> --note <text>.
Follow stack ownership: read seam lines first, edit canonical owners and callers directly, and delete replaced paths instead of adding shims, wrappers or fallbacks.
Execute focused verification suites and distinguish executed tests from compiled tests. Never launch or install desktop apps. Never push or open pull requests.
Commit verified changes with trailer Manna: {item_id}. Once verified, close with agent-do manna done {item_id}, or use agent-do manna submit {item_id} when managed and follow its acceptance gates.
'''
    if plan['kind'] == 'track':
        brief += 'Work the whole track: inspect children, claim and build each eligible child in dependency order, verify and commit each child, and repeat until all children are done. Do not bypass blockers. Close the track only after every child is complete.\n'
    return brief


def launch_plan(root, row, shown, args):
    issue = shown['issue']
    item_id = validate_id(issue['id'])
    kind = issue.get('type', row.get('kind', 'item'))
    if kind == 'dream':
        raise Refused('Dreams cannot be dispatched. Convert the dream to an item first.')
    if kind not in {'item', 'track'}:
        raise Refused(f'{item_id}: unsupported kind {kind}')
    if issue.get('status') != 'open' or issue.get('claimed_by') or row.get('claimant'):
        raise Refused(f'{item_id}: item must be open and unclaimed')
    if row.get('effective') != 'ready':
        raise Refused(f'{item_id}: item is not ready')
    verify_handoff(root, issue)
    profile = shown.get('dispatch_resolved') or {}
    if args.runtime and args.runtime != profile.get('runtime'):
        profile = {}
    runtime = args.runtime or profile.get('runtime') or 'codex'
    if runtime not in RUNTIMES:
        raise Refused(f'Unsupported runtime: {runtime}')
    model = args.model if args.model is not None else profile.get('model')
    if not model:
        model = {'codex': 'gpt-6-astra', 'claude': 'fable', 'antigravity': '', 'opencode': 'openai/gpt-6-astra',
                 'droid': 'claude-opus-5-5', 'cursor': 'gpt-5', 'amp': 'openai/gpt-6-astra'}[runtime]
    level = args.level or profile.get('level') or ('high' if runtime in {'antigravity', 'opencode', 'droid', 'cursor', 'amp'} else 'max')
    if level not in {'low', 'med', 'high', 'xhigh', 'max'}:
        raise Refused(f'Unsupported level: {level}')
    if runtime == 'antigravity' and level == 'max':
        level = 'xhigh'
    effort = 'medium' if level == 'med' else level
    isolation = args.isolation or ('checkout' if kind == 'track' else profile.get('isolation') or 'worktree')
    if isolation not in {'checkout', 'worktree'}:
        raise Refused(f'Unsupported isolation: {isolation}')
    executable = locate_runtime(runtime)
    if runtime == 'antigravity':
        antigravity_preflight(root)
    elif runtime == 'opencode':
        opencode_preflight(executable, model, effort)
    plan = dict(id=item_id, kind=kind, title=issue['title'], prompt=issue['prompt'],
                handoff_digest=issue['handoff_digest'], runtime=runtime, model=model, level=level,
                effort=effort, isolation=isolation, executable=executable,
                working_directory=str(root / '.dev/worktrees' / f'manna-{item_id}' if isolation == 'worktree' else root),
                branch=f'manna/{item_id}' if isolation == 'worktree' else None,
                parent_lead=getattr(args, 'parent_lead', None),
                clear_env=clear_names(os.environ))
    brief = startup_brief(root, issue, plan)
    argv = [executable]
    if runtime == 'codex':
        argv += ['--model', model, '-c', f'model_reasoning_effort="{effort}"', '--config',
                 'check_for_update_on_startup=false', '--no-daemon', '--', brief]
    elif runtime == 'claude':
        argv += ['--model', model, '--effort', effort, '--', brief]
    elif runtime == 'opencode':
        argv += ['--standalone', '--auto', '--prompt', brief]
    elif runtime == 'droid':
        plan['worker_session'] = '<worker-session-id>'
        plan['settings_path'] = str(Path(plan['working_directory']) / '.dev/manna-runtime-settings/<worker-session-id>.json')
        plan['settings'] = {'model': model, 'reasoningEffort': effort}
        argv += ['--settings', plan['settings_path'], '--auto', 'high', brief]
    elif runtime == 'cursor':
        plan['worker_session'] = '<cursor-chat-id>'
        argv += ['--resume', plan['worker_session'], '--force', '--trust', '--approve-mcps']
        argv += (['--model', model] if model else []) + [brief]
    elif runtime == 'amp':
        argv += ['--no-ide', '--no-remote-control-terminal']
        argv += (['--model', model] if '/' in model else ['--mode', model]) if model else []
        argv += ['--effort', effort] if effort in {'low', 'medium', 'high', 'xhigh', 'max'} else []
        plan['stdin'] = brief
    else:
        argv += (['--model', model] if model else []) + ['--effort', effort, '--prompt-interactive', brief]
    plan.update(argv=argv, brief=brief)
    plan['command'] = worker_command(plan)
    return plan


def worker_command(plan):
    runtime = plan['runtime']
    prefix = shlex.quote(str(Path(plan['executable']).parent)) + ':'
    if runtime == 'antigravity':
        prefix += shlex.quote(str(Path.home() / '.local/bin')) + ':'
    command = 'export PATH=' + prefix + '"$PATH"; '
    if runtime == 'antigravity':
        command += 'unset SSH_CLIENT SSH_CONNECTION SSH_TTY; '
    elif runtime == 'opencode':
        if os.environ.get('OPENCODE_CONFIG_DIR'):
            command += 'export OPENCODE_CONFIG_DIR=' + shlex.quote(os.environ['OPENCODE_CONFIG_DIR']) + '; '
        command += 'export OPENCODE_CONFIG_CONTENT=' + shlex.quote(opencode_config(plan['model'], plan['effort'])) + '; '
    elif runtime in {'droid', 'cursor'}:
        variable = 'DROID_SESSION_ID' if runtime == 'droid' else 'CURSOR_SESSION_ID'
        command += f"export {variable}=" + shlex.quote(plan['worker_session']) + '; '
    if runtime == 'amp':
        if os.environ.get('AMP_SETTINGS_FILE'):
            command += 'export AMP_SETTINGS_FILE=' + shlex.quote(os.environ['AMP_SETTINGS_FILE']) + '; '
        # Amp reads a piped initial message in interactive mode when stdout is
        # still the tmux terminal. Redirecting stdout would enable execute mode.
        command += "printf '%s\\n' " + shlex.quote(plan['stdin']) + ' | '
    exec_argv = plan['argv']
    if runtime == 'antigravity':
        exec_argv = [exec_argv[0], '--settings', ANTIGRAVITY_SESSION_SETTINGS, *exec_argv[1:]]
    return command + 'exec ' + shlex.join(exec_argv)


def cursor_preflight(executable):
    refusal = 'Cursor is offline or unauthenticated; run cursor-agent login before dispatch'
    try:
        result = run([executable, 'status', '--format', 'json'], env=clean_environment(), check=False, timeout=20)
    except Refused as exc:
        raise Refused(refusal) from exc
    try:
        authenticated = json.loads(result.stdout).get('isAuthenticated') is True
    except (ValueError, AttributeError):
        authenticated = False
    if result.returncode or not authenticated:
        raise Refused(refusal)


def amp_preflight(executable):
    env = clean_environment()
    version = run([executable, '--version'], env=env, check=False, timeout=20)
    if version.returncode or not version.stdout.strip():
        raise Refused('Amp version unavailable; check amp --version before dispatch')
    result = run([executable, 'account', 'list', '--json'], env=env, check=False, timeout=20)
    try:
        accounts = json.loads(result.stdout).get('accounts')
        saved = isinstance(accounts, list) and any(isinstance(row, dict) and row.get('userID') for row in accounts)
    except (ValueError, AttributeError):
        saved = False
    if not env.get('AMP_API_KEY', '').strip() and (result.returncode or not saved):
        raise Refused('Amp has no saved account; run amp login before dispatch')


def prepare_runtime(plan):
    """Realize launch-only state once, after the canonical plan has been rechecked."""
    plan = dict(plan, argv=list(plan['argv']))
    runtime = plan['runtime']
    if runtime == 'cursor':
        cursor_preflight(plan['executable'])
        result = run([plan['executable'], 'create-chat'], env=clean_environment(), check=False, timeout=20)
        chat = result.stdout.strip()
        if result.returncode or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{7,127}', chat):
            raise Refused('Cursor create-chat failed; check connectivity and run cursor-agent login before dispatch')
        plan['worker_session'] = chat
        plan['argv'][plan['argv'].index('--resume') + 1] = chat
    elif runtime == 'droid':
        session = str(uuid.uuid4())
        plan['worker_session'] = session
        settings = Path(plan['settings_path'].replace('<worker-session-id>', session))
        if not settings.resolve().is_relative_to(Path(plan['working_directory']).resolve()):
            raise Refused('Droid settings path escapes the worker checkout')
        settings.parent.mkdir(parents=True, exist_ok=True)
        # Never overwrite a previous worker's settings or follow a file symlink.
        fd = os.open(settings, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as handle:
            json.dump(plan['settings'], handle)
            handle.write('\n')
        plan['settings_path'] = str(settings)
        plan['argv'][plan['argv'].index('--settings') + 1] = str(settings)
    elif runtime == 'amp':
        amp_preflight(plan['executable'])
    plan['command'] = worker_command(plan)
    return plan


def git(root, *args, check=True):
    return run(['git', '-C', root, *args], check=check)


@contextmanager
def worktree_lock(root):
    common = Path(git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir').stdout.strip())
    path = common / 'manna-worktrees.lock'
    if path.is_symlink():
        raise Refused(f'Refusing symlinked worktree lock: {path}')
    with path.open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def tmux_prefix(socket):
    if socket is None:
        return ['tmux']
    return ['tmux', '-S' if '/' in socket else '-L', socket]


def sockets(target, extra=False):
    result = [target] if target else []
    result.append(None)
    if extra:
        directory = Path(f'/tmp/tmux-{os.getuid()}')
        if directory.exists():
            for path in sorted(directory.iterdir()):
                if stat.S_ISSOCK(path.stat().st_mode):
                    result.append(str(path))
    return list(dict.fromkeys(result))


def panes(socket, env):
    result = run([*tmux_prefix(socket), 'list-panes', '-a', '-F',
                  '#{session_name}\t#{pane_current_path}\t#{pane_dead}'], env=env, check=False)
    if result.returncode:
        if any(s in result.stderr.lower() for s in ('no server running', 'no such file', 'connection refused')):
            return []
        raise Refused(f'Cannot inspect tmux socket {socket or "default"}: {result.stderr.strip()}')
    return [line.split('\t') for line in result.stdout.splitlines()]


def under(path, directory):
    return Path(path).resolve().is_relative_to(directory.resolve())


def refuse_live(plan, target, env):
    directory = Path(plan['working_directory'])
    for socket in sockets(target):
        for name, path, dead in panes(socket, env):
            if dead != '1' and (name.startswith(f"manna-worker-{plan['id']}-") or under(path, directory)):
                raise Refused(f"{plan['id']}: live tmux worker already exists: {name}")


def registrations(root):
    result = {}
    for record in git(root, 'worktree', 'list', '--porcelain', '-z').stdout.split('\0\0'):
        fields = record.split('\0')
        if fields[0].startswith('worktree '):
            result[Path(fields[0][9:]).resolve()] = next((f[7:] for f in fields if f.startswith('branch ')), None)
    return result


def clean_worktree(root, path):
    raw = git(path, 'status', '--porcelain=v1', '--untracked-files=all', '-z').stdout
    zpc = path / '.zpc'
    if zpc.is_symlink() and zpc.resolve() == (root / '.zpc').resolve():
        raw = raw.replace('?? .zpc\0', '')
    if raw:
        raise Refused(f'Dirty worktree: {path}')


def prepare_worktree(root, plan):
    path, branch = Path(plan['working_directory']), plan['branch']
    if path.resolve() != path:
        raise Refused(f'Symlinked worktree path: {path}')
    head = git(root, 'rev-parse', 'HEAD').stdout.strip()
    registered = registrations(root)
    exists = git(root, 'show-ref', '--verify', '--quiet', f'refs/heads/{branch}', check=False).returncode == 0
    if path.exists():
        if registered.get(path) != f'refs/heads/{branch}':
            raise Refused(f'Unregistered or wrong-branch leftover worktree: {path}')
        clean_worktree(root, path)
        if git(path, 'rev-parse', 'HEAD').stdout.strip() != head:
            raise Refused(f'Diverged leftover worktree: {path}')
        return False, False
    if path in registered:
        raise Refused(f'Stale worktree registration: {path}')
    if exists and git(root, 'rev-parse', f'refs/heads/{branch}').stdout.strip() != head:
        raise Refused(f'Diverged leftover branch: {branch}')
    path.parent.mkdir(parents=True, exist_ok=True)
    git(root, 'worktree', 'add', path, *([branch] if exists else ['-b', branch, 'HEAD']))
    return True, not exists


def sanitize_server(socket, env):
    prefix = tmux_prefix(socket)
    result = run([*prefix, 'show-environment', '-g'], env=env, check=False)
    if result.returncode:
        # list-panes already established that this socket is either readable or absent.
        if any(s in result.stderr.lower() for s in ('no server running', 'no such file', 'connection refused')):
            return
        raise Refused(f'Cannot inspect tmux environment: {result.stderr.strip()}')
    server = {line.lstrip('-').split('=', 1)[0]: '' for line in result.stdout.splitlines()}
    for name in clear_names({**os.environ, **server}):
        run([*prefix, 'set-environment', '-gu', name], env=env)


def dispatch_one(root, plan, target, *, caller_principal=None):
    env = clean_environment()
    created = created_branch = linked = False
    session = f"manna-worker-{plan['id']}-{uuid.uuid4().hex[:8]}"
    path = Path(plan['working_directory'])
    with worktree_lock(root):
        refuse_live(plan, target, env)
        try:
            if plan['isolation'] == 'worktree':
                created, created_branch = prepare_worktree(root, plan)
                if (root / '.zpc').exists() and not (path / '.zpc').exists() and not (path / '.zpc').is_symlink():
                    (path / '.zpc').symlink_to(root / '.zpc', target_is_directory=True)
                    linked = True
            plan = prepare_runtime(plan)
            sanitize_server(target, env)
            result = run([*tmux_prefix(target), 'new-session', '-d', '-P', '-F', '#{pane_id}\t#{pane_pid}\t#{session_id}',
                          '-s', session, '-c', path, 'sh -lc ' + shlex.quote(plan['command'])], env=env)
            pane_id, pid, session_id = result.stdout.strip().split('\t')
            if isinstance(target, str) and Path(target).name == 'holy':
                for option in ('mouse', 'allow-passthrough', 'set-clipboard'):
                    run([*tmux_prefix(target), 'set-option', '-gq', option, 'on'], env=env)
            if plan.get('parent_lead'):
                for option, value in (('@holy_parent_lead_v1', plan['parent_lead']),
                                      ('@holy_parent_lead_updated_at_v1', str(int(time.time() * 1000)))):
                    # Use the exact session returned by new-session. set-option's
                    # user-option parser does not accept =name on tmux 3.8a.
                    run([*tmux_prefix(target), 'set-option', '-t', session_id, option, value], env=env)
                    if run([*tmux_prefix(target), 'show-options', '-v', '-t', session_id, option], env=env).stdout.strip() != value:
                        raise Refused(f'Tmux did not preserve worker session option {option}')
            os.kill(int(pid), 0)
            if caller_principal:
                # This is still the calling Lead, never the cleaned worker environment.
                bound = json.loads(run([sys.executable, ROOT / 'tools/agent-coord', 'work', 'dispatch-bind',
                                        plan['id'], '--parent-lead=' + plan['parent_lead'], '--json'],
                                       cwd=root, env=os.environ).stdout)
                if not bound.get('success') or bound.get('dispatched_by', {}).get('principal') != caller_principal:
                    raise Refused('Coord dispatch binding did not preserve the authenticated caller')
        except (Refused, OSError, ValueError) as exc:
            # Only undo resources created by this invocation, never a leftover branch.
            run([*tmux_prefix(target), 'kill-session', '-t', '=' + session], env=env, check=False)
            if created:
                git(root, 'worktree', 'remove', '--force', path)
                if created_branch:
                    git(root, 'branch', '-D', plan['branch'])
            elif linked:
                (path / '.zpc').unlink()
            raise Refused(f"{plan['id']}: launch failed: {exc}") from exc
    return {**{key: plan[key] for key in ('id', 'runtime', 'model', 'level', 'isolation', 'working_directory', 'branch')},
            'parent_lead': plan.get('parent_lead'),
            'session_name': session, 'socket': target, 'pane_id': pane_id, 'pane_pid': int(pid)}


def reap_one(root, item_id, issue, target):
    if issue.get('status') != 'done':
        raise Refused(f'{item_id}: unfinished workers cannot be reaped')
    path, branch = root / '.dev/worktrees' / f'manna-{item_id}', f'manna/{item_id}'
    env = clean_environment()
    with worktree_lock(root):
        if path.is_symlink():
            raise Refused(f'Symlinked worktree: {path}')
        if path.exists():
            if registrations(root).get(path) != f'refs/heads/{branch}':
                raise Refused(f'Unregistered or wrong-branch worktree: {path}')
            clean_worktree(root, path)
            head = git(path, 'rev-parse', 'HEAD').stdout.strip()
            if git(root, 'merge-base', '--is-ancestor', head, 'HEAD', check=False).returncode:
                raise Refused(f'{item_id}: unmerged worktree commits')
        exists = git(root, 'show-ref', '--verify', '--quiet', f'refs/heads/{branch}', check=False).returncode == 0
        if exists and git(root, 'merge-base', '--is-ancestor', f'refs/heads/{branch}', 'HEAD', check=False).returncode:
            raise Refused(f'{item_id}: unmerged branch commits')
        victims = []
        for socket in sockets(target, extra=True):
            sessions = {}
            for name, cwd, dead in panes(socket, env):
                sessions.setdefault(name, []).append(cwd)
            for name, paths in sessions.items():
                if name.startswith(f'manna-worker-{item_id}-') or all(under(p, path) for p in paths):
                    victims.append((socket, name))
        killed = []
        for socket, name in victims:
            # Socket aliases may refer to the same server; re-read before killing.
            if any(p[0] == name for p in panes(socket, env)):
                run([*tmux_prefix(socket), 'kill-session', '-t', '=' + name], env=env)
                killed.append({'socket': socket, 'session_name': name})
        if path.exists():
            zpc = path / '.zpc'
            if (zpc.is_symlink() and zpc.resolve() == (root / '.zpc').resolve()
                    and git(path, 'ls-files', '--error-unmatch', '.zpc', check=False).returncode != 0):
                zpc.unlink()
            git(root, 'worktree', 'remove', path)
            git(root, 'worktree', 'prune')
        if exists:
            git(root, 'branch', '-d', branch)
    coord = runpy.run_path(str(ROOT / 'tools/agent-coord'))
    try:
        settlement = coord['CoordStore'](root, identify=False).work_reap(item_id)
    except coord['CoordinationRefused'] as exc:
        raise Refused(f'{item_id}: worker reaped but completion settlement failed: {exc}; rerun manna reap') from exc
    return {'id': item_id, 'working_directory': str(path), 'branch': branch, 'sessions': killed, **settlement}


def join_steward(root, item_id):
    """Join the board's serialized intake, then require a current answer.

    The subprocess shares Steward's run lock with detached seal-time intake.
    A timeout, failed intake, or a moving codebase must never launch a worker.
    """
    if not steward._ai_enabled():
        return False

    def current():
        rows = {r['id']: r for r in steward.load_board_issues(root)}
        row = rows.get(item_id)
        entry = steward.load_catalog(root)['items'].get(item_id, {})
        if not row:
            return False
        return (entry.get('content_hash') == steward.item_content_hash(row)
                and bool(entry.get('codebase_hash'))
                and not steward.stale_rows([row], {'items': {item_id: entry}}, root=root))

    if current():
        return False
    result = run([sys.executable, ROOT / 'tools/agent-manna/serve/steward.py',
                  '--board', root, '--item', item_id, '--json'],
                 cwd=root, timeout=180, check=False)
    if result.returncode or not current():
        details = []
        try:
            receipt = json.loads(result.stdout)
        except (ValueError, TypeError):
            receipt = None
        if isinstance(receipt, dict):
            details.append(receipt.get('error'))
            intake = receipt.get('intake')
            if isinstance(intake, dict) and isinstance(intake.get('errors'), list):
                details.extend(error.get('error') for error in intake['errors']
                               if isinstance(error, dict))
            board = receipt.get('board')
            if isinstance(board, dict):
                details.append(board.get('error'))
        detail = '; '.join(dict.fromkeys(value.strip() for value in details
                                        if isinstance(value, str) and value.strip()))
        if not detail:
            detail = result.stderr.strip() or (result.stdout.strip() if receipt is None else '')
        suffix = f': {detail}' if detail else ''
        raise Refused(f'{item_id}: Steward intake did not produce a current catalog entry{suffix}')
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(prog='agent-do manna')
    commands = parser.add_subparsers(dest='verb', required=True)
    for verb in ('dispatch', 'reap'):
        p = commands.add_parser(verb, help='Launch native workers' if verb == 'dispatch' else 'Remove merged, done workers')
        p.add_argument('ids', nargs='*')
        p.add_argument('--socket')
        p.add_argument('--json', action='store_true')
        if verb == 'dispatch':
            p.add_argument('--ready', action='store_true')
            p.add_argument('--plan-only', action='store_true')
            p.add_argument('--parent-lead', help='Calling Lead conversation id (routing provenance only)')
            p.add_argument('--runtime', choices=RUNTIMES)
            p.add_argument('--model')
            p.add_argument('--level', choices=['low', 'med', 'high', 'xhigh', 'max'])
            p.add_argument('--isolation', choices=['worktree', 'checkout'])
        else:
            p.add_argument('--done', action='store_true')
    args = parser.parse_args(argv)
    payload = {'contract': f'manna-{args.verb}/1'}
    try:
        if not args.ids and not getattr(args, 'ready', False) and not getattr(args, 'done', False):
            raise Refused('Supply item IDs or ' + ('--ready' if args.verb == 'dispatch' else '--done'))
        binary = core_binary()
        state = core(binary, 'state', cwd=checkout_root())
        root = Path(state['root']).resolve()
        rows = {row['id']: row for row in state['all']}
        target = args.socket or os.environ.get('AGENT_DO_TMUX_SOCKET') or caller_tmux_socket() or None
        ids = list(args.ids)
        if args.verb == 'dispatch':
            args.parent_lead, caller_principal = caller_lead(binary, root, args.parent_lead)
            if args.ready:
                ids += [row['id'] for row in rows.values() if row.get('status') == 'open' and row.get('effective') == 'ready'
                        and row.get('kind') == 'item' and row.get('prompt') and row.get('handoff_digest')
                        and not row.get('claimed_by') and not row.get('claimant')]
            plans = []
            for item_id in dict.fromkeys(ids):
                validate_id(item_id)
                if item_id not in rows:
                    raise Refused(f'{item_id}: absent from canonical state')
                if not args.plan_only:
                    try:
                        joined = join_steward(root, item_id)
                    except steward.CatalogError as exc:
                        raise Refused(str(exc)) from exc
                    if joined:
                        state = core(binary, 'state', cwd=root)
                        rows = {r['id']: r for r in state['all']}
                plans.append(launch_plan(root, rows[item_id], core(binary, 'show', item_id, cwd=root), args))
            payload.update(mode='plan' if args.plan_only else 'dispatched', board_root=str(root))
            if args.plan_only:
                payload['items'] = plans
            else:
                payload['launched'] = []
                for plan in plans:
                    # Recheck the canonical issue and seal after any preceding launch.
                    try:
                        join_steward(root, plan['id'])
                    except steward.CatalogError as exc:
                        raise Refused(str(exc)) from exc
                    fresh = core(binary, 'state', cwd=root)
                    row = next((r for r in fresh['all'] if r['id'] == plan['id']), {})
                    current = launch_plan(root, row, core(binary, 'show', plan['id'], cwd=root), args)
                    if current != plan:
                        raise Refused(f"{plan['id']}: launch plan changed; retry from fresh state")
                    payload['launched'].append(dispatch_one(root, plan, target, caller_principal=caller_principal))
        else:
            payload.update(reaped=[], refused=[])
            if args.done:
                candidates = {p.name.removeprefix('manna-') for p in (root / '.dev/worktrees').glob('manna-mn-*')}
                for socket in sockets(target, extra=True):
                    for name, cwd, dead in panes(socket, clean_environment()):
                        match = re.match(r'^manna-worker-(mn-[0-9a-f]{6})-', name)
                        if match:
                            candidates.add(match[1])
                ids += [i for i in sorted(candidates) if rows.get(i, {}).get('status') == 'done']
            for item_id in dict.fromkeys(ids):
                try:
                    validate_id(item_id)
                    shown = core(binary, 'show', item_id, cwd=root)
                    payload['reaped'].append(reap_one(root, item_id, shown['issue'], target))
                except Refused as exc:
                    payload['refused'].append({'id': item_id, 'reason': str(exc)})
        status = 2 if payload.get('refused') else 0
    except (Refused, OSError, ValueError, KeyError, TypeError) as exc:
        payload.update(success=False, error=str(exc))
        status = 2
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(yaml.safe_dump(payload, sort_keys=False), end='')
    return status


if __name__ == '__main__':
    sys.exit(main())
