"""Real PCM audio, portable container fixtures, journal and loopback contracts.

Model replies and injected backend replies are fixtures. No desktop launches,
installations or model API requests are performed.
"""

import http.client
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glass_core as core
from glass_session import GlassSession
from surfaces import SurfaceStudioServer
from surfaces import media_av as media


def wav(duration=4, rate=8000):
    buffer = io.BytesIO()
    samples = b"".join(
        struct.pack("<h", n % 30000) for n in range(round(duration * rate))
    )
    with wave.open(buffer, "wb") as writer:
        writer.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        writer.writeframes(samples)
    return buffer.getvalue(), samples


def mp4(duration=4, version=0, track=True):
    def box(kind, payload):
        return struct.pack(">I4s", 8 + len(payload), kind) + payload

    header = bytes([version, 0, 0, 0])
    header += bytes(16 if version else 8)
    header += struct.pack(">IQ" if version else ">II", 1000, round(duration * 1000))
    header += bytes(80)
    payload = box(b"mvhd", header)
    if track:
        tkhd = bytes(76) + struct.pack(">II", 320 << 16, 240 << 16)
        hdlr = bytes(8) + b"vide" + bytes(12)
        stsd = bytes(4) + struct.pack(">I", 1) + box(b"avc1", bytes(80))
        payload += box(
            b"trak",
            box(b"tkhd", tkhd)
            + box(
                b"mdia",
                box(b"hdlr", hdlr) + box(b"minf", box(b"stbl", box(b"stsd", stsd))),
            ),
        )
    return box(b"ftyp", b"isom" + bytes(4) + b"isom") + box(b"moov", payload)


SRT = "1\r\n00:00:00,500 --> 00:00:01,500\r\nAlpha\r\n\r\n2\r\n00:00:02,000 --> 00:00:03,500\r\nBeta\r\n"
VTT = "WEBVTT\n\nfirst\n00:00.500 --> 00:01.500 align:start\n<v Ada>Alpha</v>\n\nsecond\n00:02.000 --> 00:03.500\nBeta\n"


