"""Time-based media, transcript indexing and verified journal transactions.

FFPROBE_RUNNER(argv) returns probe JSON (or a CompletedProcess containing JSON).
FFMPEG_RUNNER(argv) writes the candidate named by argv[-1]. Neither edit hook
receives a live source path. FRAME_EXTRACTOR(path, seconds) returns PNG bytes.
Importing the adapter does not inspect files, start servers or invoke providers.
"""

from __future__ import annotations

import hashlib
from html import escape, unescape
import json
import math
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import wave

from glass_core import (
    ArtifactSnapshotUnit,
    CitationPill,
    GlassConflictError,
    GlassError,
    TextPatchUnit,
)
from surfaces import GlassSurfaceAdapter, lint_prose_delta

FFPROBE_RUNNER = None
FFMPEG_RUNNER = None
FRAME_EXTRACTOR = None
VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm"}
CAPTION_SUFFIXES = (".vtt", ".srt", ".en.vtt", ".en.srt", ".json")
TIMESTAMP = r"(?:\d+:)?\d{2}:\d{2}(?:\.\d+)?"


def _number(value):
    if isinstance(value, bool):
        raise GlassError("Expected finite nonnegative seconds")
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise GlassError("Expected finite nonnegative seconds") from exc
    if not math.isfinite(value) or value < 0:
        raise GlassError("Expected finite nonnegative seconds")
    return value


def _time(value):
    if not re.fullmatch(TIMESTAMP, value):
        raise GlassError("Use MM:SS or HH:MM:SS, optionally with fractional seconds")
    parts = value.split(":")
    seconds = float(parts[-1])
    if seconds >= 60 or (len(parts) == 3 and int(parts[-2]) >= 60):
        raise GlassError("Timestamp seconds and clock minutes must be below 60")
    return _number(sum(float(v) * 60**i for i, v in enumerate(reversed(parts))))


def _interval(start, end, duration=None):
    start, end = _number(start), _number(end)
    if end <= start or (duration is not None and end > duration):
        raise GlassError("Time range must be positive and within the media duration")
    return start, end


def parse_anchor(spec):
    match = re.fullmatch(r"(cue|chapter):([1-9]\d*)", spec)
    if match:
        return {match[1]: int(match[2])}
    parts = spec.removeprefix("t:").split("-")
    if len(parts) not in (1, 2):
        raise GlassError("Invalid media timestamp selection")
    start = _time(parts[0])
    if len(parts) == 1:
        return {"start_sec": start}
    start, end = _interval(start, _time(parts[1]))
    return {"start_sec": start, "end_sec": end}


def extract_citation(label, token):
    token = token.strip().removeprefix("[").removesuffix("]")
    match = re.fullmatch(r"Cue ([1-9]\d*)", token, re.I)
    if match:
        return CitationPill(label, "media_time", {"cue": int(match[1])})
    if not re.fullmatch(f"{TIMESTAMP}(?:-{TIMESTAMP})?", token):
        return None
    try:
        return CitationPill(label, "media_time", parse_anchor(token))
    except GlassError:
        return None


def timestamp(seconds, *, full=False, comma=False):
    ticks = round(_number(seconds) * 1000)
    hours, ticks = divmod(ticks, 3_600_000)
    minutes, ticks = divmod(ticks, 60_000)
    secs, millis = divmod(ticks, 1000)
    value = (
        f"{hours:02}:{minutes:02}:{secs:02}"
        if full or hours
        else f"{minutes:02}:{secs:02}"
    )
    if full or millis:
        value += ("," if comma else ".") + f"{millis:03}"
    return value


