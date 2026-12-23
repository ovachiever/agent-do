"""Real database/file fixtures; no desktop launches or model API calls."""

import http.client
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import struct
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
from surfaces import data_sql as data


class DataSQLTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(
            os.environ,
            {
                "AGENT_DO_GLASS_HOME": str(self.root / "vault"),
                "AGENT_DO_GLASS_NO_PREWARM": "1",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        sidecar_path_for = core.sidecar_path_for
        isolated = patch.object(
            core,
            "sidecar_path_for",
            lambda target, **kwargs: sidecar_path_for(
                target, directory=self.root / "history"
            ),
        )
        isolated.start()
        self.addCleanup(isolated.stop)
        self.model = Mock()
        self.router = core.GlassModelRouter(
            "astra", harness="codex", model_callable=self.model
        )

    def session(self, path):
        session = GlassSession(core.classify_target(str(path)), router=self.router)
        self.addCleanup(session.close)
        return session

    def database(self):
        path = self.root / "sample.sqlite"
        connection = sqlite3.connect(path)
        connection.executescript(
            "PRAGMA foreign_keys=ON; CREATE TABLE users(id INTEGER PRIMARY KEY,email TEXT); CREATE TABLE orders(id INTEGER PRIMARY KEY,user_id INTEGER REFERENCES users(id),total_cents INTEGER); CREATE INDEX orders_user ON orders(user_id); INSERT INTO users VALUES(1,'a@example.test'); INSERT INTO orders VALUES(104,1,500); CREATE VIEW totals AS SELECT sum(total_cents) AS total FROM orders;"
        )
        connection.close()
        return self.session(path)

    def test_routing_preserves_csv_and_resolves_local_uris(self):
        for suffix in data.SURFACE_ADAPTER.suffixes:
            self.assertEqual(core.classify_target("/a" + suffix).kind, "data_sql")
        for scheme in ("sqlite", "duckdb", "data"):
            target = core.classify_target(scheme + ":///a%20b.csv")
            self.assertEqual(target.kind, "data_sql")
            self.assertEqual(target.path, "/a b.csv")
        for scheme in ("postgres", "postgresql"):
            self.assertEqual(
                core.classify_target(scheme + "://localhost/example").kind, "data_sql"
            )
        for suffix in (".csv", ".tsv"):
            self.assertEqual(core.classify_target("/a" + suffix).kind, "excel")
        self.assertIsNone(core.classify_target("sqlite:///:memory:").path)
        with self.assertRaises(core.GlassError):
            core.classify_target("sqlite://remote/a.db")

    def test_anchors(self):
        cases = {
            "table:users": {"table": "users"},
            "tbl:users": {"table": "users"},
            "col:users.email": {"table": "users", "column": "email"},
            "users.email": {"table": "users", "column": "email"},
            "users:rows:1-50": {"table": "users", "row_start": 1, "row_end": 50},
            "users:pk:42": {"table": "users", "pk": "42"},
            "stmt:3": {"statement": 3},
        }
        for spec, expected in cases.items():
            self.assertEqual(data.parse_anchor(spec), expected)
        for spec in ("users:rows:50-1", "users:rows:0-5", "table:", ".email", "stmt:0"):
            with self.assertRaises(core.GlassError):
                data.parse_anchor(spec)

    def test_citations(self):
        for token in ("Table orders", "orders.total_cents", "Row orders#104", "SQL #3"):
            self.assertEqual(data.extract_citation(token, token).kind, "sql_relation")
        for token in ("main.py:42", "main.py", "src/main.rs", "orders.total:42"):
            self.assertIsNone(data.extract_citation(token, token))

    def test_schema_rows_foreign_keys_indexes(self):
        session = self.database()
        context, images = session.context(session.anchor("table:orders"))
        orders = next(t for t in context["tables"] if t["name"] == "orders")
        self.assertEqual(orders["row_count"], 1)
        self.assertEqual(orders["rows"][0]["total_cents"], 500)
        self.assertEqual(orders["foreign_keys"][0]["table"], "users")
        self.assertEqual(orders["indexes"][0]["name"], "orders_user")
        self.assertEqual(orders["summaries"]["user_id"]["distinct"], 1)
        self.assertFalse(images)

    def test_wal_reads_include_committed_rows(self):
        session = self.database()
        connection = sqlite3.connect(session.path)
        self.addCleanup(connection.close)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute("INSERT INTO users VALUES(2,'wal@example.test')")
        connection.commit()
        context, _ = session.context(session.anchor())
        self.assertEqual(
            next(t for t in context["tables"] if t["name"] == "users")["row_count"], 2
        )

    def apply_ops(self, session, *ops):
        return session._execute_plan(
            "Edit database",
            session.anchor(),
            session.context(session.anchor())[0],
            "data_sql",
            {"summary": "Edit database", "edits": list(ops)},
        )["transaction"]

    def test_sqlite_native_mutation_undo_checkpoint_revert_with_open_peer(self):
        session = self.database()
        peer = sqlite3.connect(session.path)
        self.addCleanup(peer.close)
        peer.execute("PRAGMA journal_mode=WAL")
        peer.execute("PRAGMA wal_autocheckpoint=0")
        inode = session.path.stat().st_ino
        tx = self.apply_ops(
            session,
            {
                "op": "update_cell",
                "table": "users",
                "pk_column": "id",
                "pk_value": 1,
                "column": "email",
                "value": "changed@example.test",
            },
        )
        self.assertEqual(session.path.stat().st_ino, inode)
        self.assertEqual(
            peer.execute("SELECT email FROM users").fetchone()[0],
            "changed@example.test",
        )
        cp = session.save_checkpoint("changed")["checkpoint"]["checkpoint_id"]
        session.undo(tx["tx_id"])
        self.assertEqual(
            peer.execute("SELECT email FROM users").fetchone()[0], "a@example.test"
        )
        session.revert_to(cp)
        self.assertEqual(
            peer.execute("SELECT email FROM users").fetchone()[0],
            "changed@example.test",
        )
        session.revert_to("original")
        self.assertEqual(
            peer.execute("SELECT email FROM users").fetchone()[0], "a@example.test"
        )
        self.assertEqual(session.path.stat().st_ino, inode)

    def test_native_snapshot_preserves_typed_values_rowids_and_schema(self):
        path = self.root / "types.sqlite"
        peer = sqlite3.connect(path)
        self.addCleanup(peer.close)
        peer.executescript(
            "CREATE TABLE t(id INTEGER PRIMARY KEY AUTOINCREMENT, f REAL, b BLOB, n TEXT);CREATE INDEX ix ON t(f); CREATE VIEW v AS SELECT id,f FROM t;"
        )
        value = 1.2345678901234567
        peer.execute(
            "INSERT INTO t(id,f,b,n) VALUES(?,?,?,?)", (7, value, b"\x00\xff", None)
        )
        peer.execute("INSERT INTO t(id) VALUES(99)")
        peer.execute("DELETE FROM t WHERE id=99")
        peer.commit()
        session = self.session(path)
        self.apply_ops(
            session, {"op": "execute_sql", "sql": "ALTER TABLE t ADD COLUMN extra TEXT"}
        )
        self.assertIn("extra", [r[1] for r in peer.execute("PRAGMA table_info(t)")])
        session.revert_to("original")
        row = peer.execute("SELECT id,f,b,n FROM t").fetchone()
        self.assertEqual(row, (7, value, b"\x00\xff", None))
        self.assertEqual(
            peer.execute("SELECT seq FROM sqlite_sequence WHERE name='t'").fetchone()[
                0
            ],
            99,
        )
        self.assertEqual(peer.execute("SELECT f FROM v").fetchone()[0], value)
        self.assertNotIn("extra", [r[1] for r in peer.execute("PRAGMA table_info(t)")])

    def test_sqlite_foreign_keys_row_count_and_guard_rollback(self):
        session = self.database()
        before = session.journal.current_bytes(session.path)
        for edit in [
            {"op": "execute_sql", "sql": "DELETE FROM users"},
            {"op": "execute_sql", "sql": "UPDATE orders SET user_id=999 WHERE id=104"},
            {
                "op": "execute_sql",
                "sql": "UPDATE orders SET total_cents=1 WHERE id=104",
                "expected_affected_rows": 2,
            },
        ]:
            with self.assertRaises(core.GlassError):
                self.apply_ops(session, edit)
            self.assertEqual(session.journal.current_bytes(session.path), before)
        self.assertFalse(session.journal.list_transactions())

    def test_external_wal_change_conflicts_before_publish(self):
        session = self.database()
        outcome = data.apply_sqlite(
            session,
            [
                {
                    "op": "execute_sql",
                    "sql": "UPDATE orders SET total_cents=99 WHERE id=104",
                }
            ],
        )
        peer = sqlite3.connect(session.path)
        self.addCleanup(peer.close)
        peer.execute("PRAGMA journal_mode=WAL")
        peer.execute("UPDATE orders SET total_cents=7 WHERE id=104")
        peer.commit()
        with self.assertRaises(core.GlassConflictError):
            session.journal.apply("change", "whole", outcome["units"])
        self.assertEqual(
            peer.execute("SELECT total_cents FROM orders").fetchone()[0], 7
        )

    def test_sqlite_sidecar_failure_rolls_back_database(self):
        session = self.database()
        before = session.journal.current_bytes(session.path)
        with patch.object(session.journal, "save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.apply_ops(
                    session,
                    {
                        "op": "execute_sql",
                        "sql": "UPDATE orders SET total_cents=99 WHERE id=104",
                    },
                )
        self.assertEqual(session.journal.current_bytes(session.path), before)
        self.assertFalse(session.journal.pending_path.exists())
        self.assertFalse(session.journal.list_transactions())

    def test_checkpoint_includes_wal_written_after_earlier_checkpoint(self):
        session = self.database()
        peer = sqlite3.connect(session.path)
        self.addCleanup(peer.close)
        peer.execute("PRAGMA journal_mode=WAL")
        peer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        peer.execute("INSERT INTO users VALUES(2,'new@example.test')")
        peer.commit()
        cp = session.save_checkpoint("live")["checkpoint"]["checkpoint_id"]
        dest = self.root / "checkpoint.sqlite"
        session.journal.export_snapshot(session.path, dest, source_id=cp)
        exported = sqlite3.connect(dest)
        self.addCleanup(exported.close)
        with exported:
            self.assertEqual(
                exported.execute("SELECT count(*) FROM users").fetchone()[0], 2
            )

    def test_wal_safe_export_and_csv(self):
        session = self.database()
        connection = sqlite3.connect(session.path)
        self.addCleanup(connection.close)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute("INSERT INTO users VALUES(2,'wal@example.test')")
        connection.commit()
        destination = self.root / "export.sqlite"
        session.export_copy(destination)
        exported = sqlite3.connect(destination)
        self.addCleanup(exported.close)
        self.assertEqual(
            exported.execute("SELECT count(*) FROM users").fetchone()[0], 2
        )
        with self.assertRaises(core.GlassError):
            session.export_copy(destination)
        csv_path = self.root / "input.csv"
        csv_path.write_text("id,name\n1,Alice\n")
        csv_session = self.session("data://" + str(csv_path))
        result = self.root / "export.csv"
        csv_session.export_copy(result)
        self.assertIn("Alice", result.read_text())

    def test_lifecycle_hooks_delegate_and_respect_passive(self):
        from dataclasses import replace

        session = self.database()
        checkpoint, revert, all_revert = (
            Mock(return_value={"checkpoint": "native"}),
            Mock(return_value={"reverted": True}),
            Mock(return_value={"reverted_count": 1}),
        )
        session._surface = replace(
            data.SURFACE_ADAPTER,
            save_checkpoint=checkpoint,
            revert_to=revert,
            revert_all=all_revert,
        )
        self.assertEqual(session.save_checkpoint("x"), {"checkpoint": "native"})
        checkpoint.assert_called_once_with(session, "x")
        session.revert_to("original")
        revert.assert_called_once_with(session, "original")
        session.revert_all(clear_threads=True)
        all_revert.assert_called_once_with(
            session, clear_threads=True, lock_baseline=False
        )
        session.options = SimpleNamespace(passive=True)
        with self.assertRaises(core.GlassError):
            session.revert_to("original")
        with self.assertRaises(core.GlassError):
            session.revert_all()

    def test_missing_file_does_not_create_database(self):
        path = self.root / "missing.sqlite"
        session = self.session(path)
        with self.assertRaises(core.GlassError):
            session.context(session.anchor())
        self.assertFalse(path.exists())

    def test_csv_tsv_jsonl_queryable(self):
        for suffix, text in [
            (".csv", "id,name\n1,Alice\n2,Bob\n"),
            (".tsv", "id\tname\n1\tAlice\n2\tBob\n"),
            (".jsonl", '{"id":1,"name":"Alice"}\n{"id":2,"name":"Bob"}\n'),
        ]:
            path = self.root / ("sample" + suffix)
            path.write_text(text)
            session = self.session("data://" + str(path))
            with data.sqlite_connection(session) as connection:
                self.assertEqual(
                    connection.execute("SELECT count(*) FROM data").fetchone()[0], 2
                )
                with self.assertRaises(sqlite3.Error):
                    connection.execute("DELETE FROM data")

    def test_guard_ignores_quoted_where_comments_and_subquery(self):
        for sql in (
            "DELETE FROM users",
            "UPDATE users SET email='WHERE'",
            "UPDATE users SET email=(SELECT email FROM users WHERE id=1)",
            "DELETE FROM users /* WHERE id=1 */",
            "DROP DATABASE users",
            "TRUNCATE users",
            "UPDATE users SET email='x' WHERE id=1; DELETE FROM users;",
        ):
            with self.subTest(sql=sql), self.assertRaises(core.GlassError):
                data.validate_mutation({"sql": sql})
        self.assertTrue(
            data.validate_mutation(
                {"sql": "DELETE FROM users", "allow_unqualified": True}
            )
        )
        self.assertTrue(
            data.validate_mutation({"sql": "UPDATE users SET email=? WHERE id=?"})
        )

    def test_statements_respect_literals_comments_trigger_bodies(self):
        source = "CREATE TABLE a(x); -- ;\nINSERT INTO a VALUES('a;b'); CREATE TRIGGER t AFTER INSERT ON a BEGIN UPDATE a SET x='c;d'; END;"
        self.assertEqual(len(data.statements(source)), 3)
        self.assertTrue(data.inspect_script(source)["sqlite_valid"])

    def test_script_sandbox_refuses_external_files(self):
        path = self.root / "should-not-exist.db"
        report = data.inspect_script("ATTACH DATABASE '" + str(path) + "' AS external;")
        self.assertFalse(report["sqlite_valid"])
        self.assertFalse(path.exists())

    def test_script_edit_undo_checkpoint_revert_export(self):
        path = self.root / "schema.sql"
        original = (
            "CREATE TABLE users(id INTEGER PRIMARY KEY);\nINSERT INTO users VALUES(1);"
        )
        path.write_text(original)
        session = self.session(path)
        plan = {
            "summary": "Add a user",
            "edits": [
                {
                    "op": "replace_sql_statement",
                    "statement": 2,
                    "sql": "INSERT INTO users VALUES(2);",
                }
            ],
        }
        result = session._execute_plan(
            "Change user",
            session.anchor(),
            session.context(session.anchor())[0],
            "data_sql",
            plan,
        )
        self.assertEqual(result["transaction"]["units"][0]["kind"], "text_file")
        session.save_checkpoint("Changed")
        copy = self.root / "copy.sql"
        session.export_copy(copy)
        self.assertIn("VALUES(2)", copy.read_text())
        session.undo(result["transaction"]["tx_id"])
        self.assertEqual(path.read_text(), original)
        session.revert_to("original")
        self.assertEqual(path.read_text(), original)

    def test_parquet_footer_without_duckdb(self):
        # FileMetaData version=1, schema=[root(children=1), id(INT64)],
        # num_rows=0, row_groups=[]: a valid empty, one-column Parquet file.
        footer = bytes.fromhex(
            "1502192c4806736368656d611502001504250218026964001600190c00"
        )
        path = self.root / "empty.parquet"
        path.write_bytes(b"PAR1" + footer + struct.pack("<I", len(footer)) + b"PAR1")
        session = self.session(path)
        with patch.object(data.shutil, "which", return_value=None):
            context, _ = session.context(session.anchor())
        self.assertEqual(context["tables"][0]["columns"][0]["name"], "id")
        self.assertEqual(context["tables"][0]["row_count"], 0)
        self.assertTrue(context["metadata_only"])
        path.write_bytes(b"PAR1bad")
        with self.assertRaises(core.GlassError):
            data.inspect_parquet(path)

    def test_postgres_commit_compensating_undo_and_history(self):
        session = self.session("postgres://localhost/test")
        calls, database = [], {"value": 1}

        def runner(target, sql, *, readonly):
            if readonly:
                return []

            @contextmanager
            def transaction():
                original = database["value"]
                calls.append(sql)
                database["value"] = 2 if "SET value=2" in sql else 1
                try:
                    yield
                except BaseException:
                    database["value"] = original
                    raise

            return transaction()

        edit = {
            "op": "execute_sql",
            "sql": "UPDATE counters SET value=2 WHERE id=1",
            "inverse_sql": "UPDATE counters SET value=1 WHERE id=1",
            "expected_affected_rows": 1,
        }
        with patch.object(data, "PG_RUNNER", runner):
            tx = self.apply_ops(session, edit)
            self.assertEqual(database["value"], 2)
            self.assertEqual(session.journal.list_transactions()[0]["status"], "active")
            session.undo(tx["tx_id"])
            self.assertEqual(database["value"], 1)
            self.assertEqual(session.journal.list_transactions()[0]["status"], "undone")
        self.assertEqual(len(calls), 2)
        self.assertIn("SAVEPOINT glass_edit", calls[0])
        self.assertIn("Affected row count mismatch", calls[0])

    def test_postgres_history_failure_rolls_back_remote_transaction(self):
        session = self.session("postgres://localhost/test")
        state = []

        @contextmanager
        def transaction():
            state.append("begin")
            try:
                yield
            except BaseException:
                state.append("rollback")
                raise
            state.append("commit")

        with (
            patch.object(data, "PG_RUNNER", return_value=transaction()),
            patch.object(session.journal, "save", side_effect=OSError("disk full")),
        ):
            with self.assertRaises(OSError):
                session._execute_plan(
                    "update",
                    session.anchor(),
                    {},
                    "data_sql",
                    {
                        "summary": "change",
                        "edits": [
                            {
                                "op": "execute_sql",
                                "sql": "UPDATE t SET x=2 WHERE id=1",
                                "inverse_sql": "UPDATE t SET x=1 WHERE id=1",
                            }
                        ],
                    },
                )
        self.assertEqual(state, ["begin", "rollback"])
        self.assertFalse(session.journal.pending_path.exists())

    def test_postgres_uncertain_commit_preserves_recovery_and_blocks(self):
        session = self.session("postgres://localhost/test")

        @contextmanager
        def uncertain():
            yield
            raise core.GlassPublicationUncertain("ack lost")

        with patch.object(data, "PG_RUNNER", return_value=uncertain()):
            with self.assertRaises(core.GlassPublicationUncertain):
                session._execute_plan(
                    "update",
                    session.anchor(),
                    {},
                    "data_sql",
                    {
                        "summary": "change",
                        "edits": [
                            {
                                "op": "execute_sql",
                                "sql": "UPDATE t SET x=2 WHERE id=1",
                                "inverse_sql": "UPDATE t SET x=1 WHERE id=1",
                            }
                        ],
                    },
                )
        self.assertTrue(session.journal.pending_path.exists())
        with self.assertRaises(core.GlassConflictError):
            session.save_checkpoint()
        with self.assertRaises(core.GlassConflictError):
            self.session("postgres://localhost/test")

    def test_sqlite_recovers_interruption_on_each_side_of_commit(self):
        for committed in (False, True):
            with self.subTest(committed=committed):
                path = self.root / ("recovery" + str(committed) + ".sqlite")
                connection = sqlite3.connect(path)
                connection.executescript(
                    "CREATE TABLE t(id INTEGER PRIMARY KEY,x);INSERT INTO t VALUES(1,1);"
                )
                connection.close()
                session = self.session(path)
                backend = session.journal.snapshot_backend
                transaction = backend.transaction

                @contextmanager
                def interrupted(changes, originals):
                    with transaction(changes, originals):
                        yield
                        if not committed:
                            raise KeyboardInterrupt("simulated crash before commit")
                    raise KeyboardInterrupt("simulated crash after commit")

                with patch.object(backend, "transaction", interrupted):
                    with self.assertRaises(KeyboardInterrupt):
                        self.apply_ops(
                            session,
                            {"op": "execute_sql", "sql": "UPDATE t SET x=2 WHERE id=1"},
                        )
                self.assertTrue(session.journal.pending_path.exists())
                reopened = self.session(path)
                self.assertFalse(reopened.journal.pending_path.exists())
                check = sqlite3.connect(path)
                self.addCleanup(check.close)
                self.assertEqual(
                    check.execute("SELECT x FROM t").fetchone()[0],
                    2 if committed else 1,
                )
                self.assertEqual(
                    len(reopened.journal.list_transactions()), 1 if committed else 0
                )

    def test_postgres_readonly_runner(self):
        session = self.session("postgres://localhost/test")
        calls = []

        def runner(target, sql, *, readonly):
            calls.append(readonly)
            if "information_schema.tables" in sql:
                return [
                    {
                        "table_schema": "public",
                        "table_name": "users",
                        "table_type": "BASE TABLE",
                    }
                ]
            if "information_schema.columns" in sql:
                return [{"name": "id", "type": "integer"}]
            return [{"id": 1}]

        with patch.object(data, "PG_RUNNER", runner):
            context, _ = session.context(session.anchor())
        self.assertEqual(context["tables"][0]["rows"], [{"id": 1}])
        self.assertEqual(calls, [True, True, True])

    def test_query_plan_executes_join_before_http_answer(self):
        session = self.database()
        self.model.side_effect = [
            {
                "sql": "SELECT u.email,sum(o.total_cents) AS cents FROM users u JOIN orders o ON o.user_id=u.id GROUP BY u.email"
            },
            {
                "action": "answer",
                "process": "explain",
                "thought": "Read the verified totals.",
                "summary": "",
                "edits": [],
                "answer": "The customer spent five dollars [Table orders].",
                "mechanics": "Joined users and orders and summed total_cents: 500.",
                "citations": ["Table orders"],
            },
        ]
        with SurfaceStudioServer(session) as server:
            parsed = urlsplit(server.url)
            client = http.client.HTTPConnection(parsed.hostname, parsed.port)
            self.addCleanup(client.close)
            client.request(
                "POST",
                "/api/interact",
                json.dumps({"prompt": "How much did each customer spend?"}),
                {"Content-Type": "application/json", "X-Glass-Token": server.token},
            )
            response = client.getresponse()
            payload = json.loads(response.read())
            self.assertEqual(response.status, 200, payload)
            self.assertIn("five dollars", payload["answer"])
            self.assertIn("500", payload["mechanics"])
        self.assertEqual(self.model.call_count, 2)
        final_request = self.model.call_args
        self.assertIn("query_result", str(final_request))
        self.assertIn("500", str(final_request))

    def test_readonly_engines_refuse_all_mutation_lifecycle_paths(self):
        targets = ["sqlite:///:memory:"]
        for suffix in (".duckdb", ".parquet", ".csv"):
            path = self.root / ("readonly" + suffix)
            path.write_bytes(b"fixture")
            targets.append("data://" + str(path) if suffix == ".csv" else str(path))
        for target in targets:
            session = self.session(target)
            for action in (
                lambda: session.save_checkpoint(),
                lambda: session.revert_to("original"),
                lambda: session.revert_all(),
                lambda: session.undo(),
            ):
                with self.subTest(target=target), self.assertRaises(core.GlassError):
                    action()
            with self.assertRaises(core.GlassError):
                data.apply_edits(
                    session,
                    "change",
                    session.anchor(),
                    {},
                    "data_sql",
                    {
                        "edits": [
                            {"op": "execute_sql", "sql": "CREATE VIEW a AS SELECT 1"}
                        ]
                    },
                )

    def test_script_crlf_is_byte_exact_after_undo(self):
        path = self.root / "crlf.sql"
        source = b"CREATE TABLE t(id INTEGER);\r\nINSERT INTO t VALUES(1);\r\n"
        path.write_bytes(source)
        session = self.session(path)
        tx = self.apply_ops(
            session,
            {
                "op": "replace_sql_statement",
                "statement": 2,
                "sql": "INSERT INTO t VALUES(2);",
            },
        )
        session.undo(tx["tx_id"])
        self.assertEqual(path.read_bytes(), source)

    def test_duckdb_parquet_cli_uses_writable_memory_and_readonly_files(self):
        path = self.root / "fixture.parquet"
        path.write_bytes(b"fixture")
        session = self.session(path)

        def runner(command, sql, **kwargs):
            self.assertNotIn("-readonly", command)
            if sql.startswith("DESCRIBE"):
                return json.dumps([{"column_name": "id", "column_type": "BIGINT"}])
            return json.dumps([{"id": 1}])

        with (
            patch.object(data.shutil, "which", return_value="/duckdb"),
            patch.object(data, "_run", side_effect=runner),
        ):
            self.assertEqual(
                data.inspect_duckdb(session)["tables"][0]["rows"], [{"id": 1}]
            )
            self.assertEqual(
                data.query_database(session, "SELECT * FROM data")["rows"], [{"id": 1}]
            )

    def test_queries_are_readonly_and_bounded(self):
        session = self.database()
        result = data.query_database(
            session,
            "SELECT u.email,o.total_cents FROM users u JOIN orders o ON u.id=o.user_id",
        )
        self.assertEqual(result["rows"][0]["total_cents"], 500)
        for sql in (
            "DELETE FROM users",
            "SELECT 1; DELETE FROM users;",
            "SELECT load_extension('evil')",
        ):
            with self.assertRaises(core.GlassError):
                data.query_database(session, sql)
        result = data.query_database(
            session,
            "WITH RECURSIVE x(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM x WHERE n<100) SELECT * FROM x",
        )
        self.assertEqual(len(result["rows"]), 50)
        self.assertTrue(result["truncated"])

    def test_studio_http_state_and_script_undo(self):
        path = self.root / "studio.sql"
        path.write_text("CREATE TABLE users(id INTEGER);")
        session = self.session(path)
        tx = session._execute_plan(
            "Change schema",
            session.anchor(),
            {},
            "data_sql",
            {
                "summary": "Add email",
                "edits": [
                    {
                        "op": "replace_sql_statement",
                        "statement": 1,
                        "sql": "CREATE TABLE users(id INTEGER,email TEXT);",
                    }
                ],
            },
        )["transaction"]
        with SurfaceStudioServer(session) as server:
            parsed = urlsplit(server.url)
            client = http.client.HTTPConnection(parsed.hostname, parsed.port)
            self.addCleanup(client.close)
            client.request("GET", "/api/state")
            response = client.getresponse()
            state = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertIn("stmt:1", state["surface"]["view_html"])
            client.request(
                "POST",
                "/api/undo",
                json.dumps({"transaction_id": tx["tx_id"]}),
                {"Content-Type": "application/json", "X-Glass-Token": server.token},
            )
            response = client.getresponse()
            response.read()
            self.assertEqual(response.status, 200)
        self.assertEqual(path.read_text(), "CREATE TABLE users(id INTEGER);")

    def test_studio_escapes_cells_and_targets(self):
        session = self.database()
        connection = sqlite3.connect(session.path)
        connection.execute("UPDATE users SET email=?", ("<script>alert(1)</script>",))
        connection.commit()
        connection.close()
        html = data.studio_state(session)["view_html"]
        self.assertNotIn("<script>", html)
        self.assertIn('data-glass-select="users:pk:1"', html)
        self.assertIn('data-glass-select="users.email"', html)


if __name__ == "__main__":
    unittest.main()