def plan(*edits):
    return {
        "action": "edit",
        "process": "restyle",
        "thought": "Updating the selected media.",
        "summary": "Updated media",
        "edits": list(edits),
        "answer": "",
        "mechanics": "",
        "citations": [],
    }


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        environment = patch.dict(
            os.environ,
            {
                "AGENT_DO_GLASS_HOME": str(self.root / "vault"),
                "AGENT_DO_GLASS_NO_PREWARM": "1",
            },
        )
        environment.start()
        self.addCleanup(environment.stop)
        self.model = Mock()
        self.router = core.GlassModelRouter(
            "astra", harness="codex", model_callable=self.model
        )

    def session(self, suffix=".wav", data=None):
        path = self.root / ("recording" + suffix)
        path.write_bytes(wav()[0] if data is None else data)
        session = GlassSession(core.classify_target(str(path)), router=self.router)
        session.model_router = Mock(return_value=self.router)
        self.addCleanup(session.close)
        return session

    def apply(self, session, *edits):
        self.model.return_value = plan(*edits)
        return session.apply("Update the selected media")

    def test_classification_anchor_and_citations(self):
        for suffix in media.SURFACE_ADAPTER.suffixes:
            self.assertEqual(
                core.classify_target("recording" + suffix).kind, "media_av"
            )
        for spec, locator in [
            ("01:24", {"start_sec": 84.0}),
            ("t:01:24-02:10", {"start_sec": 84.0, "end_sec": 130.0}),
            ("01:02:03.5", {"start_sec": 3723.5}),
            ("cue:4", {"cue": 4}),
            ("chapter:2", {"chapter": 2}),
        ]:
            self.assertEqual(core.parse_anchor_spec("media_av", spec), locator)
        for spec in (
            "-01:00",
            "01:75",
            "01:60:00",
            "01:24-01:24",
            "01:24-01:00",
            "1:2",
            "cue:0",
            "cue:-1",
            "chapter:0",
            "nan",
            "01:00-02:00-03:00",
        ):
            with self.subTest(spec=spec), self.assertRaises(core.GlassError):
                media.parse_anchor(spec)
        pills = core.extract_citations(
            "At [01:24], [01:24-02:10], [01:02:03], [01:02:03-01:04:00], [Cue 12]. Invalid [01:75] and [1:2]."
        )
        self.assertEqual(len(pills), 5)
        self.assertTrue(all(p["kind"] == "media_time" for p in pills))
        self.assertEqual(pills[-1]["locator"], {"cue": 12})
        self.assertEqual(media.timestamp(59.9999), "01:00")

    def test_portable_wav_metadata_and_truncation(self):
        session = self.session()
        with patch.object(media.shutil, "which", return_value=None):
            info = media.inspect_media(session.path)
            self.assertEqual(info["duration"], 4)
            self.assertEqual(info["sample_rate"], 8000)
            self.assertEqual((info["has_audio"], info["has_video"]), (True, False))
            session.path.write_bytes(session.path.read_bytes()[:-2])
            with self.assertRaisesRegex(core.GlassError, "Truncated"):
                media.inspect_media(session.path)

    def test_portable_mp4_both_duration_versions_and_bounds(self):
        with patch.object(media.shutil, "which", return_value=None):
            for version in (0, 1):
                session = self.session(".mp4", mp4(84.5, version))
                info = media.inspect_media(session.path)
                self.assertEqual(info["duration"], 84.5)
                self.assertEqual(info["has_video"], True)
                self.assertEqual(info["streams"][0]["width"], 320)
                self.assertEqual(info["streams"][0]["codec_name"], "avc1")
                self.assertFalse(info["metadata_complete"])
            for data in (mp4()[:-1], b"not an mp4", mp4(0)):
                session.path.write_bytes(data)
                with self.assertRaises(core.GlassError):
                    media.inspect_media(session.path)
            session.path.write_bytes(mp4(track=False))
            self.assertIsNone(media.inspect_media(session.path)["has_video"])

    def test_probe_streams_chapters_and_fail_closed(self):
        session = self.session(".webm", b"fixture")
        metadata = {
            "format": {"duration": "4"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "vp9",
                    "width": 320,
                    "height": 240,
                },
                {"codec_type": "audio", "codec_name": "opus", "sample_rate": "48000"},
            ],
            "chapters": [
                {"start_time": "0", "end_time": "2", "tags": {"title": "Opening"}}
            ],
        }
        with patch.object(media, "FFPROBE_RUNNER", return_value=metadata) as runner:
            info = media.inspect_media(session.path)
            self.assertEqual(info["chapters"][0]["title"], "Opening")
            self.assertTrue(info["has_audio"] and info["has_video"])
            self.assertIn("-show_chapters", runner.call_args.args[0])
        with patch.object(media.shutil, "which", return_value=None):
            with self.assertRaisesRegex(core.GlassError, "ffprobe"):
                media.inspect_media(session.path)
        for bad in (
            {},
            {"streams": [], "format": {"duration": 4}},
            {"streams": metadata["streams"], "format": {"duration": "nan"}},
        ):
            with patch.object(
                media, "FFPROBE_RUNNER", return_value=bad
            ), self.assertRaises(core.GlassError):
                media.inspect_media(session.path)

    def test_transcript_formats_speaker_and_selection(self):
        session = self.session()
        session.path.with_suffix(".en.srt").write_bytes(SRT.encode())
        context, pictures = session.context(session.anchor("cue:2"))
        self.assertEqual(context["selected_cues"][0]["text"], "Beta")
        self.assertEqual(context["selection"], {"start_sec": 2, "end_sec": 3.5})
        self.assertEqual(pictures, [])
        session.path.with_suffix(".vtt").write_text(VTT)
        context, _ = session.context(session.anchor("00:00-00:02"))
        self.assertEqual(context["cues"][0]["speaker"], "Ada")
        self.assertEqual(context["selected_cues"][0]["text"], "Alpha")
        parsed = media.parse_transcript(
            json.dumps(
                {
                    "segments": [
                        {"start": 0.5, "duration": 1, "text": "Alpha", "speaker": "Ada"}
                    ]
                }
            ),
            ".json",
        )
        self.assertEqual(parsed[0]["end_sec"], 1.5)
        for bad in (
            "1\n00:01:75 --> 00:02:00\nBad",
            "1\n00:02:00 --> 00:01:00\nBad",
            "broken",
        ):
            with self.assertRaises(core.GlassError):
                media.parse_transcript(bad, ".srt")
        with self.assertRaises(core.GlassError):
            session.context(session.anchor("cue:99"))
        with self.assertRaises(core.GlassError):
            session.context(session.anchor("00:05"))

    def test_frame_hook_and_default_time(self):
        session = self.session(".mp4", mp4())
        frame = b"\x89PNG\r\n\x1a\nfixture"
        with patch.object(media.shutil, "which", return_value=None), patch.object(
            media, "FRAME_EXTRACTOR", return_value=frame
        ) as extractor:
            _, pictures = session.context(session.anchor(), images=True)
            self.assertEqual(pictures, [frame])
            extractor.assert_called_with(session.path, 1.0)
            session.context(session.anchor("00:02"), images=True)
            extractor.assert_called_with(session.path, 2.0)
            extractor.return_value = b"not png"
            with self.assertRaises(core.GlassError):
                session.context(session.anchor(), images=True)

    def test_sample_accurate_trim_cut_and_exact_undo(self):
        original, samples = wav()
        session = self.session(data=original)
        with patch.object(media.shutil, "which", return_value=None):
            for op, expected in (
                ("trim_clip", samples[16000:48000]),
                ("cut_segment", samples[:16000] + samples[48000:]),
            ):
                tx = self.apply(session, {"op": op, "start_sec": 1, "end_sec": 3})[
                    "transaction"
                ]
                self.assertEqual(tx["units"][0]["kind"], "binary_artifact")
                with wave.open(str(session.path), "rb") as reader:
                    self.assertEqual(reader.readframes(reader.getnframes()), expected)
                self.assertTrue(tx["verifications"]["candidate_verified"])
                session.undo(tx["tx_id"])
                self.assertEqual(session.path.read_bytes(), original)

    def test_sync_captions_atomic_and_boundary_splitting(self):
        session = self.session()
        caption = session.path.with_suffix(".srt")
        caption.write_bytes(SRT.encode())
        original = session.path.read_bytes()
        tx = self.apply(
            session,
            {"op": "cut_segment", "start_sec": 1, "end_sec": 3, "sync_captions": True},
        )["transaction"]
        cues = media.parse_transcript(caption.read_text(), ".srt")
        self.assertEqual(
            [(c["start_sec"], c["end_sec"], c["text"]) for c in cues],
            [(0.5, 1, "Alpha"), (1, 1.5, "Beta")],
        )
        self.assertEqual(
            {u["kind"] for u in tx["units"]}, {"binary_artifact", "text_file"}
        )
        session.undo(tx["tx_id"])
        self.assertEqual(caption.read_bytes(), SRT.encode())
        self.assertEqual(session.path.read_bytes(), original)
        crossing = [{"index": 1, "start_sec": 0.5, "end_sec": 3.5, "text": "Across"}]
        self.assertEqual(
            [
                (c["start_sec"], c["end_sec"])
                for c in media._retime(crossing, [(0, 1), (3, 4)])
            ],
            [(0.5, 1), (1, 1.5)],
        )
        self.apply(
            session,
            {"op": "trim_clip", "start_sec": 1, "end_sec": 3, "sync_captions": True},
        )
        self.assertEqual(
            [
                (c["start_sec"], c["end_sec"])
                for c in media.parse_transcript(caption.read_text(), ".srt")
            ],
            [(0, 0.5), (1, 2)],
        )

    def test_caption_updates_and_created_file_undo(self):
        session = self.session()
        caption = session.path.with_suffix(".srt")
        caption.write_bytes(SRT.encode())
        tx = self.apply(
            session,
            {"op": "update_caption", "cue": 2, "text": "Gamma", "start_sec": 2.2},
        )["transaction"]
        self.assertEqual(tx["units"][0]["kind"], "text_file")
        self.assertEqual(
            media.parse_transcript(caption.read_text(), ".srt")[1]["start_sec"], 2.2
        )
        session.undo(tx["tx_id"])
        self.assertEqual(caption.read_bytes(), SRT.encode())
        tx = self.apply(
            session,
            {
                "op": "write_vtt",
                "cues": [{"start_sec": 0, "end_sec": 1, "text": "Welcome"}],
            },
        )["transaction"]
        vtt = session.path.with_suffix(".vtt")
        self.assertTrue(vtt.exists())
        session.undo(tx["tx_id"])
        self.assertFalse(vtt.exists())
        caption.unlink()
        tx = self.apply(
            session,
            {
                "op": "update_caption",
                "cue": 1,
                "text": "Welcome",
                "start_sec": 0,
                "end_sec": 1,
                "create": True,
            },
        )["transaction"]
        self.assertTrue(vtt.exists())
        session.undo(tx["tx_id"])
        self.assertFalse(vtt.exists())

    def test_prose_gate_and_invalid_edits_leave_everything_untouched(self):
        session = self.session()
        original = session.path.read_bytes()
        bad = [
            {
                "op": "write_vtt",
                "cues": [{"start_sec": 0, "end_sec": 1, "text": "Hello\u2014there"}],
            },
            {
                "op": "write_vtt",
                "cues": [
                    {
                        "start_sec": 0,
                        "end_sec": 1,
                        "text": "Delve into the vibrant tapestry.",
                    }
                ],
            },
            {"op": "cut_segment", "start_sec": 0, "end_sec": 4},
            {"op": "trim_clip", "start_sec": True, "end_sec": 2},
            {"op": "trim_clip", "start_sec": 0, "end_sec": float("nan")},
            {
                "op": "write_vtt",
                "cues": [{"start_sec": 0, "end_sec": 8, "text": "Too late"}],
            },
            {"op": "update_caption", "cue": 3, "text": "Missing"},
        ]
        for edit in bad:
            with self.subTest(edit=edit), self.assertRaises(core.GlassError):
                self.apply(session, edit)
            self.assertEqual(session.path.read_bytes(), original)
            self.assertEqual(session.journal.list_transactions(), [])
        with self.assertRaises(core.GlassError):
            self.apply(
                session, {"op": "trim_clip", "start_sec": 0, "end_sec": 2}, bad[0]
            )
        self.assertEqual(session.path.read_bytes(), original)
        self.assertFalse(session.path.with_suffix(".vtt").exists())

    def test_checkpoint_revert_original_and_companion_exports(self):
        session = self.session()
        caption = session.path.with_suffix(".vtt")
        caption.write_text(VTT)
        original = session.path.read_bytes()
        session.save_checkpoint("Before cuts")
        self.apply(
            session,
            {"op": "trim_clip", "start_sec": 0, "end_sec": 3, "sync_captions": True},
        )
        trimmed, trimmed_captions = session.path.read_bytes(), caption.read_bytes()
        checkpoint = session.save_checkpoint("Trimmed")["checkpoint"]["checkpoint_id"]
        self.apply(session, {"op": "update_caption", "cue": 1, "text": "Changed"})
        session.revert_to(checkpoint)
        self.assertEqual(caption.read_bytes(), trimmed_captions)
        self.assertEqual(session.path.read_bytes(), trimmed)
        for source_id, expected, expected_captions in (
            ("current", trimmed, trimmed_captions),
            ("original", original, VTT.encode()),
            (checkpoint, trimmed, trimmed_captions),
        ):
            dest = self.root / (source_id + ".wav")
            session.export_copy(dest, source_id=source_id)
            self.assertEqual(dest.read_bytes(), expected)
            self.assertEqual(dest.with_suffix(".vtt").read_bytes(), expected_captions)
        session.revert_to("original")
        self.assertEqual(session.path.read_bytes(), original)
        self.assertEqual(caption.read_bytes(), VTT.encode())

    def test_selective_caption_undo_preserves_unrelated_media_edit(self):
        session = self.session()
        session.path.with_suffix(".srt").write_bytes(SRT.encode())
        tx = self.apply(session, {"op": "update_caption", "cue": 1, "text": "Gamma"})[
            "transaction"
        ]
        self.apply(session, {"op": "trim_clip", "start_sec": 0, "end_sec": 3})
        trimmed = session.path.read_bytes()
        session.undo(tx["tx_id"])
        self.assertEqual(session.path.read_bytes(), trimmed)
        self.assertEqual(session.path.with_suffix(".srt").read_bytes(), SRT.encode())

    def test_mocked_compressed_edit_verifies_output_not_backend_success(self):
        session = self.session(".mp4", mp4())
        original = session.path.read_bytes()

        def runner(argv):
            self.assertNotIn(str(session.path), argv)
            self.assertIn("-filter_complex", argv)
            Path(argv[-1]).write_bytes(mp4(2))

        with patch.object(media.shutil, "which", return_value=None), patch.object(
            media, "FFMPEG_RUNNER", side_effect=runner
        ):
            tx = self.apply(session, {"op": "trim_clip", "start_sec": 1, "end_sec": 3})[
                "transaction"
            ]
            self.assertEqual(media.inspect_media(session.path)["duration"], 2)
            session.undo(tx["tx_id"])
            self.assertEqual(session.path.read_bytes(), original)
        for candidate in (b"", b"bad", mp4(3), mp4(2, track=False)):

            def bad_runner(argv):
                Path(argv[-1]).write_bytes(candidate)

            with patch.object(media.shutil, "which", return_value=None), patch.object(
                media, "FFMPEG_RUNNER", side_effect=bad_runner
            ), self.assertRaises(core.GlassError):
                self.apply(session, {"op": "trim_clip", "start_sec": 1, "end_sec": 3})
            self.assertEqual(session.path.read_bytes(), original)
        with patch.object(
            media.shutil, "which", return_value=None
        ), self.assertRaisesRegex(core.GlassError, "ffmpeg"):
            self.apply(session, {"op": "trim_clip", "start_sec": 1, "end_sec": 3})

    def test_stale_transcript_or_media_blocks_edit(self):
        session = self.session()
        caption = session.path.with_suffix(".vtt")
        caption.write_text(VTT)

        def change(*args, **kwargs):
            caption.write_text(VTT.replace("Beta", "External"))
            return plan({"op": "update_caption", "cue": 1, "text": "Gamma"})

        self.model.side_effect = change
        with self.assertRaises(core.GlassConflictError):
            session.apply("Update caption")
        self.assertEqual(session.journal.list_transactions(), [])
        self.assertIn("External", caption.read_text())

    def request(self, server, method, path, body=None, extra_headers=None):
        connection = http.client.HTTPConnection(
            "127.0.0.1", urlsplit(server.url).port, timeout=10
        )
        headers = {
            "Content-Type": "application/json",
            "X-Glass-Token": server.token,
            **(extra_headers or {}),
        }
        connection.request(
            method,
            path,
            body=json.dumps(body) if body is not None else None,
            headers=headers,
        )
        response = connection.getresponse()
        code, headers, data = (
            response.status,
            dict(response.getheaders()),
            response.read(),
        )
        connection.close()
        return (
            code,
            headers,
            (
                json.loads(data)
                if headers.get("Content-Type") == "application/json"
                else data
            ),
        )

    def test_loopback_state_range_transcript_interact_and_undo(self):
        session = self.session()
        original = session.path.read_bytes()
        session.path.with_suffix(".srt").write_bytes(SRT.encode())
        with SurfaceStudioServer(session) as server:
            status, _, state = self.request(server, "GET", "/api/state")
            self.assertEqual(status, 200)
            html = state["surface"]["view_html"]
            self.assertIn("<audio", html)
            self.assertIn('data-glass-select="00:00.500-00:01.500"', html)
            self.assertIn("glass:navigate-citation", state["surface"]["script"])
            status, headers, data = self.request(
                server,
                "GET",
                "/api/media?kind=media",
                extra_headers={"Range": "bytes=0-63"},
            )
            self.assertEqual(status, 206)
            self.assertEqual(data, original[:64])
            self.assertEqual(headers["Content-Range"], f"bytes 0-63/{len(original)}")
            status, headers, data = self.request(server, "GET", "/api/media?kind=vtt")
            self.assertEqual(status, 200)
            self.assertTrue(data.startswith(b"WEBVTT"))
            self.model.return_value = {
                "action": "answer",
                "process": "explain",
                "thought": "Reading the transcript.",
                "summary": "",
                "edits": [],
                "answer": "Alpha at [00:00.500].",
                "mechanics": "Read cue 1.",
                "citations": ["00:00.500"],
            }
            status, _, result = self.request(
                server,
                "POST",
                "/api/interact",
                {"prompt": "Explain", "select": "cue:1"},
            )
            self.assertEqual(status, 200, result)
            self.assertEqual(result["intent"], "ask")
            self.model.return_value = plan(
                {"op": "trim_clip", "start_sec": 0, "end_sec": 2}
            )
            status, _, result = self.request(
                server, "POST", "/api/interact", {"prompt": "Trim the clip"}
            )
            self.assertEqual(status, 200, result)
            self.assertEqual(media.inspect_media(session.path)["duration"], 2)
            status, _, result = self.request(server, "POST", "/api/undo", {})
            self.assertEqual(status, 200, result)
            self.assertEqual(session.path.read_bytes(), original)

    def test_studio_escapes_transcript_and_supports_video_chapters(self):
        session = self.session(".mp4", mp4())
        session.path.with_suffix(".vtt").write_text(
            VTT.replace("Alpha", '<img src=x onerror="alert(1)">')
        )
        with patch.object(media.shutil, "which", return_value=None):
            state = media.studio_state(session)
            self.assertIn("<video", state["view_html"])
            self.assertNotIn("<img src", state["view_html"])
            self.assertIn("&lt;img", state["view_html"])

    def test_player_refreshes_after_equal_duration_content_change(self):
        session = self.session()
        before = media.studio_state(session)["view_html"]
        content = bytearray(session.path.read_bytes())
        content[-1] ^= 1
        session.path.write_bytes(content)
        after = media.studio_state(session)["view_html"]
        self.assertNotEqual(before, after)
        self.assertEqual(media.inspect_media(session.path)["duration"], 4)

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"),
        "Real compressed-codec test requires ffmpeg and ffprobe",
    )
    def test_real_ffmpeg_trim_cut_and_frame(self):
        path = self.root / "recording.mp4"
        subprocess.run(
            [
                shutil.which("ffmpeg"),
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=64x48:rate=10:duration=4",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=4",
                "-c:v",
                "mpeg4",
                "-c:a",
                "aac",
                "-y",
                str(path),
            ],
            check=True,
            capture_output=True,
        )
        session = self.session(".mp4", path.read_bytes())
        original = session.path.read_bytes()
        _, pictures = session.context(session.anchor(), images=True)
        self.assertTrue(pictures[0].startswith(b"\x89PNG"))
        for op in ("trim_clip", "cut_segment"):
            tx = self.apply(session, {"op": op, "start_sec": 1, "end_sec": 3})[
                "transaction"
            ]
            info = media.inspect_media(session.path)
            self.assertAlmostEqual(info["duration"], 2, delta=0.15)
            self.assertTrue(info["has_audio"] and info["has_video"])
            subprocess.run(
                [
                    shutil.which("ffmpeg"),
                    "-v",
                    "error",
                    "-i",
                    str(session.path),
                    "-f",
                    "null",
                    "-",
                ],
                check=True,
                capture_output=True,
            )
            session.undo(tx["tx_id"])
            self.assertEqual(session.path.read_bytes(), original)

    def test_export_collision_and_corrupt_snapshot_do_not_publish_media(self):
        session = self.session()
        caption = session.path.with_suffix(".vtt")
        caption.write_text(VTT)
        cp = session.save_checkpoint("Original")["checkpoint"]
        dest = self.root / "copy.wav"
        dest.with_suffix(".vtt").write_text("Existing caption")
        with self.assertRaises(core.GlassError):
            session.export_copy(dest)
        self.assertFalse(dest.exists())
        self.assertEqual(dest.with_suffix(".vtt").read_text(), "Existing caption")
        dest = self.root / "corrupt.wav"
        Path(cp["files"][str(caption)]["blob_path"]).write_bytes(b"corrupt")
        with self.assertRaises(core.GlassError):
            session.export_copy(dest, source_id=cp["checkpoint_id"])
        self.assertFalse(dest.exists())

    @unittest.skipUnless(shutil.which("node"), "Studio script execution requires Node")
    def test_studio_script_executes_citation_seek_and_highlight(self):
        harness = (
            r"""
const assert=require('node:assert/strict');
const windowHandlers={},documentHandlers={};
const player={id:'glassMedia',readyState:1,currentTime:0};
let active=null, aria=null;
const row={dataset:{start:'84',end:'90'},classList:{toggle:(key,value)=>{active=value;}},setAttribute:(key,value)=>{aria=value;}};
global.window={addEventListener:(key,fn)=>{windowHandlers[key]=fn;}};
global.document={addEventListener:(key,fn)=>{documentHandlers[key]=fn;},getElementById:()=>player,querySelector:()=>row,querySelectorAll:()=>[row]};
"""
            + media.STUDIO_SCRIPT
            + r"""
let prevented=false;
windowHandlers['glass:navigate-citation']({detail:{kind:'media_time',locator:{start_sec:84}},preventDefault:()=>{prevented=true;}});
assert.equal(player.currentTime,84);assert.equal(prevented,true);
player.currentTime=0;
windowHandlers['glass:navigate-citation']({detail:{kind:'media_time',locator:{cue:1}},preventDefault:()=>{}});
assert.equal(player.currentTime,84);
documentHandlers.timeupdate({target:player});assert.equal(active,true);assert.equal(aria,'true');
player.currentTime=92;documentHandlers.timeupdate({target:player});assert.equal(active,false);
let loaded;player.readyState=0;player.addEventListener=(key,fn)=>{loaded=fn;};
windowHandlers['glass:navigate-citation']({detail:{kind:'media_time',locator:{start_sec:12}},preventDefault:()=>{}});
loaded();assert.equal(player.currentTime,12);
"""
        )
        subprocess.run(
            [shutil.which("node"), "-e", harness], check=True, capture_output=True
        )

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"),
        "Compressed containers require FFmpeg",
    )
    def test_real_compressed_container_matrix(self):
        for suffix in (".mp3", ".m4a", ".mov", ".m4v", ".webm"):
            with self.subTest(suffix=suffix):
                path = self.root / ("recording" + suffix)
                video = suffix in media.VIDEO_SUFFIXES
                argv = [shutil.which("ffmpeg"), "-v", "error", "-y"]
                if video:
                    argv += [
                        "-f",
                        "lavfi",
                        "-i",
                        "testsrc2=size=64x48:rate=10:duration=4",
                    ]
                argv += [
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=4",
                    str(path),
                ]
                subprocess.run(argv, check=True, capture_output=True)
                session = self.session(suffix, path.read_bytes())
                original = session.path.read_bytes()
                for op in ("trim_clip", "cut_segment"):
                    tx = self.apply(session, {"op": op, "start_sec": 1, "end_sec": 3})[
                        "transaction"
                    ]
                    info = media.inspect_media(session.path)
                    expected = (
                        2
                        if op == "trim_clip"
                        else tx["verifications"]["media_edits"][0]["expected_duration"]
                    )
                    self.assertAlmostEqual(info["duration"], expected, delta=0.15)
                    self.assertTrue(info["has_audio"])
                    self.assertEqual(info["has_video"], video)
                    subprocess.run(
                        [
                            shutil.which("ffmpeg"),
                            "-v",
                            "error",
                            "-i",
                            str(session.path),
                            "-f",
                            "null",
                            "-",
                        ],
                        check=True,
                        capture_output=True,
                    )
                    session.undo(tx["tx_id"])
                    self.assertEqual(session.path.read_bytes(), original)

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"),
        "Chapter codec test requires FFmpeg",
    )
    def test_real_chapters_retime_and_studio_chips(self):
        metadata = self.root / "chapters.ffmetadata"
        metadata.write_text(
            ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=2000\ntitle=Opening\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=2000\nEND=4000\ntitle=Closing\n"
        )
        path = self.root / "recording.mp4"
        subprocess.run(
            [
                shutil.which("ffmpeg"),
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=64x48:rate=10:duration=4",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=4",
                "-f",
                "ffmetadata",
                "-i",
                str(metadata),
                "-map",
                "0:v",
                "-map",
                "1:a",
                "-map_chapters",
                "2",
                str(path),
            ],
            check=True,
            capture_output=True,
        )
        session = self.session(".mp4", path.read_bytes())
        original = path.read_bytes()
        context, _ = session.context(session.anchor("chapter:2"))
        self.assertEqual(context["selection"], {"start_sec": 2, "end_sec": 4})
        self.assertIn(
            'data-glass-select="00:02"', media.studio_state(session)["view_html"]
        )
        self.assertTrue(any(s.get("is_chapter_track") for s in context["streams"]))
        for op in ("trim_clip", "cut_segment"):
            tx = self.apply(session, {"op": op, "start_sec": 1, "end_sec": 3})[
                "transaction"
            ]
            chapters = media.inspect_media(session.path)["chapters"]
            self.assertEqual(
                [(c["start_sec"], c["end_sec"], c["title"]) for c in chapters],
                [(0, 1, "Opening"), (1, 2, "Closing")],
            )
            session.undo(tx["tx_id"])
            self.assertEqual(session.path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