def _run(argv, hook=None):
    try:
        result = (
            hook(argv)
            if hook
            else subprocess.run(argv, capture_output=True, timeout=180)
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GlassError(f"Media backend failed: {argv[0]}") from exc
    if getattr(result, "returncode", 0):
        raise GlassError(f"Media backend rejected the input: {argv[0]}")
    return result


def _wav_info(path):
    try:
        with wave.open(str(path), "rb") as stream:
            frames, rate = stream.getnframes(), stream.getframerate()
            width, channels = stream.getsampwidth(), stream.getnchannels()
            remaining = frames
            while remaining:
                count = min(remaining, 65536)
                if len(stream.readframes(count)) != count * width * channels:
                    raise GlassError("Truncated WAV sample data")
                remaining -= count
        return {
            "duration": frames / rate,
            "streams": [
                {
                    "codec_type": "audio",
                    "codec_name": f"pcm_{width * 8}",
                    "sample_rate": rate,
                    "channels": channels,
                }
            ],
            "chapters": [],
            "frames": frames,
            "sample_rate": rate,
            "inspector": "wave",
        }
    except (wave.Error, EOFError, OSError, ZeroDivisionError) as exc:
        raise GlassError("Invalid PCM WAV file") from exc


def _mp4_info(path):
    """Bounded ISO-BMFF box walk: skip mdat, read movie/track headers only."""
    info = {
        "streams": [],
        "chapters": [],
        "inspector": "iso_bmff",
        "metadata_complete": False,
        "chapter_track_ids": [],
    }
    with path.open("rb") as source:

        def boxes(start, end, depth=0):
            if depth > 12:
                raise GlassError("MP4 box nesting exceeds inspection bound")
            pos = start
            while pos < end:
                source.seek(pos)
                header = source.read(8)
                if len(header) != 8:
                    raise GlassError("Truncated MP4 box header")
                size, kind = struct.unpack(">I4s", header)
                header_size = 8
                if size == 1:
                    extra = source.read(8)
                    if len(extra) != 8:
                        raise GlassError("Truncated MP4 extended box")
                    size, header_size = struct.unpack(">Q", extra)[0], 16
                elif size == 0:
                    size = end - pos
                if size < header_size or pos + size > end:
                    raise GlassError("MP4 box exceeds its container")
                yield kind, pos + header_size, pos + size, depth
                pos += size

        def read(start, end):
            source.seek(start)
            return source.read(min(end - start, 256))

        for kind, start, end, depth in boxes(0, path.stat().st_size):
            if kind != b"moov":
                continue
            for kind, start, end, depth in boxes(start, end, depth + 1):
                if kind == b"mvhd":
                    data = read(start, end)
                    if not data or data[0] not in (0, 1):
                        raise GlassError("Unsupported MP4 movie header")
                    offset, fmt = (20, ">IQ") if data[0] == 1 else (12, ">II")
                    if len(data) < offset + struct.calcsize(fmt):
                        raise GlassError("Truncated MP4 movie duration")
                    rate, ticks = struct.unpack_from(fmt, data, offset)
                    if not rate or ticks in (0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
                        raise GlassError("MP4 duration is unknown")
                    info["duration"] = ticks / rate
                elif kind == b"trak":
                    stream = {}

                    def track(a, b, level):
                        for tag, c, d, nesting in boxes(a, b, level):
                            data = read(c, d)
                            if tag == b"hdlr" and len(data) >= 12:
                                stream["codec_type"] = {
                                    b"vide": "video",
                                    b"soun": "audio",
                                }.get(data[8:12], "other")
                            elif tag == b"tkhd" and len(data) >= 84:
                                offset = 88 if data[0] == 1 else 76
                                if len(data) >= offset + 8:
                                    w, h = struct.unpack_from(">II", data, offset)
                                    if w and h:
                                        stream.update(width=w / 65536, height=h / 65536)
                            elif tag == b"stsd" and len(data) >= 16:
                                stream["codec_name"] = data[12:16].decode(
                                    "ascii", errors="replace"
                                )
                            elif tag == b"tref":
                                for ref, ref_start, ref_end, _ in boxes(
                                    c, d, nesting + 1
                                ):
                                    if ref == b"chap":
                                        if (ref_end - ref_start) % 4:
                                            raise GlassError(
                                                "Malformed MP4 chapter track reference"
                                            )
                                        source.seek(ref_start)
                                        while source.tell() < ref_end:
                                            info["chapter_track_ids"].append(
                                                struct.unpack(">I", source.read(4))[0]
                                            )
                            elif tag in (b"mdia", b"minf", b"stbl"):
                                track(c, d, nesting + 1)

                    track(start, end, depth + 1)
                    if stream:
                        info["streams"].append(stream)
    if "duration" not in info:
        raise GlassError("MP4 has no movie duration header")
    return info


def inspect_media(path):
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0:
        raise GlassError("Media file is missing or empty")
    if path.suffix.lower() == ".wav":
        info = _wav_info(path)
    elif FFPROBE_RUNNER is not None or shutil.which("ffprobe"):
        command = [
            shutil.which("ffprobe") or "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            "-show_chapters",
            str(path),
        ]
        result = _run(command, FFPROBE_RUNNER)
        try:
            data = result if isinstance(result, dict) else json.loads(result.stdout)
            streams = data["streams"]
            if not isinstance(streams, list) or not streams:
                raise ValueError("No media streams")
            durations = [
                _number(s["duration"])
                for s in streams
                if s.get("duration") not in (None, "N/A")
            ]
            raw_duration = data.get("format", {}).get("duration")
            duration = (
                _number(raw_duration)
                if raw_duration not in (None, "N/A")
                else max(durations)
            )
            chapters = []
            for i, c in enumerate(data.get("chapters", []), 1):
                start, end = _interval(c["start_time"], c["end_time"], duration)
                chapters.append(
                    {
                        "index": i,
                        "start_sec": start,
                        "end_sec": end,
                        "title": str(c.get("tags", {}).get("title", f"Chapter {i}")),
                    }
                )
            info = {
                "duration": duration,
                "streams": streams,
                "chapters": chapters,
                "inspector": "ffprobe",
                "metadata_complete": True,
            }
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise GlassError("Invalid ffprobe metadata") from exc
    elif path.suffix.lower() in {".mp4", ".mov", ".m4v", ".m4a"}:
        info = _mp4_info(path)
    else:
        raise GlassError("ffprobe is required to inspect this media container")
    if _number(info["duration"]) <= 0:
        raise GlassError("Media duration must be positive")
    # QuickTime chapter streams are replaced through FFmpeg's chapter mapping,
    # not concatenated as AV. Identify them by the container's tref/chap links,
    # never by a suggestive codec name shared with unrelated data streams.
    if info["chapters"] and path.suffix.lower() in {".mp4", ".mov", ".m4v", ".m4a"}:
        ids = _mp4_info(path)["chapter_track_ids"]
        for stream in info["streams"]:
            try:
                track_id = int(str(stream.get("id", "")), 0)
            except ValueError:
                track_id = None
            stream["is_chapter_track"] = track_id in ids
    types = {s.get("codec_type") for s in info["streams"]}
    info.update(
        has_audio="audio" in types if types else None,
        has_video="video" in types if types else None,
    )
    return info


def caption_paths(path):
    return [path.with_name(path.stem + suffix) for suffix in CAPTION_SUFFIXES]


def _cue(start, end, text, index, **extra):
    start, end = _interval(start, end)
    if (
        not isinstance(text, str)
        or "\x00" in text
        or "-->" in text
        or re.search(r"\n\s*\n", text)
    ):
        raise GlassError("Caption text must be one nonempty cue payload")
    if not text.strip():
        raise GlassError("Caption text cannot be empty")
    return {
        "index": index,
        "start_sec": start,
        "end_sec": end,
        "speaker": extra.pop("speaker", None),
        "text": text,
        **extra,
    }


def parse_transcript(content, suffix):
    try:
        if suffix == ".json":
            data = json.loads(content)
            segments = data if isinstance(data, list) else data["segments"]
            cues = []
            for i, item in enumerate(segments, 1):
                start = _number(item.get("start_sec", item.get("start")))
                end = item.get("end_sec", item.get("end"))
                if end is None:
                    end = start + _number(item["duration"])
                cues.append(
                    _cue(start, end, item["text"], i, speaker=item.get("speaker"))
                )
            return cues
        cues = []
        for block in re.split(
            r"\n\s*\n", content.lstrip("\ufeff").replace("\r\n", "\n").strip()
        ):
            lines = block.splitlines()
            if not lines or lines[0].startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
                continue
            timing = 0 if "-->" in lines[0] else 1
            if timing >= len(lines):
                raise GlassError("Malformed caption block")
            match = re.fullmatch(r"(\S+)\s+-->\s+(\S+)(?:\s+(.*))?", lines[timing])
            if not match:
                raise GlassError("Malformed caption timing")
            start, end = (_time(v.replace(",", ".")) for v in match.group(1, 2))
            payload = "\n".join(lines[timing + 1 :])
            voice = re.match(
                r"<v(?:\.[^ >]+)*\s+([^>]+)>(.*?)(?:</v>)?$", payload, re.S
            )
            speaker = unescape(voice[1]) if voice else None
            text = voice[2] if voice else payload
            cues.append(
                _cue(
                    start,
                    end,
                    text,
                    len(cues) + 1,
                    speaker=speaker,
                    settings=match[3] or "",
                    identifier=lines[0] if timing else "",
                )
            )
        return cues
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        raise GlassError("Malformed transcript") from exc


def serialize_cues(cues, suffix=".vtt"):
    if suffix == ".json":
        raise GlassError(
            "JSON transcripts are read-only; write_vtt creates editable captions"
        )
    blocks = []
    for i, cue in enumerate(cues, 1):
        start = timestamp(cue["start_sec"], full=True, comma=suffix == ".srt")
        end = timestamp(cue["end_sec"], full=True, comma=suffix == ".srt")
        if start == end:
            raise GlassError("Caption interval is shorter than timestamp precision")
        text = cue["text"]
        if cue.get("speaker"):
            text = (
                f'<v {escape(cue["speaker"])}>{text}</v>'
                if suffix == ".vtt"
                else f'{cue["speaker"]}: {text}'
            )
        settings = (
            " " + cue["settings"] if cue.get("settings") and suffix == ".vtt" else ""
        )
        identifier = str(i) if suffix == ".srt" else cue.get("identifier", "")
        blocks.append(
            (identifier + "\n" if identifier else "")
            + f"{start} --> {end}{settings}\n{text}"
        )
    return (
        ("WEBVTT\n\n" if suffix == ".vtt" else "")
        + "\n\n".join(blocks)
        + ("\n" if blocks else "")
    )


def _transcripts(path):
    result = {}
    for candidate in caption_paths(path):
        if candidate.exists():
            try:
                content = candidate.read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise GlassError("Transcript must be readable UTF-8") from exc
            parse_transcript(content, candidate.suffix)
            result[str(candidate)] = content
    return result


def _selected_transcript(path, sources):
    return next(
        (
            (p, parse_transcript(sources[str(p)], p.suffix))
            for p in caption_paths(path)
            if str(p) in sources
        ),
        (None, []),
    )


def _selection(locator, info, cues):
    if "cue" in locator or "chapter" in locator:
        key = "cue" if "cue" in locator else "chapter"
        index = locator[key]
        rows = cues if key == "cue" else info["chapters"]
        if type(index) is not int or not 1 <= index <= len(rows):
            raise GlassError(f"Unknown {key} index")
        return {k: rows[index - 1][k] for k in ("start_sec", "end_sec")}
    if "start_sec" in locator:
        start = _number(locator["start_sec"])
        if start >= info["duration"]:
            raise GlassError("Selection starts outside the media")
        end = locator.get("end_sec", info["duration"])
        start, end = _interval(start, end, info["duration"])
        return {"start_sec": start, "end_sec": end}
    return {"start_sec": 0.0, "end_sec": info["duration"]}


def build_context(
    session, anchor, question="", *, images=False, editing=False, lossless=False
):
    info = inspect_media(session.path)
    sources = _transcripts(session.path)
    path, cues = _selected_transcript(session.path, sources)
    selection = _selection(anchor.locator, info, cues)
    context = {
        **info,
        "artifact_sha256": hashlib.sha256(session.path.read_bytes()).hexdigest(),
        "transcript_sources": sources,
        "transcript_path": str(path) if path else None,
        "cues": cues,
        "selection": selection,
        "selected_cues": [
            c
            for c in cues
            if c["end_sec"] > selection["start_sec"]
            and c["start_sec"] < selection["end_sec"]
        ],
    }
    pictures = []
    if images and (
        info["has_video"]
        or (info["has_video"] is None and session.path.suffix.lower() in VIDEO_SUFFIXES)
    ):
        at = selection["start_sec"] if anchor.locator else info["duration"] / 4
        if FRAME_EXTRACTOR:
            frame = FRAME_EXTRACTOR(session.path, at)
        elif shutil.which("ffmpeg"):
            result = _run(
                [
                    shutil.which("ffmpeg"),
                    "-v",
                    "error",
                    "-ss",
                    str(at),
                    "-i",
                    str(session.path),
                    "-frames:v",
                    "1",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "png",
                    "pipe:1",
                ]
            )
            frame = result.stdout
        else:
            frame = None
        if frame is not None:
            if not isinstance(frame, bytes) or not frame.startswith(
                b"\x89PNG\r\n\x1a\n"
            ):
                raise GlassError("Frame extractor did not return a PNG")
            pictures.append(frame)
    return context, pictures


def _retime(rows, intervals):
    result, offset = [], 0.0
    for start, end in intervals:
        for row in rows:
            a, b = max(start, row["start_sec"]), min(end, row["end_sec"])
            if b > a:
                result.append(
                    {
                        **row,
                        "start_sec": a - start + offset,
                        "end_sec": b - start + offset,
                        "index": len(result) + 1,
                    }
                )
        offset += end - start
    return result


def _transform(source, output, info, intervals):
    if source.suffix.lower() == ".wav":
        with wave.open(str(source), "rb") as reader, wave.open(
            str(output), "wb"
        ) as writer:
            writer.setparams(reader.getparams())
            rate = reader.getframerate()
            for start, end in intervals:
                reader.setpos(round(start * rate))
                writer.writeframes(
                    reader.readframes(round(end * rate) - round(start * rate))
                )
        return
    if FFMPEG_RUNNER is None and not shutil.which("ffmpeg"):
        raise GlassError("ffmpeg is required to edit compressed media")
    streams = info["streams"]
    if not streams or any(
        s.get("codec_type") not in {"video", "audio"} and not s.get("is_chapter_track")
        for s in streams
    ):
        raise GlassError(
            "Editing requires verified audio/video streams without unsupported tracks"
        )
    videos = [s for s in streams if s["codec_type"] == "video"]
    audios = [s for s in streams if s["codec_type"] == "audio"]
    ordered = [(f"v:{i}", "trim", "setpts") for i in range(len(videos))] + [
        (f"a:{i}", "atrim", "asetpts") for i in range(len(audios))
    ]
    filters, inputs = [], []
    for segment, (start, end) in enumerate(intervals):
        for stream, (selector, trim, pts) in enumerate(ordered):
            name = f"s{segment}_{stream}"
            filters.append(
                f"[0:{selector}]{trim}=start={start}:end={end},{pts}=PTS-STARTPTS[{name}]"
            )
            inputs.append(f"[{name}]")
    outputs = [f"out{i}" for i in range(len(ordered))]
    filters.append(
        "".join(inputs)
        + f"concat=n={len(intervals)}:v={len(videos)}:a={len(audios)}"
        + "".join(f"[{name}]" for name in outputs)
    )
    chapters = _retime(info["chapters"], intervals)
    metadata = source.with_suffix(".ffmetadata")

    def quote(value):
        return (
            str(value)
            .replace("\\", "\\\\")
            .replace("\n", " ")
            .replace("\r", " ")
            .replace("=", "\\=")
            .replace(";", "\\;")
            .replace("#", "\\#")
        )

    metadata.write_text(
        ";FFMETADATA1\n"
        + "".join(
            f'[CHAPTER]\nTIMEBASE=1/1000\nSTART={round(c["start_sec"] * 1000)}\nEND={round(c["end_sec"] * 1000)}\ntitle={quote(c["title"])}\n'
            for c in chapters
        )
    )
    command = [
        shutil.which("ffmpeg") or "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(source),
        "-f",
        "ffmetadata",
        "-i",
        str(metadata),
        "-filter_complex",
        ";".join(filters),
    ]
    for name in outputs:
        command += ["-map", f"[{name}]"]
    command += ["-map_metadata", "0", "-map_chapters", "1", str(output)]
    _run(command, FFMPEG_RUNNER)


def _verify_media(path, expected, baseline, intervals):
    after = inspect_media(path)
    tolerance = 1 / baseline["sample_rate"] if baseline["inspector"] == "wave" else 0.15
    if abs(after["duration"] - expected) > tolerance:
        raise GlassError("Candidate duration does not match the requested edit")
    for kind in ("audio", "video"):
        if sum(s.get("codec_type") == kind for s in after["streams"]) != sum(
            s.get("codec_type") == kind for s in baseline["streams"]
        ):
            raise GlassError("Candidate changed the audio/video stream count")
    chapters = _retime(baseline["chapters"], intervals)
    if len(chapters) != len(after["chapters"]) or any(
        desired["title"] != actual["title"]
        or any(
            abs(desired[key] - actual[key]) > tolerance
            for key in ("start_sec", "end_sec")
        )
        for desired, actual in zip(chapters, after["chapters"])
    ):
        raise GlassError("Candidate chapter timeline does not match the edit")
    return after


def apply_edits(session, instruction, anchor, context, schema_key, plan, **kwargs):
    if schema_key != "media_av":
        raise GlassError("Unsupported media edit schema")
    before = session.path.read_bytes()
    if hashlib.sha256(before).hexdigest() != context.get("artifact_sha256"):
        raise GlassConflictError("Media changed while the edit was planned")
    sources = _transcripts(session.path)
    if sources != context.get("transcript_sources", {}):
        raise GlassConflictError("Transcript changed while the edit was planned")
    initial_sources = dict(sources)
    info = inspect_media(session.path)
    evidence = []
    session.journal.path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="glass-media-", dir=session.journal.path.parent
    ) as directory:
        current = Path(directory) / ("source" + session.path.suffix)
        current.write_bytes(before)
        for i, edit in enumerate(plan["edits"]):
            if not isinstance(edit, dict):
                raise GlassError("Media edits must be objects")
            op = edit.get("op")
            if op in {"trim_clip", "cut_segment"}:
                start, end = _interval(
                    edit.get("start_sec"), edit.get("end_sec"), info["duration"]
                )
                if current.suffix.lower() == ".wav":
                    rate = info["sample_rate"]
                    start, end = round(start * rate) / rate, round(end * rate) / rate
                    _interval(start, end, info["duration"])
                intervals = (
                    [(start, end)]
                    if op == "trim_clip"
                    else [
                        (a, b)
                        for a, b in ((0.0, start), (end, info["duration"]))
                        if b > a
                    ]
                )
                expected = sum(b - a for a, b in intervals)
                if expected <= 0:
                    raise GlassError("A cut cannot remove the entire media")
                output = Path(directory) / (f"candidate-{i}" + session.path.suffix)
                _transform(current, output, info, intervals)
                after = _verify_media(output, expected, info, intervals)
                if type(edit.get("sync_captions", False)) is not bool:
                    raise GlassError("sync_captions must be boolean")
                if edit.get("sync_captions", False):
                    for name, content in list(sources.items()):
                        suffix = Path(name).suffix
                        if suffix == ".json":
                            raise GlassError(
                                "Cannot sync a read-only JSON transcript; export captions to VTT first"
                            )
                        sources[name] = serialize_cues(
                            _retime(parse_transcript(content, suffix), intervals),
                            suffix,
                        )
                evidence.append(
                    {
                        "operation": op,
                        "expected_duration": expected,
                        "actual_duration": after["duration"],
                    }
                )
                info, current = after, output
            elif op in {"update_caption", "write_vtt"}:
                selected, cues = _selected_transcript(session.path, sources)
                if op == "write_vtt" or selected is None:
                    selected = session.path.with_suffix(".vtt")
                if selected.suffix == ".json":
                    raise GlassError("JSON transcripts are read-only; use write_vtt")
                if op == "write_vtt":
                    if not isinstance(edit.get("cues"), list):
                        raise GlassError("write_vtt requires a cues array")
                    cues = [
                        _cue(c.get("start_sec"), c.get("end_sec"), c.get("text"), n)
                        for n, c in enumerate(edit["cues"], 1)
                        if isinstance(c, dict)
                    ]
                    if len(cues) != len(edit["cues"]):
                        raise GlassError("Each cue must be an object")
                else:
                    number = edit.get("cue")
                    if type(number) is not int or number < 1:
                        raise GlassError("Caption cue must be a positive integer")
                    if not cues and edit.get("create") is True and number == 1:
                        cues = [
                            _cue(
                                edit.get("start_sec"),
                                edit.get("end_sec"),
                                edit.get("text"),
                                1,
                            )
                        ]
                    elif number > len(cues):
                        raise GlassError(
                            "Unknown caption cue; use create=true with times for a new VTT"
                        )
                    else:
                        old = cues[number - 1]
                        cues[number - 1] = {
                            **old,
                            **_cue(
                                edit.get("start_sec", old["start_sec"]),
                                edit.get("end_sec", old["end_sec"]),
                                edit.get("text"),
                                number,
                                speaker=old.get("speaker"),
                            ),
                        }
                for cue in cues:
                    _interval(cue["start_sec"], cue["end_sec"], info["duration"])
                sources[str(selected)] = serialize_cues(cues, selected.suffix)
            else:
                raise GlassError(f"Unknown media operation: {op}")
        after_bytes = current.read_bytes()
        units = []
        if before != after_bytes:
            a, b = session.journal.store_blob(before), session.journal.store_blob(
                after_bytes
            )
            units.append(
                ArtifactSnapshotUnit(
                    str(session.path),
                    a,
                    b,
                    str(session.journal.blob_dir / a),
                    str(session.journal.blob_dir / b),
                )
            )
        for name, content in sources.items():
            old = initial_sources.get(name, "")
            if content == old:
                continue
            old_cues = parse_transcript(old, Path(name).suffix)
            new_cues = parse_transcript(content, Path(name).suffix)
            # Repeated fragments from a split cue are not newly authored prose.
            old_text = "\n".join(dict.fromkeys(c["text"] for c in old_cues))
            new_text = "\n".join(dict.fromkeys(c["text"] for c in new_cues))
            lint = lint_prose_delta(old_text, new_text, filename="captions.md")
            if not lint["ok"]:
                raise GlassError("Caption prose gate rejected new filler or em-dashes")
            units.append(
                TextPatchUnit(name, old, content, before_exists=name in initial_sources)
            )
        if not units:
            raise GlassError("Edit did not change media or captions")
        expected_hashes = {
            str(session.path): hashlib.sha256(after_bytes).hexdigest(),
            **{
                name: hashlib.sha256(content.encode()).hexdigest()
                for name, content in sources.items()
            },
        }

        def verify(prepared):
            for name, path in prepared.items():
                if (
                    hashlib.sha256(Path(path).read_bytes()).hexdigest()
                    != expected_hashes[name]
                ):
                    raise GlassError(
                        "Staged media transaction changed after verification"
                    )
            return {"ok": True, "candidate_verified": True}

        return {
            "units": units,
            "verifications": {"media_edits": evidence, "caption_prose": True},
            "verifier": verify,
        }


def save_checkpoint(session, label=None):
    cp = session.journal.save_checkpoint(
        label, tracked_paths=[session.path, *caption_paths(session.path)]
    )
    return {"checkpoint": cp, **session.history()}


def export_copy(session, dest_path, *, source_id="current"):
    # Export Copy's canonical byte snapshot API exports one artifact. A media
    # copy carries each existing caption companion from the same snapshot.
    dest = Path(dest_path).expanduser().resolve()
    if dest.suffix.lower() != session.path.suffix.lower():
        raise GlassError("Export Copy must retain the media extension")
    snapshots = session.journal.read()
    snapshot = (
        snapshots.get("origin", {})
        if source_id == "original"
        else next(
            (
                c
                for c in snapshots.get("checkpoints", [])
                if c["checkpoint_id"] == source_id
            ),
            {},
        )
    )
    if source_id not in {"current", "original"} and not snapshot:
        raise GlassError("Unknown export checkpoint")
    pairs = [(session.path, dest)]
    for src in caption_paths(session.path):
        state = snapshot.get("files", {}).get(str(src))
        exists = (
            state["exists"]
            if state is not None and source_id != "current"
            else src.exists()
        )
        if exists:
            pairs.append(
                (src, dest.with_name(dest.stem + src.name[len(session.path.stem) :]))
            )
    # Preflight every destination before publishing any copy.
    tracked = set(session.journal._tracked_paths(snapshots))
    from glass_core import glass_home

    for src, target in pairs:
        if (
            target.exists()
            or str(target) in tracked
            or target == session.journal.path
            or target.is_relative_to(glass_home())
        ):
            raise GlassError("Export Copy destination already exists or is reserved")
        if not target.parent.is_dir():
            raise GlassError("Export Copy destination directory does not exist")
        if source_id != "current":
            state = snapshot.get("files", {}).get(str(src))
            if state is not None and state["exists"]:
                session.journal._blob(state["sha256"], state["blob_path"])
            elif source_id != "original":
                raise GlassError("Export snapshot does not contain the target file")
    results = [
        session.journal.export_snapshot(src, target, source_id=source_id)
        for src, target in pairs
    ]
    return {**results[0], "companions": results[1:]}


STUDIO_SCRIPT = """(() => {
  if(window.glassMediaInstalled)return;
  window.glassMediaInstalled=true;
  function seek(seconds){const p=document.getElementById('glassMedia');if(p&&Number.isFinite(seconds)){if(p.readyState)p.currentTime=seconds;else p.addEventListener('loadedmetadata',()=>{p.currentTime=seconds;},{once:true});}}
  window.addEventListener('glass:navigate-citation',event=>{
    if(event.detail.kind!=='media_time')return;
    const loc=event.detail.locator||{};
    const cue=loc.cue&&document.querySelector('[data-media-cue="'+Number(loc.cue)+'"]');
    const chapter=loc.chapter&&document.querySelector('[data-media-chapter="'+Number(loc.chapter)+'"]');
    const at=loc.start_sec??(cue||chapter)?.dataset.start;
    if(at!==undefined){seek(Number(at));event.preventDefault();}
  });
  document.addEventListener('click',event=>{const row=event.target.closest('[data-media-start]');if(row)seek(Number(row.dataset.mediaStart));});
  document.addEventListener('timeupdate',event=>{
    if(event.target.id!=='glassMedia')return;
    document.querySelectorAll('[data-media-cue]').forEach(row=>{const active=event.target.currentTime>=Number(row.dataset.start)&&event.target.currentTime<Number(row.dataset.end);row.classList.toggle('media-current',active);row.setAttribute('aria-current',String(active));});
  },true);
})();"""


def studio_state(session):
    info = inspect_media(session.path)
    sources = _transcripts(session.path)
    _, cues = _selected_transcript(session.path, sources)
    # The studio replaces its view only when HTML changes. Content identity
    # forces a fresh player after an equal-duration checkpoint restore too.
    version = hashlib.sha256(session.path.read_bytes()).hexdigest()
    video = (
        info["has_video"]
        if info["has_video"] is not None
        else session.path.suffix.lower() in VIDEO_SUFFIXES
    )
    tag = "video" if video else "audio"
    track = (
        '<track kind="captions" label="Transcript" src="/api/media?kind=vtt" default>'
        if cues
        else ""
    )
    player = f'<{tag} id="glassMedia" controls preload="metadata" src="/api/media?kind=media&amp;version={version}" style="width:100%;max-height:55vh">{track}</{tag}>'
    rows = []
    for cue in cues:
        start, end = timestamp(cue["start_sec"]), timestamp(cue["end_sec"])
        preview = (cue.get("speaker") + ": " if cue.get("speaker") else "") + cue[
            "text"
        ]
        rows.append(
            f'<button type="button" data-media-cue="{cue["index"]}" data-start="{cue["start_sec"]}" data-end="{cue["end_sec"]}" data-media-start="{cue["start_sec"]}" data-glass-select="{start}-{end}" data-glass-label="{escape(start + " · " + preview[:100], quote=True)}"><time>{start}</time> {escape(preview)}</button>'
        )
    chips = "".join(
        f'<button type="button" data-media-chapter="{c["index"]}" data-start="{c["start_sec"]}" data-media-start="{c["start_sec"]}" data-glass-select="{timestamp(c["start_sec"])}">{escape(c["title"])}</button>'
        for c in info["chapters"]
    )
    badges = [f'{info["duration"]:.3f}s']
    for stream in info["streams"]:
        description = f'{stream.get("codec_type", "stream")} · {stream.get("codec_name", "unknown codec")}'
        if stream.get("width") and stream.get("height"):
            description += f' · {stream["width"]} × {stream["height"]}'
        if stream.get("sample_rate"):
            description += f' · {stream["sample_rate"]} Hz'
        badges.append(description)
    html = (
        "<style>.media-transcript{display:grid;gap:6px;margin-top:16px}.media-transcript button{text-align:left;padding:10px}.media-transcript time{font-variant-numeric:tabular-nums;margin-right:12px}.media-current{outline:2px solid #66c8ef}.media-badges{display:flex;gap:10px;flex-wrap:wrap;margin:12px 0}</style>"
        + player
        + '<div class="media-badges">'
        + "".join(f"<span>{escape(b)}</span>" for b in badges)
        + '</div><nav aria-label="Chapters">'
        + chips
        + '</nav><section class="media-transcript" aria-label="Synced transcript">'
        + ("".join(rows) or "<p>No sibling transcript found.</p>")
        + "</section>"
    )
    return {
        "title": session.path.name,
        "subtitle": " · ".join(badges),
        "health": "Ready",
        "view_html": html,
        "script": STUDIO_SCRIPT,
        "metadata": info,
    }


def studio_media(session, query):
    kind = query.get("kind", "media")
    if kind == "media":
        return session.path
    if kind == "vtt":
        _, cues = _selected_transcript(session.path, _transcripts(session.path))
        return (
            serialize_cues(cues).encode(),
            "text/vtt; charset=utf-8",
            {"Cache-Control": "no-store"},
        )
    raise GlassError("Unknown media resource")


EDIT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["op"],
    "properties": {
        "op": {
            "type": "string",
            "enum": ["trim_clip", "cut_segment", "update_caption", "write_vtt"],
        },
        "start_sec": {"type": "number", "minimum": 0},
        "end_sec": {"type": "number", "minimum": 0},
        "cue": {"type": "integer", "minimum": 1},
        "text": {"type": "string"},
        "create": {"type": "boolean"},
        "sync_captions": {"type": "boolean"},
        "cues": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["start_sec", "end_sec", "text"],
                "properties": {
                    "start_sec": {"type": "number", "minimum": 0},
                    "end_sec": {"type": "number", "minimum": 0},
                    "text": {"type": "string"},
                },
            },
        },
    },
}

