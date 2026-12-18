"""OAuth-only, read-only CLI transports for Glass model requests.

The caller owns API credential access and domain response validation. This module
owns model selection, child environment isolation, ephemeral evidence and CLI IO.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
HARNESS_CHOICES = ("auto", "claude", "agy", "codex", "api")
EFFORT_CHOICES = ("low", "medium", "high", "xhigh", "max")
API_KEY_VARIABLES = frozenset(
    (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GOOGLE_API_KEY",
        "GEMINI_API_KEY",
        "OPENROUTER_API_KEY",
    )
)


class HarnessError(ValueError):
    """A selection or transport failure, safe to display without child output."""


class HarnessUnauthenticated(HarnessError):
    """The CLI explicitly reported missing or expired authentication."""


class _DefaultModel(str):
    """Distinguish an omitted model from an explicitly requested 'opus'."""


DEFAULT_MODEL = _DefaultModel("opus")


@dataclass(frozen=True)
class ModelSpec:
    label: str
    harness: str
    cli_model: str
    api_model: str
    effort: str
    timeout: int


MODELS = {
    "opus": ModelSpec(
        "Opus 5.5",
        "claude",
        "claude-opus-5-5",
        "anthropic/claude-opus-5-5",
        "high",
        180,
    ),
    "sonnet": ModelSpec(
        "Sonnet 5.5",
        "claude",
        "claude-sonnet-5-5",
        "anthropic/claude-sonnet-5-5",
        "medium",
        120,
    ),
    "neon": ModelSpec(
        "Neon", "agy", "gemini-4-neon", "google/gemini-4-neon", "high", 180
    ),
    "carbon": ModelSpec(
        "Carbon", "agy", "gemini-4-carbon", "google/gemini-4-carbon", "high", 180
    ),
    "astra": ModelSpec(
        "Astra", "codex", "gpt-6-astra", "openrouter/openai/gpt-6-astra", "high", 180
    ),
    "sol": ModelSpec(
        "Sol", "codex", "gpt-6-sol", "openrouter/openai/gpt-6.2-sol", "high", 180
    ),
}
# Preserve the public Glass core mapping's (API model, effort, timeout) shape.
MODEL_CHOICES = {key: (m.api_model, m.effort, m.timeout) for key, m in MODELS.items()}
_ALIASES = {
    alias.casefold(): key
    for key, spec in MODELS.items()
    for alias in (key, spec.label, spec.cli_model, spec.api_model)
}
_ALIASES.update(
    {
        "gpt-6.2-sol": "sol",
        "openai/gpt-6.2-sol": "sol",
        **{"openai/" + MODELS[key].cli_model: key for key in ("astra", "sol")},
    }
)
_FLAGSHIPS = {"claude": "opus", "agy": "neon", "codex": "astra"}


def normalize_harness(harness: str) -> str:
    value = harness.strip().casefold() if isinstance(harness, str) else ""
    value = {"antigravity": "agy", "auto (oauth)": "auto", "direct api": "api"}.get(
        value, value
    )
    if value not in HARNESS_CHOICES:
        raise HarnessError("Choose harness: " + ", ".join(HARNESS_CHOICES))
    return value


def normalize_model(model: str) -> str:
    if not isinstance(model, str) or model.strip().casefold() not in _ALIASES:
        raise HarnessError("Choose a Glass model: " + ", ".join(MODELS))
    return _ALIASES[model.strip().casefold()]


def normalize_effort(effort: str, harness: str) -> str:
    value = effort.strip().lower() if isinstance(effort, str) else ""
    value = "medium" if value == "med" else value
    if value not in EFFORT_CHOICES:
        raise HarnessError("Choose effort: " + ", ".join(EFFORT_CHOICES))
    if harness in {"claude", "api"} and value == "xhigh":
        return "max"
    if harness == "codex" and value == "max":
        return "xhigh"
    return value


def select_model(model: str, harness: str, *, model_explicit: bool = True) -> str:
    harness = normalize_harness(harness)
    key = normalize_model(model)
    if harness in _FLAGSHIPS and MODELS[key].harness != harness:
        if model_explicit:
            raise HarnessError(
                f"Model {key} is incompatible with the {harness} harness; choose {_FLAGSHIPS[harness]} or harness auto/api"
            )
        return _FLAGSHIPS[harness]
    return key


def select_harness(harness: str, model: str) -> str:
    harness = normalize_harness(harness)
    if harness == "auto":
        natural = MODELS[model].harness
        return natural if shutil.which(natural) else "api"
    return harness


def build_clean_harness_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Copy, never mutate, the parent environment; fail closed on contract damage."""
    try:
        clear = json.loads((ROOT / "lib/launch-identity.json").read_text())["clear"]
        names = {entry["name"] for entry in clear}
        if not names or not all(isinstance(name, str) and name for name in names):
            raise ValueError("empty or invalid identity contract")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HarnessError("Cannot load the launch identity clear-list") from exc
    env = dict(os.environ if environ is None else environ)
    for key in list(env):
        if (
            key in names
            or key in API_KEY_VARIABLES
            or key.startswith("AGENT_DO_COORD_")
        ):
            del env[key]
    env["AGENT_DO_HOOK_SKIP"] = "1"
    return env


def parse_object(value) -> dict:
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
        try:
            value = json.loads(text)
        except ValueError as exc:
            raise HarnessError("Model returned invalid JSON") from exc
    if not isinstance(value, dict):
        raise HarnessError("Model response must be an object")
    return value


