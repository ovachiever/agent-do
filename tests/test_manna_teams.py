#!/usr/bin/env python3
"""Executed isolated Teams/Coord protocol checks; no app, native harness or network.

Run after cargo build --release --manifest-path tools/agent-manna/Cargo.toml.
The only fabricated authority/host records are test inputs inside a disposable
project outside all live Git ancestors. All tested transitions use real CLIs.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import yaml

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "tools/agent-manna/target/release/manna-core"
COORD = ROOT / "tools/agent-coord"
AGENT_GIT = ROOT / "tools/agent-git"


class Fixture:
    def __init__(self, cleanup):
        self.temp = tempfile.TemporaryDirectory(prefix="manna-teams-")
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / "project"
        self.root.mkdir()
        (self.base / "home").mkdir()
        self.anchors = {}
        cleanup(self.close)
        self.command("lead", ["git", "init", "-q", "-b", "main"])
        self.manna("lead", ["init"])
        self.track = self.manna("lead", ["create", "Program", "--type", "track"])["issue"]["id"]
        self.item = self.create("First")
        self.other = self.create("Second")
        self.coord("lead", ["touch"])
        self.project = self.coord("lead", ["project", "inspect"])["project"]
        self.grants = {"version": 2, "grants": []}
        for actor in ["lead", "successor", "worker", "other-worker"]:
            capabilities = ["configure", "review", "accept", "release", "staff", "scope", "pause", "stop", "integrate", "appoint", "transfer"]
            self.grants["grants"].append({"id": "fixture-" + actor, "coordinator_id": actor,
                "coordinator_proof": self.principal(actor)["proof"], "scope": {"project": True, "items": [], "tracks": []},
                "reason": "isolated fixture grant", "granted_at": "2026-11-01T00:00:00Z", "granted_by": "fixture-operator",
                "authority": {"capabilities": capabilities, "delegable": capabilities}})
            self.coord(actor, ["touch"])
        self.save("coordinators.json", self.grants)
        (self.root / "source.txt").write_text("base\n")
        self.git("add", ".")
        self.git("commit", "-qm", "fixture base")

    def close(self):
        for process, _start in self.anchors.values():
            try:
                if process.stdin and not process.stdin.closed:
                    process.stdin.close()
                process.wait(timeout=3)
            except Exception:
                process.kill()
                process.wait()
        self.temp.cleanup()

    @staticmethod
    def token(actor):
        return "fixture-teams-only-012345678901234567890123456789-" + actor

    def principal(self, actor):
        return {"session": actor, "proof": "sha256:" + hashlib.sha256(self.token(actor).encode()).hexdigest()}

    def env(self, actor, extra=None):
        if actor not in self.anchors:
            proc = subprocess.Popen(
                ["/bin/cat"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
            start = subprocess.check_output(["ps", "-p", str(proc.pid), "-o", "lstart="], text=True).strip()
            self.anchors[actor] = (proc, start)
        anchor, start = self.anchors[actor]
        return {"PATH": os.environ["PATH"], "HOME": str(self.base / "home"), "AGENT_DO_HOME": str(self.base / "home/.agent-do"),
            "MANNA_SESSION_ID": actor, "MANNA_SESSION_TOKEN": self.token(actor),
            "AGENT_DO_COORD_PID": str(anchor.pid), "AGENT_DO_COORD_PID_START": start,
            "MANNA_STATE_AGENT_DO": "none", "MANNA_STATE_LIVE_DRIFT": "0", **(extra or {})}

    def command(self, actor, args, *, body=None, ok=True, extra=None):
        result = subprocess.run([str(a) for a in args], cwd=self.root, env=self.env(actor, extra),
            input=None if body is None else json.dumps(body), capture_output=True, text=True, timeout=25)
        if ok and result.returncode:
            raise AssertionError(f"{args}: {result.returncode}\n{result.stdout}\n{result.stderr}")
        if not ok:
            assert result.returncode != 0, result.stdout
        return result

    def manna(self, actor, args, **kwargs):
        json_flag = [] if args[0] in {"init", "create", "claim", "block", "unblock", "handoff", "abandon", "done"} else ["--json"]
        result = self.command(actor, [CORE, *args, *json_flag], **kwargs)
        return yaml.safe_load(result.stdout)

    def coord(self, actor, args, **kwargs):
        return json.loads(self.command(actor, [COORD, *args, "--json"], **kwargs).stdout)

    def git(self, *args):
        return self.command("lead", ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", *args]).stdout.strip()

    def save(self, name, value):
        (self.root / ".manna" / name).write_text(json.dumps(value))

    def load(self, name):
        return json.loads((self.root / ".manna" / name).read_text())

    def create(self, title):
        return self.manna("lead", ["create", title, "--track", self.track])["issue"]["id"]

    def order(self, item):
        row = self.manna("lead", ["show", item])["issue"]
        return {"path": row["prompt"], "digest": row["handoff_digest"]}

    def request(self, operation, **fields):
        return {"contract": "manna-teams/1", "board_id": self.project["board_id"],
            "authority_id": self.project["authority_id"], "operation_id": operation, **fields}

    def team(self, command, request, actor="lead", **kwargs):
        return self.manna(actor, ["teams", command, "--request", "-"], body=request, **kwargs)

    def plan(self, items=None, operation="plan", surface="host", mode="team"):
        request = self.request(operation, mode=mode, surface=surface, selections=[{"item": item, "host": "fixture-host",
            "runtime": "codex", "work_order": self.order(item), "paths": [f"src/{item}"]} for item in (items or [self.item, self.other])])
        return self.team("plan", request), request

    def view(self):
        return self.manna("lead", ["teams", "directory"])

    def assignment(self, item):
        return next(row["assignment"] for row in self.view()["assignments"].values() if row["assignment"]["selection"]["item"] == item)

    def dispatch(self, item, operation=None):
        a = self.assignment(item)
        return self.team("dispatch", self.request(operation or "dispatch-" + item, assignment=a["id"],
            expected_generation=a["generation"], run_generation=self.view()["runs"][a["run"]]["generation"]))

    def install_reader_fixture(self):
        # A read-only stand-in for the authenticated host journal. Core reads
        # it itself; a model cannot pass its own JSON through the observe CLI.
        program = self.base / "host-reader"
        program.write_text("#!/usr/bin/env python3\nimport json,sys,pathlib\nq=json.load(sys.stdin)\np=pathlib.Path(__file__).parent/'observations'/q['assignment_id']\nprint(p.read_text())\n")
        program.chmod(0o700)
        (self.base / "observations").mkdir(exist_ok=True)
        m = self.load("managed.json")
        m["teams"]["readers"]["fixture-host"] = {"program": str(program), "sha256": "sha256:" + hashlib.sha256(program.read_bytes()).hexdigest(), "home": str(self.base / "home")}
        self.save("managed.json", m)

    def observation(self, item, actor="worker", state="established"):
        a = self.assignment(item)
        return {"contract": "manna-host-observation/1", "board_id": self.project["board_id"], "assignment_id": a["id"],
            "launch_id": a["launch"]["id"], "attempt": a["attempt"], "generation": a["generation"], "host": "fixture-host",
            "state": state, "receipt": "host-observation-1", "binding": None if state != "established" else {
                "worker": self.principal(actor), "host": "fixture-host", "runtime": "codex", "conversation": "native-" + actor,
                "incarnation": "runtime-1", "roster_entry": "roster-" + actor, "terminal_route": "host://terminal/" + actor,
                "receipt": "launch-receipt-" + a["id"]}, "interruptions": {}}

    def observe(self, observation, **kwargs):
        (self.base / "observations" / observation["assignment_id"]).write_text(json.dumps(observation))
        return self.manna("lead", ["teams", "observe", observation["assignment_id"]], **kwargs)

    def bind(self, item, actor="worker"):
        return self.observe(self.observation(item, actor))

    def start_request(self, item):
        a = self.assignment(item)
        return self.request("start-" + item, assignment=a["id"], expected_generation=a["generation"],
            run_generation=self.view()["runs"][a["run"]]["generation"], item=item, work_order=self.order(item), checkout=str(self.root))

    def ready(self, items=None):
        planned, req = self.plan(items)
        self.install_reader_fixture()
        for index, item in enumerate(items or [self.item, self.other]):
            self.dispatch(item)
            self.bind(item, "worker" if index == 0 else "other-worker")
        return planned, req

    def lead(self, actor="lead", expected=0):
        return self.manna("lead", ["lead", "apply", "--request", "-"], body={
            "contract": "manna-responsibility/1", "board_id": self.project["board_id"], "authority_id": self.project["authority_id"],
            "operation_id": "appoint-" + actor, "action": "appoint" if expected == 0 else "transfer", "mode": "lead",
            "principal": self.principal(actor), "selections": [{"scope": "project", "expected_generation": expected}],
            "reason": "fixture leadership", "briefs": []})


class RoutingLeadCausality(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.coord = runpy.run_path(str(COORD))

    def test_precedence_and_incomplete_chronology(self):
        store = object.__new__(self.coord['CoordStore'])
        store.coord_root = Path('/fixture')
        item = 'mn-abc123'
        record = {'item': item, 'principal': {'session': 'fresh', 'proof': 'fixture'},
                  'at': '2026-12-21T12:00:02Z'}
        for scope in ('project', 'track', 'item'):
            for at, dispatch_at, expected in [
                ('2026-12-21T12:00:01Z', record['at'], 'fresh'),
                (record['at'], record['at'], 'appointed'),
                ('2026-12-21T12:00:03Z', record['at'], 'appointed'),
                (None, record['at'], 'appointed'),
                ('invalid', record['at'], 'appointed'),
                (record['at'], None, 'appointed'),
                (record['at'], 'invalid', 'appointed'),
            ]:
                appointment = {'principal': {'session': 'appointed', 'proof': 'fixture'}, 'at': at, 'scope': scope}
                leads = {'work': {item: {'appointment': appointment}}}
                with self.subTest(scope=scope, at=at, dispatch_at=dispatch_at), patch.object(
                        store, '_read_json', return_value={'dispatched_by': {item: {**record, 'at': dispatch_at}}}):
                    self.assertEqual(store._routing_lead(item, leads)['principal']['session'], expected)
        with patch.object(store, '_read_json', return_value={'dispatched_by': {}}):
            self.assertEqual(store._routing_lead(item, leads), appointment)
            self.assertEqual(store._routing_lead(item, {'work': {}}), {})
        with patch.object(store, '_read_json', return_value={'dispatched_by': {item: record}}):
            self.assertEqual(store._routing_lead(item, {'work': {}}), {**record, 'source': 'dispatched_by'})

    def test_appointment_cannot_hide_corrupt_dispatch(self):
        store = object.__new__(self.coord['CoordStore'])
        store.coord_root = Path('/fixture')
        item = 'mn-abc123'
        leads = {'work': {item: {'appointment': {'principal': {'session': 'appointed', 'proof': 'fixture'}}}}}
        for record in (None, [], {}, {'item': item, 'principal': 'invalid'},
                       {'item': 'mn-ffffff', 'principal': {'session': 'lead', 'proof': 'fixture'}},
                       {'item': item, 'principal': {'session': 'lead', 'proof': ''}}):
            with self.subTest(record=record), patch.object(store, '_read_json', return_value={'dispatched_by': {item: record}}):
                with self.assertRaises(self.coord['CoordinationRefused']) as raised:
                    store._routing_lead(item, leads)
                self.assertEqual(raised.exception.reason, 'invalid_state')


class TeamsTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture(self.addCleanup)

    def test_fresh_dispatch_supersedes_old_appointment_until_transfer(self):
        f = self.f
        f.lead('lead')
        # Coord stamps whole seconds; ensure the real dispatch is strictly
        # later than the real Manna appointment, without rewriting either.
        time.sleep(1.05)
        for item in (f.item, f.other):
            f.coord('successor', ['work', 'dispatch-bind', item, '--parent-lead', 'ses_successor'])
            f.manna('worker', ['claim', item])
        question = f.coord('worker', ['work', 'ask', f.item, '--operation', 'fresh-lead', '--note', 'Ruling?'])['drop']
        self.assertEqual(question['for_work']['principal'], f.principal('successor'))
        report = f.base / 'turnover-report.md'
        report.write_text('Verified fixture completion.\n')
        f.manna('worker', ['submit', f.item, '--report', str(report)])
        f.manna('worker', ['done', f.item])
        f.manna('worker', ['done', f.other])
        f.coord('worker', ['work', 'sync'])

        def assert_wakes(actor, previous=frozenset()):
            demands = f.coord('fixture-host-consumer', ['drops', '--wake'])['demands']
            work = [d for d in demands if (d.get('work') or {}).get('item') in (f.item, f.other)
                    and d['drop']['id'] not in previous]
            self.assertEqual({(d['work']['item'], d['work']['action']) for d in work},
                             {(f.item, 'question'), (f.item, 'report'), (f.other, 'done')})
            recipient = f.coord(actor, ['whoami'])['agent_id']
            self.assertEqual({d['recipient']['agent_id'] for d in work}, {recipient})
            self.assertTrue(all(d['drop']['status'] == 'open' for d in work))
            return {d['drop']['id'] for d in work}

        previous = assert_wakes('successor')
        f.lead('other-worker', expected=1)
        f.coord('worker', ['work', 'sync'])
        # Transfer emits new delivery records, preserving historical pins.
        assert_wakes('other-worker', previous)
        subsequent = f.coord('worker', ['work', 'ask', f.item, '--operation', 'transferred-lead', '--note', 'Next ruling?'])['drop']
        self.assertEqual(subsequent['for_work']['principal'], f.principal('other-worker'))
        historical = next(d for d in f.coord('worker', ['drops', '--all'])['drops'] if d['id'] == question['id'])
        self.assertEqual(historical['for_work']['principal'], f.principal('successor'))
        self.assertEqual(historical['status'], 'open')

    def test_causal_dispatch_routing_and_appointment_precedence(self):
        f = self.f
        f.save('coordinators.json', {'version': 2, 'grants': []})
        recipients = {actor: f.coord(actor, ['whoami'])['agent_id'] for actor in ('lead', 'successor')}
        # A question recorded before the launch binding must catch up on sync.
        early = f.coord('worker', ['work', 'ask', f.item, '--operation', 'early', '--note', 'Before binding'])['drop']
        self.assertIsNone(early['for_work']['principal'])
        for actor, item in [('lead', f.item), ('successor', f.other)]:
            bound = f.coord(actor, ['work', 'dispatch-bind', item, '--parent-lead', 'ses_' + actor])
            self.assertEqual(bound['dispatched_by']['principal'], f.principal(actor))
        f.coord('worker', ['work', 'sync'])
        directory = f.coord('worker', ['lead', 'directory'])
        for actor, item in [('lead', f.item), ('successor', f.other)]:
            row = directory['work'][item]
            self.assertFalse((row.get('appointment') or {}).get('principal'))
            self.assertEqual(row['appointment_source'], 'dispatched_by')
            self.assertEqual(row['routing_principal'], f.principal(actor))
            self.assertEqual(row['recipient']['agent_id'], recipients[actor])
            question = f.coord('worker', ['work', 'ask', item, '--operation', 'question-' + item, '--note', 'Ruling?'])['drop']
            self.assertEqual(question['for_work']['principal'], f.principal(actor))
            self.assertEqual(question['for_agent_id'], recipients[actor])
            self.assertEqual(question['delivery']['bell']['state'], 'queued')
            pointer = f.coord('worker', ['drop', 'add', 'source.txt', '--for', 'lead:' + item,
                                        '--action', '--note', 'Read this'])['drop']
            self.assertEqual(pointer['for_lead']['principal'], f.principal(actor))
            self.assertEqual(pointer['for_agent_id'], recipients[actor])
        wake = f.coord('fixture-host-consumer', ['drops', '--wake'])
        questions = [r for r in wake['demands'] if r['drop']['id'] in
                     {d['id'] for d in f.coord('worker', ['drops', '--all'])['drops'] if (d.get('for_work') or {}).get('action') == 'question'}]
        self.assertTrue(questions)
        self.assertEqual({q['recipient']['agent_id'] for q in questions}, set(recipients.values()))
        self.assertEqual(f.load('coordinators.json')['grants'], [])
        # Restore only the fixture operator grant, then explicitly appoint a
        # different Lead. The causal record confers no coordinator capabilities.
        f.save('coordinators.json', f.grants)
        f.lead('successor')
        question = f.coord('worker', ['work', 'ask', f.item, '--operation', 'appointed', '--note', 'Appointed ruling'])['drop']
        self.assertEqual(question['for_work']['principal'], f.principal('successor'))
        directory = f.coord('worker', ['lead', 'directory'])
        self.assertNotEqual(directory['work'][f.item]['appointment_source'], 'dispatched_by')
        self.assertEqual(directory['work'][f.item]['routing_principal'], f.principal('successor'))
        pointer = f.coord('worker', ['drop', 'add', 'source.txt', '--for', 'lead:' + f.item, '--note', 'After appointment'])['drop']
        self.assertEqual(pointer['for_lead']['principal'], f.principal('successor'))
        f.coord('worker', ['work', 'sync'])
        routed = [d for d in f.coord('worker', ['drops', '--all'])['drops']
                  if (d.get('for_work') or {}).get('event_id') == 'question:early']
        self.assertEqual({d['for_work']['principal']['session'] for d in routed if d['for_work']['principal']}, {'lead', 'successor'})

    def test_unappointed_completion_routes_supervision_and_reap(self):
        f = self.f
        f.save("coordinators.json", {"version": 2, "grants": []})
        pairs = [("lead", "worker", f.item), ("successor", "other-worker", f.other)]
        recipients = {}
        for lead, worker, item in pairs:
            recipients[item] = f.coord(lead, ["whoami"])["agent_id"]
            f.coord(lead, ["work", "dispatch-bind", item, "--parent-lead", "ses_" + lead])
            f.manna(worker, ["claim", item])
        for lead, worker, item in pairs:
            status = f.coord(lead, ["status"])["supervision"]
            self.assertEqual(status["role"], "Dispatching Lead")
            self.assertEqual([r["item"] for r in status["bound_workers"]], [item])
            self.assertEqual(status["owned_scopes"], [])
            builder = f.coord(worker, ["status"])["supervision"]
            self.assertEqual(builder["role"], "Builder")
            self.assertEqual(builder["assignments"][0]["responsible_lead"], f.principal(lead))
        self.assertEqual(f.coord("spectator", ["status"])["supervision"]["role"], "Standalone")
        report = f.base / "completion.md"
        report.write_text("Completion evidence.\n")
        f.manna("worker", ["submit", f.item, "--report", str(report)])
        reports = [d for d in f.coord("lead", ["drops", "--all"])["drops"]
                   if (d.get("for_work") or {}).get("action") == "report"]
        self.assertEqual(len(reports), 1)
        for lead, worker, item in pairs:
            f.manna(worker, ["done", item])
        for _ in range(2):
            f.coord("lead", ["work", "sync"])
        wake = f.coord("fixture-host-consumer", ["drops", "--wake"])
        completion = [d for d in wake["demands"]
                      if (d.get("work") or {}).get("action") in {"report", "done"}]
        self.assertEqual(len(completion), 2)
        self.assertEqual({d["work"]["item"]: d["recipient"]["agent_id"] for d in completion}, recipients)
        self.assertEqual({d["work"]["action"] for d in completion}, {"report", "done"})
        self.assertTrue(all(d["drop"]["kind"] == "action" and d["drop"]["status"] == "open" for d in completion))
        self.assertTrue(all(d["actionable"] for d in completion), completion)
        f.coord("lead", ["drop", "ack", reports[0]["id"]])
        f.coord("lead", ["work", "sync"])
        self.assertEqual(next(d for d in f.coord("lead", ["drops", "--all"])["drops"]
                              if d["id"] == reports[0]["id"])["status"], "open")
        self.assertEqual(f.load("coordinators.json")["grants"], [])
        coord_root = Path(f.coord("lead", ["whoami"])["coord_root"])
        before = json.loads((coord_root / "dispatched.json").read_text())["dispatched_by"]
        # Exercise the real reap CLI, with no app or native model worker.
        for lead, worker, item in pairs:
            reap = f.command(lead, [ROOT / "tools/agent-manna/agent-manna", "reap", item, "--json"])
            self.assertEqual(len(json.loads(reap.stdout)["reaped"][0]["settled"]), 1)
        after = json.loads((coord_root / "dispatched.json").read_text())["dispatched_by"]
        for _, _, item in pairs:
            self.assertTrue(after[item]["reaped_at"])
            self.assertEqual({k: v for k, v in after[item].items() if k != "reaped_at"}, before[item])
        f.coord("lead", ["work", "sync"])
        wake = f.coord("fixture-host-consumer", ["drops", "--wake"])
        self.assertFalse([d for d in wake["demands"] if (d.get("work") or {}).get("action") in {"report", "done"}])
        for lead, _, _ in pairs:
            self.assertFalse([d for d in f.coord(lead, ["drops", "--for-me"])["drops"]
                              if d["status"] == "open" and (d.get("for_work") or {}).get("action") in {"report", "done"}])

    def test_completion_appointment_precedence_and_explicit_resolution(self):
        f = self.f
        f.coord("lead", ["work", "dispatch-bind", f.item, "--parent-lead", "ses_lead"])
        f.manna("worker", ["claim", f.item])
        f.manna("worker", ["done", f.item])
        original = next(d for d in f.coord("lead", ["drops", "--all"])["drops"]
                        if (d.get("for_work") or {}).get("action") == "done")
        self.assertEqual(original["for_work"]["principal"], f.principal("lead"))
        f.lead("successor")
        f.coord("successor", ["work", "sync"])
        routed = [d for d in f.coord("lead", ["drops", "--all"])["drops"]
                  if (d.get("for_work") or {}).get("event_id") == original["for_work"]["event_id"]]
        self.assertEqual({d["for_work"]["principal"]["session"] for d in routed}, {"lead", "successor"})
        self.assertEqual(next(d for d in routed if d["id"] == original["id"])["for_agent_id"], original["for_agent_id"])
        successor = next(d for d in routed if d["for_work"]["principal"]["session"] == "successor")
        f.coord("successor", ["drop", "resolve", successor["id"], "--reason", "Completion reviewed"])
        f.coord("lead", ["work", "sync"])
        self.assertTrue(all(d["status"] == "resolved" for d in f.coord("lead", ["drops", "--all"])["drops"]
                            if (d.get("for_work") or {}).get("event_id") == original["for_work"]["event_id"]))

    def test_solo_done_has_no_unaddressed_completion(self):
        f = self.f
        f.save("coordinators.json", {"version": 2, "grants": []})
        f.manna("worker", ["claim", f.item])
        report = f.base / "solo-report.md"
        report.write_text("Solo worker report.\n")
        f.manna("worker", ["submit", f.item, "--report", str(report)])
        f.manna("worker", ["done", f.item])
        f.coord("worker", ["work", "sync"])
        self.assertFalse([d for d in f.coord("worker", ["drops", "--all"])["drops"]
                          if d["status"] == "open" and (d.get("for_work") or {}).get("action") in {"done", "report"}])
        # Appointing a project Lead later must not retroactively resurrect closed historical items,
        # nor should a Lead closing an item itself wake itself.
        f.save("coordinators.json", f.grants)
        f.lead("lead")
        f.manna("lead", ["claim", f.other])
        f.manna("lead", ["done", f.other])
        f.coord("lead", ["work", "sync"])
        self.assertFalse([d for d in f.coord("lead", ["drops", "--all"])["drops"]
                          if d["status"] == "open" and (d.get("for_work") or {}).get("action") in {"done", "report"}])

    def test_malformed_dispatch_supervision_is_partial(self):
        f = self.f
        f.manna("worker", ["claim", f.item])
        coord_root = Path(f.coord("worker", ["whoami"])["coord_root"])
        for data in ({"dispatched_by": {f.item: {"principal": "invalid"}}}, {"dispatched_by": []}):
            (coord_root / "dispatched.json").write_text(json.dumps(data))
            supervision = f.coord("worker", ["status"])["supervision"]
            self.assertEqual(supervision["source"], "partial")
            self.assertEqual(supervision["role"], "Standalone")

    def test_dispatch_bind_rejects_invalid_and_does_not_grant_authority(self):
        f = self.f
        f.save('coordinators.json', {'version': 2, 'grants': []})
        f.coord('lead', ['work', 'dispatch-bind', f.item, '--parent-lead', 'ses_parent'])
        refused = f.manna('lead', ['lead', 'apply', '--request', '-'], body={
            'contract': 'manna-responsibility/1', 'board_id': f.project['board_id'], 'authority_id': f.project['authority_id'],
            'operation_id': 'no-grant', 'action': 'appoint', 'mode': 'lead', 'principal': f.principal('lead'),
            'selections': [{'scope': 'project', 'expected_generation': 0}], 'reason': 'must refuse', 'briefs': []}, ok=False)
        self.assertFalse(refused['success'])
        for item, token in [('mn-000000', 'valid'), (f.item, 'bad token')]:
            refused = f.coord('lead', ['work', 'dispatch-bind', item, '--parent-lead', token], ok=False)
            self.assertFalse(refused['success'])
        store = Path(f.coord('worker', ['whoami'])['coord_root'])
        (store / 'dispatched.json').write_text(json.dumps({'dispatched_by': {f.item: {'item': f.item, 'principal': 'not-a-principal'}}}))
        refused = f.coord('worker', ['work', 'ask', f.item, '--operation', 'corrupt', '--note', 'Must refuse'], ok=False)
        self.assertEqual(refused['reason'], 'invalid_state')

    def test_dispatch_binding_from_worktree_uses_canonical_store(self):
        f = self.f
        checkout = f.base / 'worker-checkout'
        f.git('worktree', 'add', '-b', 'worker-checkout', str(checkout))
        # The calling Lead has not registered in this project's Coord store.
        # A dispatcher arriving from another workspace must register its own
        # process anchor here, never choose a Lead already in the destination.
        caller = 'external-lead'
        result = subprocess.run([str(COORD), 'work', 'dispatch-bind', f.item, '--parent-lead', 'ses_external', '--json'],
            cwd=checkout, env=f.env(caller, {'PWD': str(f.base / 'umbrella')}), capture_output=True, text=True, timeout=25)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['dispatched_by']['principal'], f.principal(caller))
        directory = f.coord('worker', ['lead', 'directory'])
        self.assertEqual(directory['work'][f.item]['routing_principal'], f.principal(caller))
        recipient = directory['work'][f.item]['recipient']['agent_id']
        question = f.coord('worker', ['work', 'ask', f.item, '--operation', 'cross-workspace', '--note', 'Which scope?'])['drop']
        self.assertEqual(question['for_agent_id'], recipient)
        self.assertEqual(question['for_work']['principal'], f.principal(caller))
        store = Path(f.coord('worker', ['whoami'])['coord_root'])
        self.assertEqual(json.loads((store / 'dispatched.json').read_text())['dispatched_by'][f.item]['parent_lead'], 'ses_external')

    def assert_interruption_demand(self, requests, active):
        """Check both host intents and real Coord wake drops, retaining history."""
        view = self.f.view()
        for request in requests:
            route = next(r for r in view["obligations"] if r["event_id"] == request)
            self.assertEqual(route["active"], active, route)
            self.assertEqual(any(i["kind"] == "interrupt" and i["request"]["operation_id"] == request
                for i in view["intents"]), active)
        self.f.coord("worker", ["work", "sync"])
        drops = self.f.coord("worker", ["drops", "--all"])["drops"]
        for request in requests:
            routed = [d for d in drops if (d.get("for_work") or {}).get("event_id") == request]
            self.assertTrue(routed, request)
            self.assertTrue(all(d["status"] == ("open" if active else "resolved") for d in routed), routed)

    def test_live_supervision_and_consumer_lease(self):
        f = self.f
        f.ready([f.item])
        f.lead()
        lead = f.coord("lead", ["status"])["supervision"]
        self.assertEqual(lead["role"], "Responsible Lead")
        self.assertEqual(lead["owned_scopes"], ["project"])
        self.assertEqual(lead["bound_workers"][0]["item"], f.item)
        self.assertTrue(lead["bound_workers"][0]["wake_eligible"])
        worker = f.coord("worker", ["status"])["supervision"]
        self.assertEqual(worker["role"], "Builder")
        self.assertEqual(worker["assignments"][0]["responsible_lead"], f.principal("lead"))
        self.assertEqual(worker["wake_wiring"]["mode"], "standalone")
        host = f.coord("fixture-host-consumer", ["drops", "--wake"])["consumer"]["agent_id"]
        pushed = f.coord("worker", ["status"])["supervision"]["wake_wiring"]
        self.assertEqual(pushed["mode"], "host-pushed")
        self.assertEqual(pushed["consumers"][0]["agent_id"], host)
        store = Path(f.coord("worker", ["whoami"])["coord_root"])
        agents = json.loads((store / "agents.json").read_text())
        agents["agents"][host]["wake_consumer"]["lease_expires_at"] = "2000-01-01T00:00:00Z"
        (store / "agents.json").write_text(json.dumps(agents))
        f.coord("fixture-host-consumer", ["touch"])
        self.assertEqual(f.coord("worker", ["status"])["supervision"]["wake_wiring"]["mode"], "standalone")
        for verb in ("route", "sync"):
            f.command("worker", [COORD, "lead", verb], ok=False)

    def test_claimed_builder_and_sibling_supervision(self):
        f = self.f
        f.lead()
        f.manna("worker", ["claim", f.item])
        worker = f.coord("worker", ["status"])["supervision"]
        self.assertEqual(worker["role"], "Builder")
        self.assertEqual(worker["assignments"][0]["item"], f.item)
        self.assertIsNone(worker["assignments"][0]["assignment_id"])
        self.assertEqual(worker["assignments"][0]["responsible_lead"], f.principal("lead"))
        f.manna("lead", ["lead", "apply", "--request", "-"], body={
            "contract": "manna-responsibility/1", "board_id": f.project["board_id"], "authority_id": f.project["authority_id"],
            "operation_id": "appoint-sibling", "action": "appoint", "mode": "lead",
            "principal": f.principal("successor"), "selections": [{"scope": "item:" + f.other, "expected_generation": 0}],
            "reason": "independent fixture scope", "briefs": []})
        lead = f.coord("lead", ["status"])["supervision"]
        self.assertEqual(lead["sibling_lead_count"], 1)
        self.assertEqual(lead["sibling_leads"][0]["scope"], "item:" + f.other)
        self.assertEqual(lead["bound_workers"][0]["item"], f.item)
        human = f.command("worker", [COORD, "status"]).stdout.splitlines()
        self.assertTrue(human[0].startswith("Wake mode: standalone"))
        self.assertEqual(human[1], "Role: Builder")
        self.assertIn(f.item + " (Responsible Lead: lead)", human[2])
        self.assertEqual(human[3], "Bound Workers: none")
        self.assertEqual(f.coord("spectator", ["status"])["supervision"]["role"], "Standalone")

    def test_track_item_overlap_is_symmetric(self):
        f = self.f
        f.manna("lead", ["handoff", "attach", f.track])
        planned, request = f.plan([f.track], mode="track")
        same = f.team("plan", {**request, "operation_id": "same-track"})
        self.assertEqual(same["run"]["assignments"], planned["run"]["assignments"])
        for mode in ["item", "team"]:
            for divergent in [False, True]:
                with self.subTest(mode=mode, divergent=divergent):
                    selection = {**request["selections"][0], "item": f.item, "work_order": f.order(f.item)}
                    if divergent:
                        selection.update(host="another-host", runtime="claude", paths=["src/another"])
                    refused = f.team("plan", f.request(f"child-{mode}-{divergent}", mode=mode,
                        surface="host", selections=[selection]), ok=False)
                    self.assertIn("assignment_conflict", refused["error"])
        # Reassess releases the child from the frozen set, so it can be staffed
        # separately. Trying to absorb it again must refuse in the other order.
        a = f.assignment(f.track)
        f.team("reassess", f.request("release-child-scope", assignment=a["id"], expected_generation=1,
            work_order=f.order(f.track), selected_items=[f.other], reason="Narrow selected work"))
        f.plan([f.item], mode="item", operation="child-alone")
        refused = f.team("reassess", f.request("absorb-child", assignment=a["id"], expected_generation=2,
            work_order=f.order(f.track), selected_items=[f.item, f.other], reason="Cannot absorb another worker"), ok=False)
        self.assertIn("assignment_conflict", refused["error"])
        reverse = Fixture(self.addCleanup)
        reverse.manna("lead", ["handoff", "attach", reverse.track])
        reverse.plan([reverse.item], mode="item")
        refused = reverse.team("plan", reverse.request("track-after-child", mode="track", surface="host",
            selections=[{"item": reverse.track, "host": "fixture-host", "runtime": "codex",
                "paths": ["src/track"], "work_order": reverse.order(reverse.track)}]), ok=False)
        self.assertIn("assignment_conflict", refused["error"])

    def test_pause_interruptions_settle_on_trusted_results(self):
        f = self.f
        f.ready([f.item])
        a = f.assignment(f.item)
        for outcome in ["waiting", "interrupted", "not_interruptible"]:
            with self.subTest(outcome=outcome):
                generation = f.view()["runs"][a["run"]]["generation"]
                f.team("control", f.request("pause-" + outcome, run=a["run"], expected_generation=generation,
                    paused=True, reason="Keep quiet while paused"))
                request = f.assignment(f.item)["interruptions"][-1]["operation_id"]
                self.assert_interruption_demand([request], True)
                for pending in ["requested", "unknown"]:
                    observation = f.observation(f.item)
                    observation["interruptions"] = {request: pending}
                    f.observe(observation)
                    self.assert_interruption_demand([request], True)
                observation["interruptions"] = {request: outcome}
                f.observe(observation)
                f.observe(observation)
                self.assert_interruption_demand([request], False)
                # A later uncertain reader result cannot undo an attested result.
                observation["interruptions"] = {request: "unknown"}
                f.observe(observation)
                self.assert_interruption_demand([request], False)
                recorded = f.assignment(f.item)["interruptions"][-1]
                self.assertEqual(recorded["outcome"], outcome)
                self.assertEqual(recorded["receipt"], observation["receipt"])
                self.assertTrue(f.view()["assignments"][a["id"]]["paused"])
                self.assertIn("paused", f.team("start", f.start_request(f.item), "worker", ok=False)["error"])
                f.team("control", f.request("resume-" + outcome, run=a["run"], expected_generation=generation + 1,
                    paused=False, reason="Continue"))

    def test_resume_retires_pause_requests_without_rearming_history(self):
        f = self.f
        _, plan = f.ready([f.item])
        a = f.assignment(f.item)
        second = f.team("plan", {**plan, "operation_id": "second-controller"})["run"]
        for index, run in enumerate([a["run"], second["id"]]):
            f.team("control", f.request(f"pause-{index}", run=run, expected_generation=1, paused=True, reason="Hold"))
        requests = [i["operation_id"] for i in f.assignment(f.item)["interruptions"]]
        self.assert_interruption_demand(requests, True)
        # Records from Rev 1 lack supersession metadata. Resume upgrades their
        # lifecycle without losing the original request or claiming a host result.
        managed = f.load("managed.json")
        for interruption in managed["teams"]["assignments"][a["id"]]["interruptions"]:
            interruption.pop("cause", None)
            interruption.pop("superseded_by", None)
        f.save("managed.json", managed)
        f.team("control", f.request("resume-one", run=a["run"], expected_generation=2, paused=False, reason="One controller resumes"))
        self.assert_interruption_demand(requests, True)
        f.team("control", f.request("resume-all", run=second["id"], expected_generation=2, paused=False, reason="All controllers resume"))
        self.assert_interruption_demand(requests, False)
        f.team("control", f.request("pause-again", run=a["run"], expected_generation=3, paused=True, reason="New hold"))
        self.assert_interruption_demand(requests, False)
        current = f.assignment(f.item)["interruptions"]
        self.assertEqual(len(current), 3)
        self.assertTrue(all(i["outcome"] is None for i in current))
        self.assert_interruption_demand([current[-1]["operation_id"]], True)

    def test_resume_preserves_unsettled_prerequisite_interruptions(self):
        f = self.f
        f.ready([f.item])
        a = f.assignment(f.item)
        f.team("start", f.start_request(f.item), "worker")
        f.manna("worker", ["block", f.item, f.other])
        f.manna("lead", ["teams", "reconcile"])
        prerequisite = f.assignment(f.item)["interruptions"][-1]["operation_id"]
        f.team("control", f.request("pause-blocked", run=a["run"], expected_generation=1, paused=True, reason="Hold"))
        pause = f.assignment(f.item)["interruptions"][-1]["operation_id"]
        self.assert_interruption_demand([prerequisite, pause], True)
        f.team("control", f.request("resume-blocked", run=a["run"], expected_generation=2, paused=False, reason="Resume control only"))
        self.assert_interruption_demand([pause], False)
        self.assert_interruption_demand([prerequisite], True)

    def test_reassess_supersedes_previous_direction_interruptions(self):
        f = self.f
        f.ready([f.item])
        a = f.assignment(f.item)
        order = f.root / f.order(f.item)["path"]
        order.write_text(order.read_text() + "\nChanged direction.\n")
        f.manna("lead", ["handoff", "seal", f.item])
        f.manna("lead", ["teams", "reconcile"])
        requests = [i["operation_id"] for i in f.assignment(f.item)["interruptions"]]
        self.assertTrue(requests)
        self.assert_interruption_demand(requests, True)
        revised = f.team("reassess", f.request("adopt-direction", assignment=a["id"], expected_generation=1,
            work_order=f.order(f.item), replace=False, reason="Adopt revised sealed order"))["assignment"]
        self.assertEqual(revised["generation"], 2)
        self.assertEqual(revised["launch"]["id"], a["launch"]["id"])
        self.assert_interruption_demand(requests, False)
        f.bind(f.item)
        f.manna("lead", ["teams", "reconcile"])
        self.assert_interruption_demand(requests, False)
        order.write_text(order.read_text() + "\nAnother direction.\n")
        f.manna("lead", ["handoff", "seal", f.item])
        f.manna("lead", ["teams", "reconcile"])
        self.assert_interruption_demand([f.assignment(f.item)["interruptions"][-1]["operation_id"]], True)

    def test_replacement_retires_interrupts_for_the_old_launch(self):
        f = self.f
        f.ready([f.item])
        a = f.assignment(f.item)
        f.team("control", f.request("pause-replace", run=a["run"], expected_generation=1, paused=True, reason="Hold"))
        requests = [i["operation_id"] for i in f.assignment(f.item)["interruptions"]]
        self.assert_interruption_demand(requests, True)
        f.observe(f.observation(f.item, state="stopped"))
        replacement = f.team("reassess", f.request("replace-stopped", assignment=a["id"], expected_generation=1,
            replace=True, work_order=f.order(f.item), reason="Replace stopped host"))["assignment"]
        self.assertNotEqual(replacement["launch"]["id"], a["launch"]["id"])
        self.assert_interruption_demand(requests, False)
        self.assertEqual(len(replacement["history"]), 1)

    def test_completion_retires_interrupt_demand(self):
        f = self.f
        f.ready([f.item])
        a = f.assignment(f.item)
        f.team("start", f.start_request(f.item), "worker")
        f.team("control", f.request("pause-before-done", run=a["run"], expected_generation=1, paused=True, reason="Hold"))
        requests = [i["operation_id"] for i in f.assignment(f.item)["interruptions"]]
        self.assert_interruption_demand(requests, True)
        f.manna("worker", ["done", f.item])
        self.assert_interruption_demand(requests, False)
        self.assertEqual(f.view()["assignments"][a["id"]]["phase"], "done")

    def test_reassess_refuses_nonactionable_selected_work(self):
        f = self.f
        f.manna("lead", ["handoff", "attach", f.track])
        decision = f.create("[FIELD CHECK] Human check")
        dream = f.manna("lead", ["create", "Future idea", "--type", "dream", "--track", f.track])["issue"]["id"]
        refused = f.team("plan", f.request("field-check-alone", mode="item", surface="host",
            selections=[{"item": decision, "host": "fixture-host", "runtime": "codex",
                "paths": ["src/field"], "work_order": f.order(decision)}]), ok=False)
        self.assertEqual(refused["reason"], "invalid_work")
        f.plan([f.track], mode="track")
        a = f.assignment(f.track)
        self.assertEqual(set(a["selected_orders"]), {f.item, f.other})
        for selected in [[decision], [dream], [f.track], []]:
            with self.subTest(selected=selected):
                refused = f.team("reassess", f.request("invalid-" + str(len(selected)) + "-" + (selected[0] if selected else "empty"),
                    assignment=a["id"], expected_generation=1, work_order=f.order(f.track),
                    selected_items=selected, reason="Cannot staff human decisions or non-items"), ok=False)
                self.assertIn(refused["reason"], {"invalid_work", "invalid_scope"}, refused)
                self.assertEqual(f.assignment(f.track), a)

    def test_reassess_seeds_prerequisites_without_fake_wakes(self):
        f = self.f
        f.manna("lead", ["handoff", "attach", f.track])
        f.plan([f.track], mode="track")
        f.install_reader_fixture()
        f.dispatch(f.track)
        f.bind(f.track)
        a = f.assignment(f.track)
        ready = f.create("New ready child")
        blocked = f.create("New waiting child")
        f.manna("lead", ["block", blocked, f.other])
        f.team("reassess", f.request("select-new", assignment=a["id"], expected_generation=1,
            work_order=f.order(f.track), selected_items=[f.item, ready, blocked], reason="Select newly requested work"))
        updated = f.assignment(f.track)
        self.assertEqual(set(updated["prerequisites"]), {f.item, ready, blocked})
        self.assertEqual(updated["prerequisites"][blocked]["dependencies"], {f.other: False})
        f.bind(f.track)
        view = f.manna("lead", ["teams", "reconcile"])
        self.assertFalse(any(r["action"] == "eligibility_changed" for r in view["obligations"]))
        f.manna("lead", ["unblock", blocked, f.other])
        view = f.manna("lead", ["teams", "reconcile"])
        changes = [r for r in view["obligations"] if r["action"] == "eligibility_changed"]
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["item"], blocked)
        self.assertTrue(changes[0]["active"])
        repeated = f.manna("lead", ["teams", "reconcile"])
        self.assertEqual([r for r in repeated["obligations"] if r["action"] == "eligibility_changed"], changes)

    def test_completed_track_selection_can_reassess_new_work(self):
        f = self.f
        f.manna("lead", ["handoff", "attach", f.track])
        f.plan([f.track], mode="track")
        f.install_reader_fixture()
        f.dispatch(f.track)
        f.bind(f.track)
        a = f.assignment(f.track)
        for child in [f.item, f.other]:
            f.manna("worker", ["claim", child])
            f.manna("worker", ["done", child])
        added = f.create("Explicit next selection")
        self.assertEqual(f.manna("lead", ["show", f.track])["issue"]["status"], "open")
        self.assertEqual(f.view()["assignments"][a["id"]]["phase"], "done")
        self.assertFalse(f.view()["assignments"][a["id"]]["listening_required"])
        self.assertEqual(f.manna("lead", ["state", "--reports-only"])["teams"]["listening_required"], 0)
        refused = f.team("reassess", f.request("empty-unfinished", assignment=a["id"], expected_generation=1,
            work_order=f.order(f.track), reason="No unfinished selected work"), ok=False)
        self.assertIn("invalid_scope", refused["error"])
        f.team("reassess", f.request("reopen-selection", assignment=a["id"], expected_generation=1,
            work_order=f.order(f.track), selected_items=[f.item, f.other, added], reason="Staff newly added child"))
        f.bind(f.track)
        view = f.view()
        self.assertTrue(view["assignments"][a["id"]]["listening_required"])
        self.assertEqual([i["item"] for i in view["intents"] if i["kind"] == "work_start"], [added])
        self.assertEqual(f.manna("lead", ["state", "--reports-only"])["teams"]["listening_required"], 1)

    def test_mixed_waiting_duplicate_clients_and_added_work(self):
        f = self.f
        f.manna("lead", ["block", f.other, f.item])
        planned, request = f.ready()
        repeated = f.team("plan", request)
        self.assertEqual(planned, repeated)
        overlap, _ = f.plan([f.item], "overlap")
        self.assertEqual(overlap["run"]["assignments"], [f.assignment(f.item)["id"]])
        self.assertEqual(len(f.view()["assignments"]), 2)
        overview = f.manna("lead", ["state", "--reports-only"])["teams"]
        self.assertEqual(overview["assignments"], 2)
        self.assertEqual(overview["listening_required"], 2)
        f.create("Added later")
        self.assertEqual(len(f.view()["assignments"]), 2)
        start = f.start_request(f.item)
        self.assertTrue(f.team("start", start, "worker")["admitted"])
        self.assertTrue(f.team("start", start, "worker")["admitted"])
        refusal = f.team("start", f.start_request(f.other), "other-worker", ok=False)
        self.assertIn("prerequisite", refusal["error"])
        self.assertNotIn("claimed_by", f.manna("lead", ["show", f.other])["issue"])
        intents = f.view()["intents"]
        self.assertEqual(sum(i["kind"] == "listen" for i in intents), 2)
        self.assertFalse(any(i["kind"] == "work_start" and i["item"] == f.other for i in intents))
        f.manna("worker", ["done", f.item])
        f.manna("lead", ["teams", "reconcile"])
        eligibility = next(d for d in f.coord("other-worker", ["drops", "--all"])["drops"] if (d.get("for_work") or {}).get("action") == "eligibility_changed")
        self.assertEqual(eligibility["for_work"]["principal"], f.principal("other-worker"))
        f.coord("other-worker", ["drop", "ack", eligibility["id"]])
        f.manna("lead", ["teams", "reconcile"])
        self.assertEqual(next(d for d in f.coord("other-worker", ["drops", "--all"])["drops"] if d["id"] == eligibility["id"])["status"], "open")
        self.assertTrue(f.team("start", f.start_request(f.other), "other-worker")["admitted"])
        f.manna("lead", ["teams", "reconcile"])
        self.assertEqual(next(d for d in f.coord("other-worker", ["drops", "--all"])["drops"] if d["id"] == eligibility["id"])["status"], "resolved")

    def test_host_receipt_rejects_missing_thread_only_stale_and_untrusted(self):
        f = self.f
        f.plan([f.item])
        a = f.assignment(f.item)
        refused = f.team("bind", f.request("forged", assignment=a["id"], expected_generation=1,
            conversation="task-id", incarnation="one"), actor="worker", ok=False)
        self.assertIn("host_binding_missing", refused["error"])
        self.assertIn("host_unavailable", f.manna("lead", ["teams", "observe", a["id"]], ok=False)["error"])
        f.install_reader_fixture()
        f.dispatch(f.item)
        observation = f.observation(f.item)
        observation["binding"]["roster_entry"] = None
        self.assertIn("host_binding_missing", f.observe(observation, ok=False)["error"])
        observation = f.observation(f.item)
        observation["launch_id"] = "wrong-launch"
        self.assertIn("stale_host_binding", f.observe(observation, ok=False)["error"])
        valid = f.observation(f.item)
        f.observe(valid)
        fake_bin = f.base / "untrusted-bin"
        fake_bin.mkdir()
        marker = f.base / "caller-interpreter-executed"
        fake_python = fake_bin / "python3"
        fake_python.write_text(f"#!/bin/sh\ncase \"$1\" in */host-reader) touch '{marker}'; exit 9;; esac\nexec '{sys.executable}' \"$@\"\n")
        fake_python.chmod(0o700)
        f.observe(valid, extra={"PATH": str(fake_bin) + ":" + os.environ["PATH"], "PYTHONPATH": str(fake_bin), "HOME": str(fake_bin)})
        self.assertFalse(marker.exists())
        f.observe(valid)
        self.assertEqual(len(f.assignment(f.item)["launch"]["observations"]), 1)
        reader = f.base / "host-reader"
        reader.write_text(reader.read_text() + "# changed\n")
        self.assertIn("untrusted_host_reader", f.observe(valid, ok=False)["error"])
        self.assertNotIn("claimed_by", f.manna("lead", ["show", f.item])["issue"])

    def test_partial_unknown_launch_and_pause_resume(self):
        f = self.f
        f.plan()
        f.install_reader_fixture()
        f.dispatch(f.item)
        f.bind(f.item)
        f.dispatch(f.other)
        f.observe(f.observation(f.other, "other-worker", "unknown"))
        self.assertIn("outcome_unknown", f.team("dispatch", f.request("retry-blind",
            assignment=f.assignment(f.other)["id"], expected_generation=1), ok=False)["error"])
        run = f.assignment(f.item)["run"]
        pause = f.request("pause", run=run, expected_generation=1, paused=True, reason="new direction")
        f.team("control", pause)
        f.team("control", pause)
        self.assertIn("paused", f.team("start", f.start_request(f.item), "worker", ok=False)["error"])
        self.assertEqual(sum(i["kind"] == "interrupt" for i in f.view()["intents"]), 2)
        f.team("control", f.request("resume", run=run, expected_generation=2, paused=False, reason="continue"))
        self.assertTrue(f.team("start", f.start_request(f.item), "worker")["admitted"])
        self.assertEqual(f.assignment(f.other)["launch"]["state"], "unknown")

    def test_manual_claim_and_claim_reservation_crash_recovery(self):
        f = self.f
        f.ready()
        f.manna("manual", ["claim", f.other])
        self.assertIn("claimed by session manual", f.team("start", f.start_request(f.other), "other-worker", ok=False)["error"].lower())
        req = f.start_request(f.item)
        result = f.command("worker", [CORE, "teams", "start", "--request", "-", "--json"], body=req,
            extra={"MANNA_MANAGED_FAULT": "after_teams_claim"}, ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(f.assignment(f.item)["admissions"][f.item]["reservation"], None)
        self.assertTrue(f.team("start", req, "worker")["admitted"])
        self.assertEqual(f.manna("lead", ["show", f.other])["issue"]["claimed_by"], "manual")

    def test_unknown_sidecar_and_incomplete_intent_fail_closed(self):
        f = self.f
        _, req = f.plan([f.item])
        m = f.load("managed.json")
        m["version"] = 99
        f.save("managed.json", m)
        self.assertIn("unsupported", f.team("plan", req, ok=False)["error"])
        m["version"] = 2
        f.save("managed.json", m)
        req["operation_id"] = "crash-plan"
        result = f.command("lead", [CORE, "teams", "plan", "--request", "-", "--json"], body=req,
            extra={"MANNA_MANAGED_FAULT": "after_teams_intent"}, ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("incomplete", f.team("plan", req, ok=False)["error"])
        f.manna("lead", ["managed", "recover", "board"])
        self.assertEqual(f.team("plan", req)["run"]["selected"], [f.item])

    def test_revision_and_revoked_staffing_block_work_start(self):
        f = self.f
        f.ready([f.item])
        p = f.root / f.order(f.item)["path"]
        p.write_text(p.read_text() + "\nChanged work direction.\n")
        self.assertIn("work_order_revised", f.team("start", f.start_request(f.item), "worker", ok=False)["error"])
        f.manna("lead", ["handoff", "seal", f.item])
        self.assertIn("revised", f.team("start", f.start_request(f.item), "worker", ok=False)["error"])
        f.plan([f.other], operation="other-plan")
        f.dispatch(f.other)
        f.bind(f.other, "other-worker")
        grants = f.load("coordinators.json")
        grants["grants"][0]["revoked"] = {"at": "2026-11-26T00:00:00Z", "by": "fixture-operator", "reason": "staffing withdrawn"}
        f.save("coordinators.json", grants)
        self.assertIn("missing_authority", f.team("start", f.start_request(f.other), "other-worker", ok=False)["error"])
        self.assertNotIn("claimed_by", f.manna("lead", ["show", f.other])["issue"])

    def test_automatic_reports_corrections_ack_transfer_and_replay(self):
        f = self.f
        f.ready([f.item])
        f.lead()
        f.manna("lead", ["managed", "require", f.item, "--check", "source", "--check", "field"])
        f.team("start", f.start_request(f.item), "worker")
        report = f.base / "report.md"
        report.write_text("Implemented source; field acceptance remains separate.\n")
        f.manna("worker", ["submit", f.item, "--report", str(report)])
        drops = f.coord("lead", ["drops", "--all"])["drops"]
        submitted = next(d for d in drops if (d.get("for_work") or {}).get("action") == "submit")
        self.assertEqual(submitted["for_work"]["principal"], f.principal("lead"))
        f.coord("lead", ["drop", "ack", submitted["id"]])
        self.assertEqual(next(d for d in f.coord("lead", ["drops", "--all"])["drops"] if d["id"] == submitted["id"])["status"], "open")
        self.assertEqual(f.view()["assignments"][f.assignment(f.item)["id"]]["phase"], "awaiting_review")
        f.lead("successor", 1)
        f.manna("lead", ["teams", "reconcile"])
        transferred = [d for d in f.coord("lead", ["drops", "--all"])["drops"] if (d.get("for_work") or {}).get("action") == "submit"]
        self.assertEqual(len(transferred), 2)
        self.assertEqual(next(d for d in transferred if d["id"] == submitted["id"])["for_agent_id"], submitted["for_agent_id"])
        self.assertTrue(any(d["for_work"]["principal"] == f.principal("successor") for d in transferred))
        f.manna("successor", ["managed", "correct", f.item, "--reason", "Add the missing regression"])
        correction = next(d for d in f.coord("worker", ["drops", "--all"])["drops"] if (d.get("for_work") or {}).get("action") == "correct")
        self.assertEqual(correction["for_work"]["principal"], f.principal("worker"))
        self.assertTrue(any(i["kind"] == "listen" for i in f.view()["intents"]))
        before = len(f.coord("worker", ["drops", "--all"])["drops"])
        f.manna("worker", ["teams", "reconcile"])
        self.assertEqual(len(f.coord("worker", ["drops", "--all"])["drops"]), before)
        f.coord("worker", ["drop", "ack", correction["id"]])
        self.assertEqual(next(d for d in f.coord("worker", ["drops", "--all"])["drops"] if d["id"] == correction["id"])["status"], "open")
        f.manna("worker", ["submit", f.item, "--report", str(report)])
        self.assertEqual(next(d for d in f.coord("worker", ["drops", "--all"])["drops"] if d["id"] == correction["id"])["status"], "resolved")
        self.assertEqual(f.manna("lead", ["show", f.item])["issue"]["status"], "in_progress")

    def test_question_reply_and_transfer_need_no_rearming(self):
        f = self.f
        f.ready([f.item])
        f.lead()
        question = f.coord("worker", ["work", "ask", f.item, "--operation", "question-one", "--note", "Which existing format applies?"])["drop"]
        duplicate = f.coord("worker", ["work", "ask", f.item, "--operation", "question-one", "--note", "Which existing format applies?"])
        self.assertTrue(duplicate["duplicate"])
        f.coord("lead", ["drop", "ack", question["id"]])
        f.lead("successor", 1)
        f.coord("successor", ["work", "sync"])
        transfers = f.coord("successor", ["drops", "--all"])["drops"]
        self.assertTrue(any(d["key"].startswith("stand-down:") and d["for_lead"]["principal"] == f.principal("lead") for d in transfers))
        self.assertTrue(any(d["key"].startswith("catch-up:") and d["for_lead"]["principal"] == f.principal("successor") for d in transfers))
        questions = [d for d in f.coord("successor", ["drops", "--all"])["drops"] if (d.get("for_work") or {}).get("event_id") == "question:question-one"]
        self.assertEqual(len(questions), 2)
        successor = next(d for d in questions if d["for_work"]["principal"] == f.principal("successor"))
        self.assertEqual(successor["owner"], question["owner"])
        reply = f.coord("successor", ["work", "ask", f.item, "--operation", "answer-one", "--note", "Use the existing report format.", "--reply-to", successor["id"]])["drop"]
        self.assertEqual(reply["for_work"]["principal"], f.principal("worker"))
        self.assertEqual(reply["for_work"]["reply_to"], successor["id"])
        f.coord("successor", ["drop", "resolve", successor["id"], "--reason", "Answered", "--evidence", reply["id"]])
        f.coord("successor", ["work", "sync"])
        self.assertEqual(len([d for d in f.coord("successor", ["drops", "--all"])["drops"] if (d.get("for_work") or {}).get("event_id") == "question:question-one"]), 2)
        self.assertTrue(all(d["status"] == "resolved" for d in f.coord("successor", ["drops", "--all"])["drops"] if (d.get("for_work") or {}).get("event_id") == "question:question-one"))

    def test_standalone_claim_reports_survive_later_assignment_discovery(self):
        f = self.f
        f.lead()
        f.manna("lead", ["managed", "require", f.item, "--check", "source"])
        f.manna("worker", ["claim", f.item])
        report = f.base / "standalone-report.md"
        report.write_text("Ordinary managed worker report.\n")
        f.manna("worker", ["submit", f.item, "--report", str(report)])
        original = [d for d in f.coord("lead", ["drops", "--all"])["drops"] if (d.get("for_work") or {}).get("action") == "submit"]
        self.assertEqual(len(original), 1)
        f.plan([f.item])
        f.manna("lead", ["teams", "reconcile"])
        repeated = [d for d in f.coord("lead", ["drops", "--all"])["drops"] if (d.get("for_work") or {}).get("action") == "submit"]
        self.assertEqual([d["id"] for d in repeated], [d["id"] for d in original])
        f.manna("lead", ["managed", "correct", f.item, "--reason", "Keep the ordinary worker as recipient"])
        correction = next(d for d in f.coord("worker", ["drops", "--all"])["drops"] if (d.get("for_work") or {}).get("action") == "correct")
        self.assertEqual(correction["for_work"]["principal"], f.principal("worker"))

    def test_standalone_teams_binding_needs_no_host_reader(self):
        f = self.f
        f.plan([f.item], surface="standalone", mode="item")
        f.dispatch(f.item)
        a = f.assignment(f.item)
        f.team("bind", f.request("standalone-bind", assignment=a["id"], expected_generation=1,
            conversation="standalone-native", incarnation="standalone-incarnation"), actor="worker")
        self.assertTrue(f.team("start", f.start_request(f.item), "worker")["admitted"])

    def test_pause_final_effect_and_after_effect_recovery(self):
        f = self.f
        f.ready([f.item])
        f.manna("lead", ["managed", "require", f.item, "--check", "source", "--check", "field"])
        f.team("start", f.start_request(f.item), "worker")
        report = f.base / "report.md"
        report.write_text("Candidate source ready.\n")
        submission = f.manna("worker", ["submit", f.item, "--report", str(report)])["managed"]["submission"]["id"]
        old = f.git("rev-parse", "HEAD")
        f.git("branch", "candidate-target", old)
        (f.root / "source.txt").write_text("candidate\n")
        f.git("add", "source.txt")
        f.git("commit", "-qm", "candidate")
        new = f.git("rev-parse", "HEAD")
        a = f.assignment(f.item)
        view = f.view()
        decision = f.manna("lead", ["lead", "check", f.item, "--capability", "integrate"])["authority"]["decision"]
        req = f.request("land-one", fence=view["assignments"][a["id"]]["final_fence"], decision=decision,
            submission=submission, target="refs/heads/candidate-target", expected_sha=old, new_sha=new)
        run = a["run"]
        f.team("control", f.request("pause-effect", run=run, expected_generation=1, paused=True, reason="pause before landing"))
        self.assertIn("stale_assignment", f.team("gate", req, ok=False)["error"])
        self.assertEqual(f.git("rev-parse", "candidate-target"), old)
        f.team("control", f.request("resume-effect", run=run, expected_generation=2, paused=False, reason="continue"))
        req["fence"] = f.view()["assignments"][a["id"]]["final_fence"]
        self.assertIn("review_required", f.team("gate", req, ok=False)["error"])
        self.assertEqual(f.git("rev-parse", "candidate-target"), old)

    def prepare_reviewed_integration(self):
        f = self.f
        f.ready([f.item])
        f.manna("lead", ["managed", "require", f.item, "--check", "source", "--check", "field"])
        ws = f.base / "worker-checkout"
        f.git("worktree", "add", "-b", "reviewed-worker", str(ws), "HEAD")
        req = f.start_request(f.item)
        req["checkout"] = str(ws)
        f.team("start", req, "worker")
        def mi(actor, *args, **kwargs):
            return f.command(actor, [AGENT_GIT, "integration", *args, "--json"], **kwargs)
        self.mi = mi
        mi("lead", "enable", "--target", "main", "--review-policy", "review-and-checks", "--check",
            "test -f src/" + f.item + "/change.txt", "--authorized-by", "isolated test")
        mi("worker", "workspace", "add", f.item)
        path = ws / "src" / f.item / "change.txt"
        path.parent.mkdir(parents=True)
        path.write_text("reviewed implementation\n")
        f.git("-C", str(ws), "add", "src")
        f.git("-C", str(ws), "commit", "-qm", "feat: candidate\n\nManna: " + f.item)
        entry = json.loads(mi("worker", "submit", f.item).stdout)["entry"]
        approved = json.loads(mi("lead", "review", f.item, "--submission", entry["submission"]["id"], "--attempt", "1", "--evidence", "inspected exact source").stdout)
        return entry, approved["managed"]["acceptances"][-1], ws

    def test_reviewed_mi_supervision_refuses_checks_first_policy(self):
        f = self.f
        f.lead()
        entry, approval, ws = self.prepare_reviewed_integration()
        old = f.git("rev-parse", "main")
        f.git("config", "agent-do.integration.review-policy", "checks-first")
        blocked = json.loads(self.mi("lead", "run").stdout)["processed"][0]
        self.assertEqual(blocked["reason"], "review_policy_required")
        self.assertEqual(f.git("rev-parse", "main"), old)
        f.git("config", "agent-do.integration.review-policy", "review-and-checks")
        self.assertEqual(json.loads(self.mi("lead", "run").stdout)["processed"][0]["outcome"], "landed")

    def test_reviewed_mi_pause_at_final_gate_and_completed_effect_recovery(self):
        f = self.f
        entry, approval, ws = self.prepare_reviewed_integration()
        old = f.git("rev-parse", "main")
        crashed = self.mi("lead", "run", extra={"AGENT_GIT_INTEGRATION_FAULT": "after_intent"}, ok=False)
        self.assertEqual(crashed.returncode, 70)
        run = f.assignment(f.item)["run"]
        f.team("control", f.request("pause-final", run=run, expected_generation=1, paused=True, reason="pause before final effect"))
        recovered = json.loads(self.mi("lead", "recover").stdout)["recovered"][0]
        self.assertEqual(recovered["reason"], "stale_assignment")
        self.assertEqual(f.git("rev-parse", "main"), old)
        f.team("control", f.request("resume-final", run=run, expected_generation=2, paused=False, reason="resume"))
        crashed = self.mi("lead", "run", extra={"AGENT_GIT_INTEGRATION_FAULT": "after_ref_update"}, ok=False)
        self.assertEqual(crashed.returncode, 70)
        new = f.git("rev-parse", "main")
        self.assertNotEqual(new, old)
        f.team("control", f.request("pause-completed", run=run, expected_generation=3, paused=True, reason="already landed"))
        recovered = json.loads(self.mi("lead", "recover").stdout)["recovered"][0]
        self.assertEqual(recovered["outcome"], "landed")
        self.assertEqual(f.git("rev-parse", "main"), new)
        self.assertEqual(json.loads(self.mi("lead", "recover").stdout)["recovered"], [])
        self.assertFalse(f.manna("lead", ["assess", f.item])["closable"])
        self.assertEqual(f.manna("lead", ["show", f.item])["issue"]["status"], "in_progress")

    def test_reviewed_mi_transfer_preserves_verdict_and_fences_old_decisions(self):
        f = self.f
        # Appoint before the submission; the same ordinary sessions keep their identity.
        f.manna("lead", ["lead", "apply", "--request", "-"], body={"contract": "manna-responsibility/1",
            "board_id": f.project["board_id"], "authority_id": f.project["authority_id"],
            "operation_id": "appoint-reviewer", "action": "appoint", "mode": "lead",
            "selections": [{"scope": "item:" + f.item, "expected_generation": 0}], "principal": f.principal("lead"),
            "reason": "isolated review lead", "briefs": []})
        entry, approval, ws = self.prepare_reviewed_integration()
        self.mi("lead", "run", extra={"AGENT_GIT_INTEGRATION_FAULT": "after_intent"}, ok=False)
        intent_path = f.root / ".git/agent-do/integration/intent.json"
        gate = json.loads(intent_path.read_text())["gate"]
        f.manna("lead", ["lead", "apply", "--request", "-"], body={"contract": "manna-responsibility/1",
            "board_id": f.project["board_id"], "authority_id": f.project["authority_id"],
            "operation_id": "transfer-reviewer", "action": "transfer", "mode": "lead",
            "selections": [{"scope": "item:" + f.item, "expected_generation": 1}], "principal": f.principal("successor"),
            "reason": "successor takes over", "briefs": []})
        stale_review = dict(gate, action="review", evidence="old in-flight review")
        refused = f.manna("lead", ["managed", "integration", "--request", "-"], body=stale_review, ok=False)
        self.assertIn("stale_appointment", refused["error"])
        refused = json.loads(self.mi("lead", "recover").stdout)["recovered"][0]
        self.assertEqual(refused["reason"], "stale_appointment")
        landed = json.loads(self.mi("successor", "run").stdout)["processed"][0]
        self.assertEqual(landed["outcome"], "landed")
        record = f.load("managed.json")["items"][f.item]
        self.assertEqual(record["acceptances"][0], approval)
        self.assertEqual(record["acceptances"][0]["reviewer"]["principal"], f.principal("lead"))

    def test_reviewed_mi_native_effect_crash_recovers_without_duplicate_landing(self):
        f = self.f
        entry, approval, ws = self.prepare_reviewed_integration()
        old = f.git("rev-parse", "main")
        interrupted = self.mi("lead", "run", extra={"MANNA_MANAGED_FAULT": "after_teams_effect_intent"}, ok=False)
        self.assertIn("interrupted", interrupted.stdout)
        self.assertEqual(f.git("rev-parse", "main"), old)
        self.assertTrue((f.root / ".git/config.lock").exists())
        # Retained intent is on the Teams journal, and its recognizable
        # abandoned policy lock is recovered without touching a Git writer.
        fresh = json.loads(self.mi("lead", "recover", extra={"MANNA_MANAGED_FAULT": "after_teams_effect"}).stdout)["recovered"][0]
        self.assertEqual(fresh["outcome"], "landed")
        self.assertFalse((f.root / ".git/config.lock").exists())
        states = f.load("managed.json")["teams"]["operations"].values()
        effects = [v["result"] for v in states if v["result"].get("target") == "refs/heads/main"]
        self.assertTrue(effects)
        self.assertTrue(all(v["state"] == "completed" for v in effects))
        new = f.git("rev-parse", "main")
        self.assertEqual(json.loads(self.mi("lead", "run").stdout)["processed"], [])
        self.assertEqual(f.git("rev-parse", "main"), new)

    def test_reviewed_mi_submission_enforces_admitted_editing_paths(self):
        f = self.f
        entry, approval, ws = self.prepare_reviewed_integration()
        (ws / "outside.txt").write_text("outside assignment\n")
        f.git("-C", str(ws), "add", "outside.txt")
        f.git("-C", str(ws), "commit", "-qm", "out of scope")
        refused = self.mi("worker", "submit", f.item, ok=False)
        self.assertIn("outside_reservation", refused.stdout + refused.stderr)
        self.assertEqual(f.load("managed.json")["items"][f.item]["submission"]["id"], entry["submission"]["id"])

    def test_confirmed_host_loss_replacement_preserves_assignment(self):
        f = self.f
        f.ready([f.item])
        original = f.assignment(f.item)
        f.observe(f.observation(f.item, state="unknown"))
        req = f.request("replacement", assignment=original["id"], expected_generation=1, replace=True,
            reason="replace confirmed absent execution", work_order=f.order(f.item))
        self.assertIn("execution_unknown", f.team("reassess", req, ok=False)["error"])
        f.observe(f.observation(f.item, state="absent"))
        replaced = f.team("reassess", req)["assignment"]
        self.assertEqual(replaced["id"], original["id"])
        self.assertEqual(replaced["attempt"], 2)
        self.assertNotEqual(replaced["launch"]["id"], original["launch"]["id"])
        self.assertEqual(len(replaced["history"]), 1)

    def test_one_worker_track_freezes_selected_children_and_preserves_next(self):
        f = self.f
        f.manna("lead", ["handoff", "attach", f.track])
        f.manna("lead", ["block", f.other, f.item])
        f.plan([f.track], mode="track")
        f.install_reader_fixture()
        f.dispatch(f.track)
        f.bind(f.track)
        a = f.assignment(f.track)
        added = f.create("Added after staffing")
        self.assertNotIn(added, a["selected_orders"])
        def start(item):
            return f.request("start-" + item, assignment=a["id"], expected_generation=1,
                item=item, work_order=f.order(item), checkout=str(f.root))
        self.assertTrue(f.team("start", start(f.item), "worker")["admitted"])
        self.assertIn("prerequisite", f.team("start", start(f.other), "worker", ok=False)["error"])
        f.manna("worker", ["done", f.item])
        self.assertTrue(f.team("start", start(f.other), "worker")["admitted"])
        reservations = f.coord("worker", ["guard", "assignment", f.other])["reservations"]
        self.assertEqual(next(r for r in reservations if r["assignment"]["item_id"] == f.item)["state"], "released")
        self.assertEqual(next(r for r in reservations if r["assignment"]["item_id"] == f.other)["state"], "active")
        f.manna("worker", ["done", f.other])
        self.assertIn("not staffed", f.team("start", start(added), "worker", ok=False)["error"])
        self.assertEqual(len(f.view()["assignments"]), 1)
        self.assertEqual(f.view()["assignments"][a["id"]]["phase"], "done")
        self.assertFalse(f.view()["assignments"][a["id"]]["listening_required"])
        self.assertFalse(any(i["kind"] == "listen" for i in f.view()["intents"]))
        self.assertFalse(any(i["kind"] == "work_start" for i in f.view()["intents"]))
        f.plan([added], operation="staff-added-explicitly", mode="item")
        refused = f.team("reassess", f.request("overlapping-reassessment", assignment=a["id"], expected_generation=1,
            work_order=f.order(f.track), selected_items=[added], reason="test overlapping selected scope"), ok=False)
        self.assertIn("assignment_conflict", refused["error"])

    def test_claim_before_row_crash_and_revised_direction_are_recoverable(self):
        f = self.f
        f.ready([f.item])
        req = f.start_request(f.item)
        f.command("worker", [CORE, "teams", "start", "--request", "-", "--json"], body=req,
            extra={"MANNA_MANAGED_FAULT": "before_teams_claim"}, ok=False)
        self.assertNotIn("claimed_by", f.manna("lead", ["show", f.item])["issue"])
        self.assertTrue(any(i["kind"] == "recover_start" for i in f.view()["intents"]) or
                        f.assignment(f.item)["admissions"][f.item]["reservation"] is None)
        self.assertTrue(f.team("start", req, "worker")["admitted"])
        order = f.order(f.item)
        p = f.root / order["path"]
        p.write_text(p.read_text() + "\nRevised direction.\n")
        f.manna("worker", ["handoff", "seal", f.item])
        view = f.manna("lead", ["teams", "reconcile"])
        self.assertTrue(any(i["kind"] == "interrupt" for i in view["intents"]))
        self.assertIn("revised", f.team("start", f.start_request(f.item), "worker", ok=False)["error"])

    def test_two_clients_converge_and_pause_wins_against_waiting_start(self):
        from concurrent.futures import ThreadPoolExecutor
        f = self.f
        selection = {"item": f.item, "host": "fixture-host", "runtime": "codex", "work_order": f.order(f.item), "paths": ["src/one"]}
        left = f.request("left-client", mode="team", surface="host", selections=[selection])
        right = {**left, "operation_id": "right-client"}
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda req: f.team("plan", req), [left, right]))
        self.assertEqual(results[0]["run"]["assignments"], results[1]["run"]["assignments"])
        self.assertEqual(len(f.view()["assignments"]), 1)
        f.install_reader_fixture()
        f.dispatch(f.item)
        f.bind(f.item)
        req = f.start_request(f.item)
        actor_env = f.env("worker", {"MANNA_MANAGED_PAUSE_BEFORE_LOCK": "1.5"})
        child = subprocess.Popen([CORE, "teams", "start", "--request", "-", "--json"], cwd=f.root,
            env=actor_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            child.stdin.write(json.dumps(req))
            child.stdin.close()
            child.stdin = None
            run = f.assignment(f.item)["run"]
            f.team("control", f.request("racing-pause", run=run, expected_generation=1, paused=True, reason="pause wins"))
            out, err = child.communicate(timeout=15)
            self.assertNotEqual(child.returncode, 0, (out, err))
            self.assertNotIn("claimed_by", f.manna("lead", ["show", f.item])["issue"])
        finally:
            if child.poll() is None:
                child.kill()
            child.wait()


class CapacityRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.coord = runpy.run_path(str(COORD))

    def setUp(self):
        self.f = f = Fixture(self.addCleanup)
        f.coord("lead", ["work", "dispatch-bind", f.item, "--parent-lead", "fixture-lead"])
        f.manna("worker", ["claim", f.item])
        self.worker = f.coord("worker", ["whoami"])["agent_id"]
        self.coord_root = Path(f.coord("lead", ["whoami"])["coord_root"])
        self.thread = "12345678-1234-1234-1234-123456789abc"
        self.clock = datetime.now(timezone.utc).replace(microsecond=0)
        self.codex_home = f.base / "isolated-codex"
        self.rollout = self.codex_home / "sessions/2026/12/21" / ("rollout-fixture-" + self.thread + ".jsonl")
        self.rollout.parent.mkdir(parents=True)
        self.codex_worker()
        self.rows = []

    def codex_worker(self):
        # Recorded native host metadata; fixture CLI processes authenticate with
        # explicit test pins, so their own touches replace this host observation.
        agents = json.loads((self.coord_root / "agents.json").read_text())
        agents["agents"][self.worker].update(runtime="codex", identity_raw=self.thread)
        (self.coord_root / "agents.json").write_text(json.dumps(agents))

    def write_failure(self, turn, age, tool=None, error=None):
        self.rows.append({"type": "event_msg", "payload": {"type": "turn_started", "turn_id": turn}})
        if tool:
            self.rows.append({"type": "response_item", "payload": {"type": tool}})
            self.rows.append({"type": "response_item", "payload": {"type": "function_call_output", "output": "x" * 200000}})
        self.rows.append({"timestamp": (self.clock - timedelta(seconds=age)).isoformat(), "type": "event_msg",
                          "payload": {"type": "task_complete", "turn_id": turn, "error": error or {
                              "message": "Selected model is at capacity", "codex_error_info": "server_overloaded"}}})
        self.rollout.write_text("".join(json.dumps(row) + "\n" for row in self.rows))

    def poll(self):
        with patch.dict(os.environ, self.f.env("fixture-consumer", {"CODEX_HOME": str(self.codex_home)}), clear=True), \
                patch.object(Path, "cwd", return_value=self.f.root), \
                patch.dict(self.coord["now"].__globals__, now=lambda: self.clock):
            store = self.coord["CoordStore"](self.f.root)
            return store.wake_list()

    def recovery(self):
        return [d for d in json.loads((self.coord_root / "drops.json").read_text())["drops"]
                if (d.get("for_work") or {}).get("action") in {"continue", "stalled"}]

    def test_two_cooldowns_escalation_and_lead_continue_transport(self):
        f = self.f
        self.write_failure("turn-1", 14)
        self.assertEqual(self.poll()["demands"], [])
        self.clock += timedelta(seconds=1)
        first = self.poll()["demands"][0]
        self.assertEqual(first["work"]["auto_attempts"], 1)
        self.assertEqual(first["drop"]["for_work_action"], "continue")
        self.assertEqual(first["recipient"]["agent_id"], self.worker)
        self.assertEqual(self.poll()["demands"][0]["drop"]["revision"], 1)
        f.coord("worker", ["drop", "ack", first["drop"]["id"]])
        self.codex_worker()
        self.write_failure("turn-2", 44)
        self.assertFalse(self.poll()["demands"])
        self.clock += timedelta(seconds=1)
        second = self.poll()["demands"][0]
        self.assertEqual((second["work"]["auto_attempts"], second["drop"]["revision"]), (2, 2))
        self.assertEqual(second["drop"]["id"], first["drop"]["id"])
        self.write_failure("turn-3", 0)
        stalled = self.poll()["demands"]
        self.assertEqual(len(stalled), 1)
        self.assertEqual(stalled[0]["work"]["event_id"], "stalled:" + f.item)
        self.assertEqual(stalled[0]["work"]["principal"], f.principal("lead"))
        self.assertEqual(self.poll()["demands"][0]["drop"]["revision"], 1)
        resumed = f.coord("lead", ["work", "continue", f.item, "--note", "  Finish the verified checks.  "])["drop"]
        self.assertEqual(resumed["for"], "worker:" + f.item)
        self.assertEqual(resumed["for_work"]["auto_attempts"], 0)
        self.assertIsNone(resumed["for_work"]["last_turn_id"])
        self.assertEqual(resumed["revision"], 3)
        # Manual reset retains the handled-turn history; the same abort cannot
        # replace the Lead's instruction with another automatic continuation.
        self.assertEqual(self.poll()["demands"][0]["work"]["auto_attempts"], 0)
        instruction = resumed["for_work"]["wake_instruction"]
        self.assertTrue(instruction.endswith(" Lead note: Finish the verified checks."))
        self.assertEqual(next(d for d in self.recovery() if d["for_work"]["action"] == "stalled")["status"], "resolved")
        request = f.coord("fixture-consumer", ["drop", "wake", resumed["id"]])
        self.assertEqual(request["instruction"], instruction)
        replay = f.coord("fixture-consumer", ["drop", "wake", resumed["id"]])
        self.assertEqual(replay["instruction"], instruction)
        receipt = f.coord("fixture-consumer", ["drop", "wake", resumed["id"], "--request", request["request"]["id"],
                                                  "--dispatching", "isolated fixture transport ready"])
        self.assertEqual(receipt["instruction"], instruction)
        self.assertEqual(receipt["request"]["dispatch"]["instruction"], instruction)

    def test_authority_status_and_instruction_validation(self):
        f = self.f
        refused = f.coord("other-worker", ["work", "continue", f.item], ok=False)
        self.assertEqual(refused["reason"], "missing_authority")
        for item in (f.other, "mn-ffffff"):
            refused = f.coord("lead", ["work", "continue", item], ok=False)
            self.assertEqual(refused["reason"], "invalid_work")
        f.manna("lead", ["block", f.other, f.item])
        self.assertEqual(f.coord("lead", ["work", "continue", f.other], ok=False)["reason"], "invalid_work")
        for note in ("bad\x01", "bad\x7f", "bad\x85", "é" * 1000, " "):
            self.assertFalse(f.coord("lead", ["work", "continue", f.item, "--note", note], ok=False)["success"])
        f.lead("successor")
        f.coord("successor", ["work", "continue", f.item])
        f.coord("other-worker", ["role", "set", "overseer", "--territory", "."])
        f.coord("other-worker", ["work", "continue", f.item])
        # An environment flag cannot elevate an explicit builder identity.
        self.assertEqual(f.coord("operator", ["work", "continue", f.item], extra={"MANNA_OPERATOR": "1"},
                                 ok=False)["reason"], "missing_authority")
        # Unit boundary: Manna's authenticated operator verdict, not a raw flag.
        with patch.dict(os.environ, f.env("operator"), clear=True), patch.object(Path, "cwd", return_value=f.root):
            store = self.coord["CoordStore"](f.root)
            store._manna_identity = {**store._manna_identity, "operator": True}
            self.assertTrue(store.work_continue(f.item)["success"])
        f.manna("worker", ["done", f.item])
        self.assertEqual(f.coord("lead", ["work", "continue", f.item], ok=False)["reason"], "invalid_work")
        f.coord("lead", ["work", "sync"])
        self.assertTrue(all(d["status"] == "resolved" for d in self.recovery()))

    def test_tool_progress_resets_budget_and_settles_both_recovery_drops(self):
        self.write_failure("turn-1", 15)
        self.poll()
        self.write_failure("turn-2", 45)
        self.poll()
        self.write_failure("turn-with-tools", 15, tool="function_call")
        reset = self.poll()["demands"][0]
        self.assertEqual(reset["work"]["auto_attempts"], 1)
        self.write_failure("turn-4", 45)
        self.poll()
        self.write_failure("turn-5", 0)
        self.poll()
        f = self.f
        # Hook progress is the claimant's real Coord path, without a model/app.
        f.command("worker", [COORD, "pulse", "record", "--from-hook"], body={"hook_event_name": "PostToolUse", "tool_name": "exec"})
        self.assertTrue(all(d["status"] == "resolved" for d in self.recovery()))
        self.codex_worker()
        self.write_failure("turn-6", 15)
        self.assertEqual(self.poll()["demands"][0]["work"]["auto_attempts"], 1)

    def test_old_pulse_cannot_settle_new_revision_or_foreign_claim(self):
        f = self.f
        self.write_failure("turn-1", 15)
        self.poll()
        self.write_failure("turn-2", 45)
        self.poll()
        self.write_failure("turn-3", 0)
        self.poll()
        resumed = f.coord("lead", ["work", "continue", f.item])["drop"]
        with patch.dict(os.environ, f.env("worker"), clear=True), patch.object(Path, "cwd", return_value=f.root):
            store = self.coord["CoordStore"](f.root)
            with store.locked():
                store._settle_recovery_progress(self.worker, self.clock.isoformat())
        self.assertEqual(next(d for d in self.recovery() if d["id"] == resumed["id"])["status"], "open")
        f.command("other-worker", [COORD, "pulse", "record", "--from-hook"],
                  body={"hook_event_name": "PreToolUse", "tool_name": "exec"})
        self.assertEqual(next(d for d in self.recovery() if d["id"] == resumed["id"])["status"], "open")
        f.manna("worker", ["abandon", f.item])
        wake = f.coord("fixture-consumer", ["drops", "--wake"])
        self.assertFalse([d for d in wake["demands"] if d["drop"]["id"] == resumed["id"]])
        self.assertTrue(next(d for d in wake["held"] if d["drop"]["id"] == resumed["id"])["stale"])

    def test_explicit_continue_covers_existing_abort(self):
        self.write_failure("already-interrupted", 15)
        resumed = self.f.coord("lead", ["work", "continue", self.f.item, "--note", "Keep the Lead instruction"])["drop"]
        demand = self.poll()["demands"][0]
        self.assertEqual(demand["drop"]["revision"], resumed["revision"])
        self.assertEqual(demand["work"]["auto_attempts"], 0)
        self.assertEqual(demand["work"]["wake_instruction"], resumed["for_work"]["wake_instruction"])

    def test_question_and_new_turn_boundaries_suppress_recovery(self):
        f = self.f
        question = f.coord("worker", ["work", "ask", f.item, "--operation", "pending", "--note", "Scope ruling?"])["drop"]
        self.write_failure("turn-1", 60)
        self.assertFalse([d for d in self.poll()["demands"] if d["drop"].get("for_work_action") == "continue"])
        f.coord("lead", ["drop", "resolve", question["id"], "--reason", "Scope confirmed"])
        for payload in ({"type": "turn_started"}, {"type": "message", "role": "user"}, {"type": "UserMessage"},
                        {"type": "task_complete", "error": None}, {"type": "task_complete", "error": {"message": "other failure"}}):
            self.rollout.write_text("".join(json.dumps(r) + "\n" for r in self.rows + [{"type": "event_msg", "payload": payload}]))
            self.assertFalse(self.poll()["demands"], payload)
        self.rollout.write_text("".join(json.dumps(r) + "\n" for r in self.rows) + '{"type":')
        self.assertFalse(self.poll()["demands"])

    def test_report_and_reap_settle_recovery(self):
        f = self.f
        self.write_failure("turn-1", 15)
        self.poll()
        report = f.base / "verified.md"
        report.write_text("Verified isolated fixture.\n")
        f.manna("worker", ["submit", f.item, "--report", str(report)])
        f.coord("lead", ["work", "sync"])
        self.assertTrue(all(d["status"] == "resolved" for d in self.recovery()))
        f.manna("worker", ["done", f.item])
        # Simulate a historical recovery ledger still open when reap runs.
        path = self.coord_root / "drops.json"
        ledger = json.loads(path.read_text())
        for drop in ledger["drops"]:
            if (drop.get("for_work") or {}).get("action") == "continue":
                drop["status"] = "open"
                stalled = {**drop, "id": "drp-fixture-stalled", "for_work": {
                    **drop["for_work"], "action": "stalled", "event_id": "stalled:" + f.item}}
        ledger["drops"].append(stalled)
        path.write_text(json.dumps(ledger))
        result = f.command("lead", [ROOT / "tools/agent-manna/agent-manna", "reap", f.item, "--json"])
        self.assertGreaterEqual(len(json.loads(result.stdout)["reaped"][0]["settled"]), 2)
        self.assertTrue(all(d["status"] == "resolved" for d in self.recovery()))


class CapacityTailTests(unittest.TestCase):
    def test_home_fallback_completed_at_and_tool_event_shapes(self):
        coord = runpy.run_path(str(COORD))
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"HOME": home, "CODEX_HOME": ""}):
            path = Path(home) / ".codex/sessions/2026/12/21/rollout-fixture-thread.jsonl"
            path.parent.mkdir(parents=True)
            for tool in ("CommandExecution", "custom_tool_call", "function_call"):
                rows = [{"payload": {"type": "turn_started"}}, {"payload": {"type": tool}},
                        {"payload": {"type": "task_complete", "turn_id": "turn", "completed_at": 1800000000,
                                     "error": {"message": "AT CAPACITY"}}}]
                path.write_text("".join(json.dumps(r) + "\n" for r in rows))
                failure = coord["codex_capacity_failure"]("thread")
                self.assertTrue(failure["tool_progress"])
                self.assertEqual(failure["failed_at"], 1800000000)
            self.assertIsNone(coord["codex_capacity_failure"]("other-thread"))
            self.assertIsNone(coord["codex_capacity_failure"]("../thread"))

    def test_complete_reverse_lines_and_instruction_fallback(self):
        coord = runpy.run_path(str(COORD))
        lines = [b"a" * 150000, b"b", b"c" * 200000, b"last"]
        for suffix in (b"", b"\n"):
            actual = [r for r in coord["reverse_jsonl"](io.BytesIO(b"\n".join(lines) + suffix)) if r]
            self.assertEqual(actual, list(reversed(lines)))
        for value in (None, "", " ", "x\x00", "x\r", "é" * 1025, 5):
            self.assertEqual(coord["wake_instruction"]({"for_work": {"wake_instruction": value}}), coord["WAKE_INSTRUCTION"])
        self.assertEqual(coord["wake_instruction"]({"for_work": {"wake_instruction": "valid\ttext\n"}}), "valid\ttext\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