SURFACE_ADAPTER = GlassSurfaceAdapter(
    kind="media_av",
    anchor_kind="media_time",
    suffixes=(".mp4", ".mov", ".m4v", ".webm", ".mp3", ".m4a", ".wav"),
    requires_local_file=True,
    whole_label="Whole media",
    target_hint="Whole media · Select a timestamp, chapter or transcript cue",
    subject_singular="selected time range",
    subject_plural="media and transcript",
    edit_schemas={"media_av": EDIT_SCHEMA},
    default_schema_key="media_av",
    grammar="Use trim_clip to keep start_sec..end_sec, cut_segment to remove that range. Set sync_captions=true to retime every sibling VTT/SRT. update_caption takes cue (1-based), text, optional start_sec/end_sec; create=true plus cue=1 and times creates a missing VTT. write_vtt takes cues [{start_sec,end_sec,text}]. JSON transcripts are read-only. Cite [MM:SS], [HH:MM:SS], [MM:SS-MM:SS], or [Cue N]. Do not infer speech from metadata or a still frame. Avoid filler and em-dashes.",
    parse_anchor=parse_anchor,
    extract_citation=extract_citation,
    build_context=build_context,
    apply_edits=apply_edits,
    save_checkpoint=save_checkpoint,
    export_copy=export_copy,
    needs_visual_evidence=lambda session, anchor, question, editing: session.path.suffix.lower()
    in VIDEO_SUFFIXES,
    studio_state=studio_state,
    studio_media=studio_media,
)