def _unauthenticated(stdout: str, stderr: str) -> bool:
    # Only examine failed process status, never successful model-authored answers.
    messages = [stdout, stderr]
    for stream in (stdout, stderr):
        try:
            data = json.loads(stream)
        except (TypeError, ValueError):
            data = None
        if isinstance(data, dict):
            error = data.get("error", data)
            if isinstance(error, dict) and any(
                error.get(key)
                in ("unauthenticated", "authentication_error", "not_logged_in")
                for key in ("code", "type", "status")
            ):
                return True
            if isinstance(error, dict) and error.get("status_code") == 401:
                return True
            if data.get("is_error") is True and isinstance(data.get("result"), str):
                messages.append(data["result"])
    return bool(
        any(
            re.search(
                r"(?im)^\s*(?:error:\s*)?(?:not logged in|not authenticated|authentication required|authentication token expired|oauth token has expired)(?:[.!:]|\s|$)",
                message,
            )
            for message in messages
        )
    )


def run_harness(
    harness: str,
    model: str,
    effort: str,
    messages: list[dict],
    schema: dict,
    images: Sequence[bytes] | None = None,
    *,
    context_dirs: Sequence[str | Path] | None = None,
    runner: Callable | None = None,
) -> dict:
    """Execute one bounded request. runner has subprocess.run's signature."""
    harness = normalize_harness(harness)
    key = select_model(model, harness)
    if harness not in _FLAGSHIPS:
        raise HarnessError("An OAuth CLI harness is required")
    spec = MODELS[key]
    effort = normalize_effort(effort, harness)
    env = build_clean_harness_env()
    contexts = []
    for value in context_dirs or ():
        path = Path(value).expanduser().resolve()
        if not path.is_dir():
            raise HarnessError("Glass context directory does not exist")
        if path not in contexts:
            contexts.append(path)
    with tempfile.TemporaryDirectory(prefix="glass-harness-") as name:
        staging = Path(name).resolve()
        frames = []
        for index, blob in enumerate(images or (), 1):
            if not isinstance(blob, bytes) or not blob.startswith(b"\x89PNG\r\n\x1a\n"):
                raise HarnessError("Harness images must contain PNG bytes")
            frame = staging / f"frame-{index}.png"
            frame.write_bytes(blob)
            frames.append(frame)
        schema_text = json.dumps(schema, allow_nan=False)
        schema_path = staging / "schema.json"
        schema_path.write_text(schema_text)
        output = staging / "response.json"
        evidence = ""
        if frames:
            evidence += (
                "Inspect these PNG evidence files before answering:\n"
                + "\n".join(map(str, frames))
                + "\n\n"
            )
        if contexts:
            evidence += (
                "Read-only context directories:\n"
                + "\n".join(map(str, contexts))
                + "\n\n"
            )
        prompt = evidence + "\n\n".join(
            f"{m['role'].upper()}:\n{m['content']}" for m in messages
        )
        stdin_input: str | None = prompt
        if harness == "claude":
            argv = [
                "claude",
                "-p",
                "--restricted",
                "--strict-mcp-config",
                "--no-session-persistence",
                "--tools",
                "Read",
                "--add-dir",
                str(staging),
            ]
            for directory in contexts:
                argv += ["--add-dir", str(directory)]
            argv += [
                "--model",
                spec.cli_model,
                "--effort",
                effort,
                "--output-format",
                "json",
                "--json-schema",
                schema_text,
            ]
        elif harness == "agy":
            agy_prompt = prompt
            if len(prompt.encode("utf-8")) > 180_000:
                prompt_file = staging / "request.txt"
                prompt_file.write_text(prompt)
                agy_prompt = (
                    f"Read {prompt_file} completely and follow its instructions, "
                    "returning only the JSON object required by the schema."
                )
            stdin_input = None
            argv = [
                "agy",
                "--disable-slash-commands",
                "--add-dir",
                str(staging),
            ]
            for directory in contexts:
                argv += ["--add-dir", str(directory)]
            argv += [
                "--model",
                spec.cli_model,
                "--effort",
                effort,
                "--output-format",
                "json",
                "--json-schema",
                str(schema_path),
                "-p",
                agy_prompt,
            ]
        else:
            argv = [
                "codex",
                "exec",
                "--skip-git-repo-check",
                "--ephemeral",
                "-s",
                "read-only",
                "-m",
                spec.cli_model,
                "-c",
                f'model_reasoning_effort="{effort}"',
                "--output-schema",
                str(schema_path),
                "-o",
                str(output),
            ]
            for frame in frames:
                argv += ["-i", str(frame)]
            argv += ["-"]
        try:
            result = (runner or subprocess.run)(
                argv,
                input=stdin_input,
                text=True,
                capture_output=True,
                check=False,
                timeout=spec.timeout,
                env=env,
                cwd=str(staging),
            )
        except subprocess.TimeoutExpired:
            raise HarnessError(
                f"{harness} timed out after {spec.timeout} seconds"
            ) from None
        except (OSError, subprocess.SubprocessError):
            raise HarnessError(f"Could not execute the {harness} harness") from None
        if result.returncode != 0:
            if _unauthenticated(result.stdout or "", result.stderr or ""):
                raise HarnessUnauthenticated(
                    f"{harness} is unauthenticated; sign in to that CLI"
                )
            raise HarnessError(f"{harness} failed with exit status {result.returncode}")
        if harness == "codex":
            try:
                return parse_object(output.read_text())
            except OSError:
                raise HarnessError(
                    "codex did not produce its structured output file"
                ) from None
        envelope = parse_object(result.stdout)
        if envelope.get("is_error") is True or envelope.get("type") == "error":
            raise HarnessError(f"{harness} reported an error response")
        # A domain body may itself have a result field; only unwrap CLI envelopes.
        if isinstance(envelope.get("structured_output"), dict):
            return envelope["structured_output"]
        if "result" in envelope and (
            envelope.get("type") == "result"
            or "is_error" in envelope
            or "result" not in schema.get("properties", {})
        ):
            return parse_object(envelope["result"])
        return envelope
