"""Real RFC 5322 fixtures and mocked host transports. No apps or model jobs."""

import copy
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
import http.client
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glass_core as core
from glass_session import GlassSession
from surfaces import SurfaceStudioServer
from surfaces import live_comms as comms


def email_fixture(*, html=False):
    msg = EmailMessage()
    for key, value in {
        "Subject": "Budget café",
        "From": "Alice <alice@example.test>",
        "To": "Bob <bob@example.test>",
        "Cc": "Carol <carol@example.test>",
        "Date": "Wed, 23 Dec 2026 10:00:00 -0600",
        "Message-ID": "<new@example.test>",
        "In-Reply-To": "<old@example.test>",
        "References": "<first@example.test> <old@example.test>",
    }.items():
        msg[key] = value
    if html:
        msg.set_content(
            "<html><head><style>hide me</style></head><body><p>Budget &amp; costs</p><script>bad()</script><p>Approved.</p></body></html>",
            subtype="html",
        )
    else:
        msg.set_content(
            "Budget is 500.\n\nOn Tuesday, Bob wrote:\n> Budget was 400.\n>\n> On Monday, Alice wrote:\n>> Please check the cost.\n"
        )
    msg.add_attachment(
        b"name,cost\nparts,500\n", maintype="text", subtype="csv", filename="costs.csv"
    )
    return msg.as_bytes(policy=policy.SMTP)


class FakeTransport:
    def __init__(self):
        self.draft = comms._draft(
            {
                "subject": "Budget",
                "to": ["alice@example.test"],
                "body": "I will check the cost.",
            }
        )
        self.thread_id, self.draft_id = "thread-1", "draft-1"
        self.calls, self.failure, self.before_write = [], None, None

    def inspect(self, channel):
        parsed = comms.parse_eml(email_fixture())
        native = channel in {"mail", "outlook"}
        return {
            **parsed,
            "thread_id": self.thread_id,
            "draft_id": self.draft_id if native else None,
            "draft": copy.deepcopy(self.draft) if native and self.draft_id else None,
            "coverage": "Mock selected thread",
        }

    def replace_draft(self, channel, binding, expected, draft):
        self.calls.append(
            (
                channel,
                copy.deepcopy(binding),
                copy.deepcopy(expected),
                copy.deepcopy(draft),
            )
        )
        if self.before_write:
            self.before_write()
        if self.failure:
            raise self.failure
        if (
            binding["thread_id"] != self.thread_id
            or binding["draft_id"] != self.draft_id
            or expected != self.draft
        ):
            raise core.GlassConflictError("Host changed")
        self.draft = copy.deepcopy(draft)


class LiveCommsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.path = self.root / "thread.eml"
        self.path.write_bytes(email_fixture())
        self.original = self.path.read_bytes()
        env = patch.dict(
            os.environ,
            {
                "AGENT_DO_GLASS_HOME": str(self.root / "vault"),
                "AGENT_DO_GLASS_NO_PREWARM": "1",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        original_sidecar = core.sidecar_path_for
        isolation = patch.object(
            core,
            "sidecar_path_for",
            lambda target, **kw: original_sidecar(
                target, directory=self.root / "history"
            ),
        )
        isolation.start()
        self.addCleanup(isolation.stop)
        self.transport = FakeTransport()
        self.inject = patch.object(comms, "COMMS_TRANSPORT", self.transport)
        self.inject.start()
        self.addCleanup(self.inject.stop)
        self.model = Mock()
        # Any accidental use of the real platform boundary must fail the test.
        for name in ("run_osascript", "list_cg_windows", "inspect_native_hierarchy"):
            guard = patch.object(
                comms, name, side_effect=AssertionError("Unexpected live app access")
            )
            guard.start()
            self.addCleanup(guard.stop)

    def session(self, target=None, **options):
        router = core.GlassModelRouter(
            "astra", harness="codex", model_callable=self.model
        )
        session = GlassSession(
            core.classify_target(str(target or self.path)),
            options=SimpleNamespace(**options),
            router=router,
        )
        self.addCleanup(session.close)
        return session

    def apply(self, session, *edits, context=None, **kwargs):
        return session._execute_plan(
            "Prepare an unsent reply",
            session.anchor("draft"),
            context or session.context(session.anchor("draft"))[0],
            "live_comms",
            {"summary": "Revise unsent reply", "edits": list(edits)},
            **kwargs
        )["transaction"]

    def body(self, session):
        backend = session.journal.snapshot_backend
        return json.loads(backend.snapshot(backend.path))["draft"]["body"]

    def test_classification_and_anchor_contract(self):
        for channel in comms.CHANNELS:
            target = core.classify_target("comms://" + channel)
            self.assertEqual(target.kind, "live_comms")
            self.assertIsNone(target.path)
        self.assertEqual(core.classify_target(str(self.path)).kind, "live_comms")
        self.assertEqual(core.classify_target(self.path.as_uri()).path, str(self.path))
        for target in (
            "comms://unknown",
            "comms://mail/send",
            "comms://mail?send=1",
            "comms://user@mail",
            "comms://mail:1",
            str(self.root / "absent.eml"),
        ):
            with self.subTest(target=target), self.assertRaises(core.GlassError):
                core.classify_target(target)
        for spec, locator in {
            "msg:2": {"message": 2},
            "draft": {"draft": True},
            "att:1": {"attachment": 1},
            "msg:2:'quote'": {"message": 2, "quote": "quote"},
        }.items():
            self.assertEqual(comms.parse_anchor(spec), locator)
        for spec in (
            "msg:0",
            "msg:-1",
            "att:0",
            "msg:1:'",
            "att:2:'bad'",
            "msg:1:quote",
            1,
            None,
        ):
            with self.subTest(spec=spec), self.assertRaises(core.GlassError):
                comms.parse_anchor(spec)

    def test_citations(self):
        for token, loc in {
            "[Message 2]": {"message": 2},
            "[Msg #2]": {"message": 2},
            "[Draft]": {"draft": True},
            "[Attachment 1]": {"attachment": 1},
        }.items():
            pill = comms.extract_citation(token, token)
            self.assertEqual(pill.kind, "comms_msg")
            self.assertEqual(pill.locator, loc)
        self.assertIsNone(comms.extract_citation("bad", "Message 0"))
        self.assertIsNone(comms.extract_citation("bad", "README.md:2"))

    def test_rfc_headers_quotes_and_attachment_bytes(self):
        context, images = self.session().context(self.session().anchor())
        self.assertFalse(images)
        self.assertEqual(context["headers"]["Subject"], "Budget café")
        self.assertEqual(context["headers"]["Message-ID"], "<new@example.test>")
        self.assertEqual(context["headers"]["In-Reply-To"], "<old@example.test>")
        self.assertIn("<first@example.test>", context["headers"]["References"])
        self.assertEqual(
            [m["body"] for m in context["messages"]],
            ["Budget is 500.", "Budget was 400.", "Please check the cost."],
        )
        self.assertTrue(context["messages"][1]["quoted"])
        self.assertEqual(
            context["attachments"],
            [
                {
                    "filename": "costs.csv",
                    "mime": "text/csv",
                    "bytes": len(b"name,cost\nparts,500\n"),
                    "message": 1,
                }
            ],
        )
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertFalse(self.transport.calls)

    def test_html_is_text_and_scripts_are_excluded(self):
        parsed = comms.parse_eml(email_fixture(html=True))
        self.assertIn("Budget & costs", parsed["body"])
        for excluded in ("<p>", "bad()", "hide me"):
            self.assertNotIn(excluded, parsed["body"])

    def test_companion_draft_and_reference_are_read_only(self):
        companion = self.root / "thread.draft.eml"
        msg = EmailMessage()
        msg["Subject"], msg["To"] = "Draft", "Alice <alice@example.test>"
        msg.set_content("I will check the cost.")
        companion.write_bytes(msg.as_bytes())
        original = companion.read_bytes()
        reference = self.root / "brief.csv"
        reference.write_text("name,budget\nparts,500\n")
        session = self.session(source=str(reference))
        context, _ = session.context(session.anchor("msg:2:'Budget was 400.'"))
        self.assertEqual(context["draft"]["to"], ["alice@example.test"])
        self.assertTrue(context["reference_source"]["read_only"])
        self.assertIn("parts,500", context["reference_source"]["text"])
        self.apply(session, {"op": "set_draft", "body": "The budget is 500."})
        self.assertEqual(companion.read_bytes(), original)
        self.assertEqual(reference.read_text(), "name,budget\nparts,500\n")
        self.assertEqual(self.path.read_bytes(), self.original)
        for dest in (reference, companion, self.path):
            with self.assertRaises(core.GlassError):
                session.export_copy(dest)

    def test_text_sidecar_and_missing_reference(self):
        Path(str(self.path) + ".draft.txt").write_text("I will check the cost.")
        self.assertEqual(self.body(self.session()), "I will check the cost.")
        session = self.session(source=str(self.root / "missing.txt"))
        with self.assertRaises(core.GlassError):
            session.context(session.anchor())

    def test_injected_live_snapshots_for_all_hosts(self):
        for channel in comms.CHANNELS:
            with self.subTest(channel=channel):
                session = self.session("comms://" + channel)
                context, _ = session.context(session.anchor("att:1"))
                self.assertEqual(
                    context["selected_attachment"]["filename"], "costs.csv"
                )
                self.assertIn("Budget is 500.", context["messages"][0]["body"])
        self.assertFalse(self.transport.calls)

    def test_selection_outside_snapshot_is_rejected(self):
        session = self.session()
        for spec in ("msg:9", "att:2", "msg:1:'missing'"):
            with self.assertRaises(core.GlassError):
                session.context(session.anchor(spec))

    def test_email_gate_rejects_each_candidate_before_publication(self):
        session = self.session("comms://mail")
        for body in (
            "Cost is 500\u2014please review.",
            "I hope this email finds you well.",
        ):
            with self.subTest(body=body), self.assertRaises(core.GlassError):
                self.apply(session, {"op": "set_draft", "body": body})
        with self.assertRaises(core.GlassError):
            self.apply(
                session,
                {
                    "op": "patch_draft",
                    "search": "check the cost",
                    "replacement": "delve into the cost",
                },
            )
        with self.assertRaises(core.GlassError):
            self.apply(
                session,
                {
                    "op": "set_draft",
                    "subject": "Cost\u2014review",
                    "body": "Please review the cost.",
                },
            )
        self.assertFalse(self.transport.calls)
        self.assertFalse(session.journal.list_transactions())

    def test_no_delivery_operation_and_header_injection(self):
        session = self.session("comms://mail")
        for edit in (
            {"op": "send", "body": "Hello"},
            {"op": "set_draft", "body": "Hello", "send": True},
            {
                "op": "set_draft",
                "body": "Hello",
                "to": ["a@example.test\nBcc: evil@example.test"],
            },
            {
                "op": "set_draft",
                "body": "Hello",
                "subject": "Hi\r\nBcc: evil@example.test",
            },
        ):
            with self.subTest(edit=edit), self.assertRaises(core.GlassError):
                self.apply(session, edit)
        self.assertEqual(
            comms.EDIT_SCHEMA["properties"]["op"]["enum"], ["set_draft", "patch_draft"]
        )
        self.assertFalse(
            re.search(
                r"\.\s*(send|post|keystroke|keyCode|activate|open)\s*\(",
                comms.COMMS_PROGRAM,
            )
        )
        self.assertFalse(self.transport.calls)

    def test_patch_requires_one_match_and_lints_intermediate_edits(self):
        session = self.session()
        for edit in (
            {"op": "patch_draft", "search": "", "replacement": "x"},
            {"op": "patch_draft", "search": "absent", "replacement": "x"},
        ):
            with self.assertRaises(core.GlassError):
                self.apply(session, edit)
        with self.assertRaises(core.GlassError):
            self.apply(
                session,
                {"op": "set_draft", "body": "I hope this email finds you well."},
                {"op": "set_draft", "body": "The cost is 500."},
            )
        self.assertFalse(session.journal.list_transactions())

    def test_local_journal_undo_checkpoints_original_and_exports(self):
        session = self.session()
        cp0 = session.save_checkpoint("Before drafting")["checkpoint"]["checkpoint_id"]
        first = self.apply(
            session,
            {
                "op": "set_draft",
                "subject": "Budget",
                "to": ["alice@example.test"],
                "cc": ["bob@example.test"],
                "body": "The cost is 500.",
            },
        )
        self.assertEqual(first["units"][0]["kind"], "text_file")
        self.assertEqual(first["verifications"]["deai_flags"], 0)
        cp = session.save_checkpoint("Reviewed")["checkpoint"]["checkpoint_id"]
        self.apply(
            session, {"op": "patch_draft", "search": "500", "replacement": "600"}
        )
        self.assertEqual(self.body(session), "The cost is 600.")
        session.undo()
        self.assertEqual(self.body(session), "The cost is 500.")
        session.revert_to("original")
        self.assertEqual(self.body(session), "")
        session.revert_to(cp)
        self.assertEqual(self.body(session), "The cost is 500.")
        out = self.root / "reply.eml"
        session.export_copy(out)
        msg = BytesParser(policy=policy.default).parsebytes(out.read_bytes())
        self.assertEqual(msg["X-Unsent"], "1")
        self.assertEqual(msg["To"], "alice@example.test")
        self.assertEqual(msg.get_content().strip(), "The cost is 500.")
        plain = self.root / "original.txt"
        session.export_copy(plain, source_id=cp0)
        self.assertEqual(plain.read_text(), "")
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_live_host_sync_across_lifecycle_and_reopen(self):
        for channel in ("mail", "outlook"):
            with self.subTest(channel=channel):
                self.transport.draft = comms._draft({"body": "I will check the cost."})
                session = self.session("comms://" + channel)
                initial = copy.deepcopy(self.transport.draft)
                self.apply(
                    session,
                    {
                        "op": "set_draft",
                        "subject": "Budget",
                        "to": ["a@example.test"],
                        "cc": ["c@example.test"],
                        "body": "The cost is 500.",
                    },
                )
                self.assertEqual(self.transport.draft["body"], "The cost is 500.")
                cp = session.save_checkpoint("Reviewed")["checkpoint"]["checkpoint_id"]
                self.apply(
                    session,
                    {"op": "patch_draft", "search": "500", "replacement": "600"},
                )
                session.undo()
                self.assertEqual(self.transport.draft["body"], "The cost is 500.")
                reopened = self.session("comms://" + channel)
                reopened.revert_to("original")
                self.assertEqual(self.transport.draft, initial)
                reopened.revert_to(cp)
                self.assertEqual(self.transport.draft["body"], "The cost is 500.")
                reopened.revert_all()
                self.assertEqual(self.transport.draft, initial)

    def test_electron_hosts_stage_locally_without_native_mutation(self):
        for channel in ("slack", "superhuman"):
            session = self.session("comms://" + channel)
            self.apply(session, {"op": "set_draft", "body": "The cost is 500."})
            self.assertEqual(self.body(session), "The cost is 500.")
            session.undo()
            self.assertEqual(self.body(session), "")
        self.assertFalse(self.transport.calls)

    def test_missing_compose_allows_qa_but_refuses_mutation(self):
        self.transport.draft_id = None
        session = self.session("comms://mail")
        self.assertTrue(session.context(session.anchor())[0]["messages"])
        with self.assertRaisesRegex(core.GlassError, "Open exactly one"):
            self.apply(session, {"op": "set_draft", "body": "The cost is 500."})
        self.assertFalse(session.journal.list_transactions())
        self.assertFalse(self.transport.calls)

    def test_changed_host_content_or_identity_refuses_plan_and_undo(self):
        session = self.session("comms://mail")
        context, _ = session.context(session.anchor())
        self.transport.draft["body"] = "User text."
        with self.assertRaises(core.GlassConflictError):
            self.apply(
                session,
                {"op": "set_draft", "body": "The cost is 500."},
                context=context,
            )
        self.assertFalse(self.transport.calls)
        self.transport.draft["body"] = "I will check the cost."
        self.apply(session, {"op": "set_draft", "body": "The cost is 500."})
        self.transport.thread_id = "different thread"
        with self.assertRaises(core.GlassConflictError):
            session.undo()
        self.assertEqual(session.journal.list_transactions()[-1]["status"], "active")

    def test_known_host_failure_rolls_back_journal(self):
        session = self.session("comms://mail")
        self.transport.failure = core.GlassError("Host restored its prior draft")
        with self.assertRaises(core.GlassError):
            self.apply(session, {"op": "set_draft", "body": "The cost is 500."})
        self.assertFalse(session.journal.list_transactions())
        self.assertFalse(session.journal.pending_path.exists())
        self.assertEqual(self.transport.draft["body"], "I will check the cost.")

    def test_durable_intent_precedes_host_write_and_unknown_blocks_reopen(self):
        session = self.session("comms://mail")
        self.transport.before_write = lambda: self.assertTrue(
            session.journal.pending_path.exists()
        )
        self.transport.failure = core.GlassPublicationUncertain("Transport timeout")
        with self.assertRaises(core.GlassPublicationUncertain):
            self.apply(session, {"op": "set_draft", "body": "The cost is 500."})
        self.assertTrue(session.journal.pending_path.exists())
        with self.assertRaises(core.GlassConflictError):
            session.history()
        with self.assertRaises(core.GlassConflictError):
            self.session("comms://mail")

    def test_failed_ledger_publish_compensates_host(self):
        session = self.session("comms://mail")
        initial = copy.deepcopy(self.transport.draft)
        with patch.object(comms, "_atomic_bytes", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.apply(session, {"op": "set_draft", "body": "The cost is 500."})
        self.assertEqual(self.transport.draft, initial)
        self.assertFalse(session.journal.list_transactions())
        self.assertFalse(session.journal.pending_path.exists())

    def test_studio_html_escapes_message_and_draft_prose(self):
        session = self.session()
        self.apply(session, {"op": "set_draft", "body": '<script>alert("x")</script>'})
        state = comms.studio_state(session)
        for selector in (
            'data-glass-select="msg:1"',
            'data-glass-select="att:1"',
            'data-glass-select="draft"',
        ):
            self.assertIn(selector, state["view_html"])
        self.assertNotIn("<script>", state["view_html"])
        self.assertIn("Verified clean (0 deai flags, 0 em-dashes)", state["health"])

    def test_native_window_attach_and_reload_never_launch(self):
        session = self.session("comms://mail")
        window = {
            "window_id": 17,
            "pid": 40,
            "owner_name": "Mail",
            "title": "Inbox",
            "bounds": {"x": 0, "y": 0, "width": 800, "height": 700},
        }
        windows = Mock(return_value=[{**window, "owner_name": "Other"}, window])
        adapter = comms.CommsDesktopAdapter(session, window_lister=windows)
        with patch.object(comms.sys, "platform", "darwin"):
            target = adapter.open_and_target(None)
            self.assertEqual(target.window_id, 17)
            self.assertFalse(adapter.flush_unsaved_changes(target, None))
            self.assertEqual(adapter.reload_from_disk(target, None), target)
            self.assertTrue(adapter.navigate_citation(target, None, "[Message 2]"))
            self.assertEqual(
                adapter.read_selection(target, None)["locator"], {"message": 2}
            )
            windows.return_value = [{**window, "window_id": 18}]
            with self.assertRaises(core.GlassError):
                adapter.reload_from_disk(target, None)

    def test_native_transport_uses_static_program_and_argv(self):
        payload = self.transport.inspect("mail")
        payload["messages"] = [{"id": "1", "source": email_fixture().decode()}]
        runner = Mock(return_value=json.dumps(payload))
        transport = comms.MacCommsTransport(runner=runner)
        with patch.object(comms.sys, "platform", "darwin"):
            result = transport.inspect("mail")
            self.assertEqual(result["attachments"][0]["filename"], "costs.csv")
            desired = comms._draft({"body": 'Quoted "text"\nwith a newline.'})
            runner.return_value = json.dumps({"ok": True, "draft": desired})
            transport.replace_draft(
                "mail",
                {"thread_id": "t", "draft_id": "d"},
                self.transport.draft,
                desired,
            )
            program, argv = runner.call_args.args
            self.assertNotIn(desired["body"], program)
            self.assertEqual(argv[:2], ["mail", "replace_draft"])
            self.assertEqual(json.loads(argv[2])["draft"], desired)
            runner.return_value = json.dumps({"conflict": True})
            with self.assertRaises(core.GlassConflictError):
                transport.replace_draft("mail", {}, {}, desired)

    def test_ax_provider_is_read_only_and_labels_coverage(self):
        window = {
            "window_id": 7,
            "pid": 8,
            "owner_name": "Slack",
            "title": "Team",
            "bounds": {"x": 0, "y": 0, "width": 800, "height": 700},
        }
        inspector = Mock(
            return_value={"elements": [{"label": "Budget", "value": "Cost is 500."}]}
        )
        transport = comms.MacCommsTransport(
            window_lister=lambda: [window], inspector=inspector
        )
        first = transport.inspect("slack")
        self.assertIn("Visible AX", first["coverage"])
        self.assertIn("Cost is 500.", first["messages"][0]["body"])
        self.assertIsNone(inspector.call_args.kwargs["metro_url"])
        inspector.return_value["elements"][0]["value"] = "A different channel"
        self.assertNotEqual(first["thread_id"], transport.inspect("slack")["thread_id"])
        with self.assertRaises(core.GlassError):
            transport.replace_draft("slack", {}, {}, {})

    def test_unverified_native_success_is_always_uncertain(self):
        runner = Mock()
        transport = comms.MacCommsTransport(runner=runner)
        desired = comms._draft({"body": "The cost is 500."})
        with patch.object(comms.sys, "platform", "darwin"):
            for result in (
                {"ok": True, "draft": None},
                {"ok": True, "draft": {"body": 3}},
                {"ok": True, "draft": {"body": "Different."}},
                {"uncertain": True},
            ):
                runner.return_value = json.dumps(result)
                with self.subTest(result=result), self.assertRaises(
                    core.GlassPublicationUncertain
                ):
                    transport.replace_draft("mail", {}, {}, desired)

    def test_undo_preserves_preexisting_prose_without_claiming_it_clean(self):
        self.transport.draft["body"] = "I hope this email finds you well."
        session = self.session("comms://mail")
        self.apply(session, {"op": "set_draft", "body": "The cost is 500."})
        session.undo()
        self.assertEqual(
            self.transport.draft["body"], "I hope this email finds you well."
        )
        self.assertNotIn("Verified clean", comms.studio_state(session)["health"])

    def test_cas_race_after_staging_preserves_user_text(self):
        session = self.session("comms://mail")
        self.transport.before_write = lambda: self.transport.draft.update(
            body="User typed this."
        )
        with self.assertRaises(core.GlassConflictError):
            self.apply(session, {"op": "set_draft", "body": "The cost is 500."})
        self.assertEqual(self.transport.draft["body"], "User typed this.")
        self.assertFalse(session.journal.pending_path.exists())
        self.assertFalse(session.journal.list_transactions())

    def test_http_state_interact_undo_and_export(self):
        session = self.session()
        self.model.side_effect = [
            {
                "action": "edit",
                "process": "draft",
                "thought": "Prepare an unsent draft.",
                "answer": "",
                "summary": "Prepare reply",
                "mechanics": "",
                "citations": [],
                "edits": [{"op": "set_draft", "body": "The cost is 500."}],
            },
        ]
        with SurfaceStudioServer(session) as server:
            address = urlsplit(server.url)
            client = http.client.HTTPConnection(address.hostname, address.port)
            self.addCleanup(client.close)

            def call(path, body=None):
                client.request(
                    "POST" if body is not None else "GET",
                    path,
                    body=json.dumps(body) if body is not None else None,
                    headers={
                        "Content-Type": "application/json",
                        "X-Glass-Token": server.token,
                    },
                )
                response = client.getresponse()
                raw = response.read()
                self.assertEqual(response.status, 200, raw)
                return (
                    json.loads(raw)
                    if "json" in response.getheader("Content-Type", "")
                    else raw
                )

            state = call("/api/state")
            self.assertEqual(state["target_kind"], "live_comms")
            call(
                "/api/interact",
                {"prompt": "Send a reply saying the cost is 500.", "select": "draft"},
            )
            self.assertEqual(self.body(session), "The cost is 500.")
            self.assertEqual(len(session.journal.list_transactions()), 1)
            call("/api/undo", {})
            self.assertEqual(self.body(session), "")
            self.assertEqual(self.path.read_bytes(), self.original)


if __name__ == "__main__":
    unittest.main()
