#!/usr/bin/env python3
"""Regression coverage for internal model resolution."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

from models import (  # noqa: E402
    ModelConfigError,
    apply_doctor_fixes,
    candidates,
    doctor_report,
    estimate_tokens,
    generation_params,
    input_token_budget,
    load_config,
    model_family,
    output_token_ceiling,
    parse_model_ref,
    resolve,
    runtime_author_family,
)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def fixture_config(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "roles": {
                    "fast": {
                        "chain": ["retired-model", "live-model"],
                        "env": "TEST_FAST_MODEL",
                        "generation": {"effort": "low", "thinking": "adaptive"},
                    },
                    "vision": {
                        "chain": ["anthropic/live-model"],
                        "env": "TEST_VISION_MODEL",
                    },
                    "deep": {
                        "chain": ["deep-model"],
                        "env": "TEST_DEEP_MODEL",
                        "generation": {"effort": "max", "thinking": "adaptive"},
                    },
                },
                "models": {
                    "live-model": {
                        "provider": "anthropic",
                        "capabilities": {
                            "thinking": {
                                "supported": True,
                                "types": {"adaptive": {"supported": True}},
                            },
                            "effort": {"supported": True, "low": {"supported": True}},
                        },
                    },
                    "deep-model": {"provider": "anthropic"},
                },
                "retired": {"anthropic": ["retired-model"]},
            },
            indent=2,
        ),
        encoding="utf-8",
    )


class CrossLabModelsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_model_family_tracks_lab_through_gateway(self) -> None:
        cases = [
            ("openrouter", "openai/gpt-6.2-sol", "openai"),
            ("openrouter", "anthropic/claude-opus-5-5", "anthropic"),
            ("openrouter", "google/gemini-4-neon", "google"),
            (" OpenRouter ", " Vendor-X/model ", "vendor-x"),
            ("google", "gemini-4-neon", "google"),
            (" Anthropic ", "custom-name", "anthropic"),
            ("openai", "custom-name", "openai"),
            ("custom", "claude-test", "anthropic"),
            ("custom", "gpt-test", "openai"),
            ("custom", "o1", "openai"),
            ("custom", "o3-mini", "openai"),
            ("custom", "o4-mini", "openai"),
            ("custom", "gemini-test", "google"),
            (" Vendor-X ", "unknown", "vendor-x"),
        ]
        for provider, model, family in cases:
            with self.subTest(provider=provider, model=model):
                self.assertEqual(model_family(provider, model), family)

    def test_runtime_families_cover_registry_and_explicit_precedence(self) -> None:
        families = {
            "claude": "anthropic",
            "droid": "anthropic",
            "codex": "openai",
            "cursor": "openai",
            "opencode": "openai",
            "amp": "openai",
            "antigravity": "google",
        }
        registry = json.loads((ROOT / "lib/runtimes.json").read_text())
        self.assertEqual(set(families), set(registry["runtimes"]))
        for runtime, family in families.items():
            with self.subTest(runtime=runtime):
                self.assertEqual(
                    runtime_author_family(
                        f" {runtime.upper()} ", {"AGENT_DO_HOOK_RUNTIME": "unknown"}
                    ),
                    family,
                )
                self.assertEqual(
                    runtime_author_family(
                        environ={
                            "AGENT_DO_HOOK_RUNTIME": runtime,
                            "CODEX_THREAD_ID": "stale",
                            "ANTIGRAVITY_CONVERSATION_ID": "stale",
                        }
                    ),
                    family,
                )
        self.assertEqual(runtime_author_family("agy", {}), "google")
        self.assertIsNone(runtime_author_family("unknown", {"CODEX_THREAD_ID": "id"}))
        self.assertIsNone(runtime_author_family(environ={}))
        with patch.dict(os.environ, {"CODEX_THREAD_ID": "id"}):
            self.assertEqual(runtime_author_family(), "openai")
            self.assertIsNone(runtime_author_family(environ={}))

    def test_runtime_environment_identity_and_precedence(self) -> None:
        identities = {
            "ANTIGRAVITY_CONVERSATION_ID": "google",
            "CODEX_THREAD_ID": "openai",
            "OPENCODE_SESSION_ID": "openai",
            "CURSOR_SESSION_ID": "openai",
            "CURSOR_TRACE_ID": "openai",
            "AMP_THREAD_ID": "openai",
            "AMP_CURRENT_THREAD_ID": "openai",
            "CLAUDE_SESSION_ID": "anthropic",
            "CLAUDECODE": "anthropic",
            "DROID_SESSION_ID": "anthropic",
            "FACTORY_SESSION_ID": "anthropic",
        }
        for key, family in identities.items():
            with self.subTest(key=key):
                self.assertEqual(
                    runtime_author_family(
                        " ",
                        {
                            key: "id",
                            "AGENT_DO_HOOK_RUNTIME": "unknown",
                        },
                    ),
                    family,
                )
                self.assertIsNone(runtime_author_family(environ={key: " "}))
        self.assertEqual(
            runtime_author_family(
                environ={
                    "ANTIGRAVITY_CONVERSATION_ID": "id",
                    "CODEX_THREAD_ID": "id",
                    "CLAUDE_SESSION_ID": "id",
                }
            ),
            "google",
        )
        self.assertEqual(
            runtime_author_family(
                environ={
                    "CODEX_THREAD_ID": "id",
                    "CLAUDE_SESSION_ID": "id",
                }
            ),
            "openai",
        )

    def test_steward_authority_and_rival_ordering(self) -> None:
        config = load_config()
        self.assertEqual(len(config["roles"]), 9)
        for role in ("steward_intake", "steward_board"):
            policy = config["roles"][role]
            self.assertEqual(
                policy["chain"][:3],
                [
                    "anthropic/claude-opus-5-5",
                    "openrouter/openai/gpt-6.2-sol",
                    "google/gemini-4-neon",
                ],
            )
            self.assertEqual(policy["timeout"], 180)
            self.assertEqual(
                policy["generation"], {"effort": "high", "thinking": "adaptive"}
            )
            original = candidates(role)
            for family, first_families in (
                ("anthropic", ["openai", "google"]),
                ("openai", ["anthropic", "google"]),
                ("google", ["anthropic", "openai"]),
            ):
                with self.subTest(role=role, family=family):
                    rival = [c for c in original if c["family"] != family]
                    same = [c for c in original if c["family"] == family]
                    preferred = candidates(
                        role, exclude_families={f" {family.upper()} ", " "}
                    )
                    self.assertEqual(preferred, rival + same)
                    self.assertEqual(
                        [c["family"] for c in preferred[:2]], first_families
                    )
                    self.assertEqual(
                        candidates(
                            role,
                            exclude_families={family},
                            strict_family_exclusion=True,
                        ),
                        rival,
                    )
                    self.assertEqual(resolve(role, exclude_families={family}), rival[0])

    def test_explicit_override_and_environment_have_distinct_authority(self) -> None:
        override = "anthropic/custom-model"
        with patch.dict(os.environ, {"AGENT_DO_MODEL_STEWARD_INTAKE": override}):
            preferred = candidates("steward_intake", exclude_families={"anthropic"})
            self.assertEqual(preferred[0]["family"], "openai")
            explicit = candidates(
                "steward_intake",
                model_override=override,
                exclude_families={"anthropic"},
            )
            self.assertEqual(explicit[0]["model"], "custom-model")
            self.assertEqual(explicit[1]["family"], "openai")
            self.assertEqual(sum(c["model"] == "custom-model" for c in explicit), 1)
            strict = candidates(
                "steward_intake",
                model_override=override,
                exclude_families={"anthropic"},
                strict_family_exclusion=True,
            )
            self.assertTrue(all(c["family"] != "anthropic" for c in strict))
        self.assertEqual(
            candidates(
                "steward_intake",
                model_override="google/custom",
                exclude_families={"anthropic"},
            )[0]["model"],
            "custom",
        )

    def test_strict_exhaustion_and_optional_exclusion(self) -> None:
        excluded = {"anthropic", "openai", "google"}
        self.assertEqual(
            candidates(
                "steward_intake",
                exclude_families=excluded,
                strict_family_exclusion=True,
            ),
            [],
        )
        with self.assertRaises(ModelConfigError):
            resolve(
                "steward_intake",
                exclude_families=excluded,
                strict_family_exclusion=True,
            )
        original = candidates("steward_intake")
        self.assertEqual(
            candidates("steward_intake", exclude_families=excluded), original
        )
        self.assertEqual(candidates("steward_intake", exclude_families={" "}), original)

    def test_token_estimator_utf8_and_rounding(self) -> None:
        for payload, expected in (
            ("", 0),
            (b"", 0),
            ("a", 1),
            ("abc", 1),
            ("abcd", 2),
            ("abcdef", 2),
            ("abcdefg", 3),
            ("é", 1),
            ("🙂", 2),
            (b"\xff\x00\xfe\x01", 2),
        ):
            with self.subTest(payload=payload):
                self.assertEqual(estimate_tokens(payload), expected)

    def test_declared_token_limits_and_invalid_authority(self) -> None:
        self.assertEqual(input_token_budget("anthropic", "claude-opus-5-5"), 750000)
        self.assertEqual(output_token_ceiling("anthropic", "claude-opus-5-5"), 128000)
        config = {
            "models": {"vendor/model": {"max_input_tokens": 101, "max_tokens": 23}}
        }
        self.assertEqual(input_token_budget("vendor", "model", config=config), 75)
        self.assertEqual(
            input_token_budget("vendor", "model", fraction=1, config=config), 101
        )
        self.assertEqual(output_token_ceiling("vendor", "model", config=config), 23)
        for helper in (input_token_budget, output_token_ceiling):
            with self.assertRaises(ModelConfigError):
                helper("anthropic", "undeclared")
            with self.assertRaises(ModelConfigError):
                helper("anthropic", "claude-opus-5-5", config={})
        for invalid in (None, True, False, 0, -1, 1.5, "100"):
            for field, helper in (
                ("max_input_tokens", input_token_budget),
                ("max_tokens", output_token_ceiling),
            ):
                with (
                    self.subTest(field=field, invalid=invalid),
                    self.assertRaises(ModelConfigError),
                ):
                    helper(
                        "vendor",
                        "model",
                        config={"models": {"vendor/model": {field: invalid}}},
                    )
        for fraction in (0, -0.1, 1.1, float("nan"), float("inf"), True, "0.75", None):
            with self.subTest(fraction=fraction), self.assertRaises(ModelConfigError):
                input_token_budget("vendor", "model", fraction=fraction, config=config)


def main() -> None:
    result = unittest.TextTestRunner().run(
        unittest.defaultTestLoader.loadTestsFromTestCase(CrossLabModelsTests)
    )
    require(result.wasSuccessful(), "cross-lab model tests failed")
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "models.yaml"
        fixture_config(config)
        old_env = os.environ.copy()
        try:
            os.environ["AGENT_DO_MODELS_FILE"] = str(config)
            os.environ.pop("TEST_FAST_MODEL", None)
            selected = resolve("fast")
            require(
                selected["model"] == "live-model",
                f"retired entry was not skipped: {selected}",
            )
            require(
                parse_model_ref("openai/gpt-test") == ("openai", "gpt-test"),
                "provider prefix lost",
            )
            require(
                parse_model_ref("claude-test") == ("anthropic", "claude-test"),
                "bare model must remain Anthropic",
            )

            os.environ["TEST_FAST_MODEL"] = "env-model"
            selected = resolve("fast")
            require(
                selected["model"] == "env-model",
                f"env override did not win: {selected}",
            )

            os.environ.pop("TEST_FAST_MODEL", None)
            params = generation_params("live-model", "anthropic", "fast")
            require(
                params
                == {
                    "thinking": {"type": "adaptive", "display": "omitted"},
                    "output_config": {"effort": "low"},
                },
                f"fast role generation policy was not capability-mapped: {params}",
            )
            os.environ["AGENT_DO_AI_EFFORT"] = "medium"
            overridden = generation_params("live-model", "anthropic", "fast")
            require(
                overridden["output_config"] == {"effort": "medium"},
                f"effort env override lost: {overridden}",
            )
            os.environ.pop("AGENT_DO_AI_EFFORT", None)

            env = old_env.copy()
            env["AGENT_DO_MODELS_FILE"] = str(config)
            env["AGENT_DO_HOME"] = str(Path(tmp) / "isolated-home")
            env["AGENT_DO_CREDS_PLATFORM"] = "unknown"
            result = subprocess.run(
                [str(ROOT / "agent-do"), "models", "resolve", "vision", "--json"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            require(result.returncode == 0, result.stderr or result.stdout)
            payload = json.loads(result.stdout)
            require(
                payload["model"] == "live-model",
                f"unexpected CLI resolution: {payload}",
            )
            require(
                len(payload["candidates"]) == 1,
                f"resolved JSON must expose fallback candidates: {payload}",
            )

            env.pop("ANTHROPIC_API_KEY", None)
            env.pop("OPENAI_API_KEY", None)
            env.pop("OPENROUTER_API_KEY", None)
            env.pop("GOOGLE_API_KEY", None)
            doctor = subprocess.run(
                [str(ROOT / "agent-do"), "models", "doctor", "--json"],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            require(doctor.returncode == 0, doctor.stderr or doctor.stdout)
            doctor_payload = json.loads(doctor.stdout)
            require(
                all(
                    item["status"] == "skipped"
                    for item in doctor_payload["providers"].values()
                ),
                f"missing optional keys must warn-and-skip: {doctor_payload}",
            )

            eval_source = (ROOT / "tools" / "agent-eval").read_text(encoding="utf-8")
            require(
                (
                    'explicit_model = eval_config.get("model")' in eval_source
                    or "explicit_model = eval_config.get('model')" in eval_source
                )
                and (
                    'os.environ["AGENT_DO_MODEL_DEEP"] = str(explicit_model)'
                    in eval_source
                    or "os.environ['AGENT_DO_MODEL_DEEP'] = explicit_model"
                    in eval_source
                ),
                "agent-eval must preserve explicit model values and resolve only its default",
            )

            check_cross_provider_fallback(Path(tmp))
            check_openrouter_and_google_generation(Path(tmp))
            check_doctor_retired_vs_unavailable(Path(tmp))
            check_bundled_chains_and_preview_doctor_guard(Path(tmp))
            check_role_timeouts(Path(tmp))
        finally:
            os.environ.clear()
            os.environ.update(old_env)

    print("model resolution tests passed")


def check_openrouter_and_google_generation(tmp: Path) -> None:
    config = tmp / "or-google-models.yaml"
    config.write_text(
        json.dumps(
            {
                "version": 1,
                "roles": {
                    "fast": {
                        "chain": ["openrouter/openai/gpt-6.1-terra"],
                        "generation": {"effort": "none"},
                    },
                    "vision": {
                        "chain": ["google/gemini-4-neon"],
                        "generation": {"effort": "high"},
                    },
                    "corpus_audit": {
                        "chain": ["google/gemini-4-carbon"],
                        "generation": {"effort": "medium"},
                    },
                    "deep": {"chain": ["anthropic/claude-opus-5-5"]},
                },
                "models": {
                    "openrouter/openai/gpt-6.1-terra": {
                        "provider": "openrouter",
                        "max_tokens": 128000,
                        "capabilities": {
                            "reasoning_effort": {
                                "supported": True,
                                "values": ["none", "low", "medium", "high"],
                            }
                        },
                    },
                    "google/gemini-4-carbon": {
                        "provider": "google",
                        "max_tokens": 65536,
                        "capabilities": {
                            "thinking_level": {
                                "supported": True,
                                "values": ["low", "medium", "high", "xhigh"],
                            }
                        },
                    },
                    "google/gemini-4-neon": {
                        "provider": "google",
                        "max_tokens": 65536,
                        "capabilities": {
                            "thinking_level": {
                                "supported": True,
                                "values": ["low", "medium", "high", "xhigh"],
                            }
                        },
                    },
                },
                "retired": {"openrouter": [], "google": []},
            }
        ),
        encoding="utf-8",
    )
    old_config = os.environ.get("AGENT_DO_MODELS_FILE")
    try:
        os.environ["AGENT_DO_MODELS_FILE"] = str(config)
        fast = resolve("fast")
        require(
            fast["provider"] == "openrouter"
            and fast["model"] == "openai/gpt-6.1-terra",
            f"unexpected OpenRouter fast resolution: {fast}",
        )
        require(
            generation_params("openai/gpt-6.1-terra", "openrouter", "fast")
            == {"reasoning": {"effort": "none"}},
            "OpenRouter fast effort=none did not map cleanly",
        )
        require(
            generation_params(
                "openai/gpt-6.1-terra",
                "openrouter",
                "fast",
                effort_override="low",
            )
            == {"reasoning": {"effort": "low"}},
            "OpenRouter fast effort_override=low did not map cleanly",
        )
        os.environ["AGENT_DO_AI_EFFORT"] = "high"
        try:
            require(
                generation_params(
                    "openai/gpt-6.1-terra",
                    "openrouter",
                    "fast",
                    effort_override="low",
                )
                == {"reasoning": {"effort": "high"}},
                "AGENT_DO_AI_EFFORT must still outrank effort_override",
            )
        finally:
            os.environ.pop("AGENT_DO_AI_EFFORT", None)
        vision = resolve("vision")
        require(
            vision["provider"] == "google" and vision["model"] == "gemini-4-neon",
            f"unexpected Google vision resolution: {vision}",
        )
        require(
            generation_params("gemini-4-neon", "google", "vision")
            == {"thinkingConfig": {"thinkingLevel": "HIGH"}},
            "Google vision thinkingLevel=HIGH did not map cleanly",
        )
        corpus_audit = resolve("corpus_audit")
        require(
            corpus_audit["provider"] == "google"
            and corpus_audit["model"] == "gemini-4-carbon",
            f"unexpected Google corpus_audit resolution: {corpus_audit}",
        )
        require(
            generation_params("gemini-4-carbon", "google", "corpus_audit")
            == {"thinkingConfig": {"thinkingLevel": "MEDIUM"}},
            "Google corpus_audit thinkingLevel=MEDIUM did not map cleanly",
        )
    finally:
        if old_config is None:
            os.environ.pop("AGENT_DO_MODELS_FILE", None)
        else:
            os.environ["AGENT_DO_MODELS_FILE"] = old_config


def check_cross_provider_fallback(tmp: Path) -> None:
    import ai_router

    config = tmp / "fallback-models.yaml"
    config.write_text(
        json.dumps(
            {
                "version": 1,
                "roles": {
                    "fast": {
                        "chain": ["anthropic/missing-model", "openai/live-openai"],
                        "generation": {"effort": "low"},
                    },
                    "vision": {"chain": ["openai/live-openai"]},
                    "deep": {"chain": ["openai/live-openai"]},
                },
                "models": {
                    "openai/live-openai": {
                        "provider": "openai",
                        "max_tokens": 128,
                        "capabilities": {
                            "reasoning_effort": {
                                "supported": True,
                                "values": ["low", "max"],
                            },
                        },
                        "generation": {"reasoning": {"effort": "max"}},
                    }
                },
                "retired": {"anthropic": [], "openai": []},
            }
        ),
        encoding="utf-8",
    )

    class MissingModelError(Exception):
        status_code = 404

    class FakeAnthropicClient:
        def __init__(self, **_kwargs):
            self.messages = self

        def create(self, **_kwargs):
            raise MissingModelError("missing")

    class FakeOpenAIClient:
        def __init__(self, **_kwargs):
            self.responses = self

        def create(self, **kwargs):
            require(
                kwargs["model"] == "live-openai", f"wrong fallback request: {kwargs}"
            )
            require(
                kwargs["reasoning"] == {"effort": "low"},
                f"reasoning params lost: {kwargs}",
            )
            return SimpleNamespace(output_text="ok")

    old_anthropic, old_openai = ai_router.anthropic, ai_router.openai
    old_config = os.environ.get("AGENT_DO_MODELS_FILE")
    try:
        os.environ["AGENT_DO_MODELS_FILE"] = str(config)
        os.environ["AGENT_DO_HOME"] = str(tmp / "agent-home")
        os.environ["ANTHROPIC_API_KEY"] = "fake-anthropic"
        os.environ["OPENAI_API_KEY"] = "fake-openai"
        ai_router.anthropic = SimpleNamespace(Anthropic=FakeAnthropicClient)
        ai_router.openai = SimpleNamespace(OpenAI=FakeOpenAIClient)
        response = ai_router.llm_call(
            "fast", [{"role": "user", "content": "hello"}], max_tokens=64
        )
        require(
            response.provider == "openai" and response.text == "ok",
            f"cross-provider fallback failed: {response}",
        )
        os.environ.pop("ANTHROPIC_API_KEY", None)
        response = ai_router.llm_call(
            "fast", [{"role": "user", "content": "hello"}], max_tokens=64
        )
        require(
            response.provider == "openai",
            f"unconfigured optional provider was not skipped: {response}",
        )
    finally:
        ai_router.anthropic, ai_router.openai = old_anthropic, old_openai
        if old_config is None:
            os.environ.pop("AGENT_DO_MODELS_FILE", None)
        else:
            os.environ["AGENT_DO_MODELS_FILE"] = old_config


def check_doctor_retired_vs_unavailable(tmp: Path) -> None:
    import models as models_module

    config = {
        "roles": {
            "fast": {"chain": ["anthropic/retired-model", "openai/restricted-model"]},
            "vision": {"chain": []},
            "deep": {"chain": []},
        },
        "models": {},
        "retired": {"anthropic": [], "openai": []},
    }

    original_request = models_module._provider_request

    def forbidden_request(provider: str, _url: str):
        raise models_module.ProviderProbeError(provider, 403, "forbidden")

    models_module._provider_request = forbidden_request
    try:
        forbidden_status, _ = models_module.probe_provider_model(
            "openai", "restricted-model"
        )
    finally:
        models_module._provider_request = original_request
    require(forbidden_status == "unavailable", "mock 403 must classify as unavailable")

    def probe(provider: str, _model: str):
        return (
            ("retired", None) if provider == "anthropic" else (forbidden_status, None)
        )

    report = doctor_report(
        config,
        fetch_models=lambda _provider: [],
        probe_model=probe,
        credential_present=lambda _provider: True,
    )
    require(
        report["retired_candidates"] == {"anthropic": ["retired-model"]},
        f"403 became retirement: {report}",
    )
    restricted = next(item for item in report["models"] if item["provider"] == "openai")
    require(
        restricted["status"] == "unavailable",
        f"credential-scoped model misclassified: {report}",
    )

    fix_path = tmp / "doctor-fix.yaml"
    fix_path.write_text(json.dumps(config), encoding="utf-8")
    old_path = os.environ.get("AGENT_DO_MODELS_FILE")
    try:
        os.environ["AGENT_DO_MODELS_FILE"] = str(fix_path)
        apply_doctor_fixes(report, config)
        fixed = load_config()
    finally:
        if old_path is None:
            os.environ.pop("AGENT_DO_MODELS_FILE", None)
        else:
            os.environ["AGENT_DO_MODELS_FILE"] = old_path
    require(
        fixed["retired"]["anthropic"] == ["retired-model"],
        f"verified retirement not persisted: {fixed}",
    )
    require(
        fixed["retired"]["openai"] == [],
        f"unavailable model persisted as retired: {fixed}",
    )


def check_bundled_chains_and_preview_doctor_guard(tmp: Path) -> None:
    import models as models_module

    old_path = os.environ.get("AGENT_DO_MODELS_FILE")
    try:
        os.environ.pop("AGENT_DO_MODELS_FILE", None)
        bundled = load_config()
    finally:
        if old_path is not None:
            os.environ["AGENT_DO_MODELS_FILE"] = old_path

    roles = bundled.get("roles") or {}
    records = bundled.get("models") or {}
    expected_primaries = {
        "fast": "openrouter/openai/gpt-6.1-terra",
        "steward_intake": "anthropic/claude-opus-5-5",
        "steward_board": "anthropic/claude-opus-5-5",
        "vision": "google/gemini-4-neon",
        "code": "anthropic/claude-sonnet-5-5",
        "page_edit": "anthropic/claude-opus-5-5",
        "deep": "anthropic/claude-opus-5-5",
        "corpus_audit": "google/gemini-4-carbon",
        "media": "google/gemini-nano-banana-3",
    }
    require(
        roles["page_edit"]["chain"][1] == "google/gemini-4-neon",
        f"page_edit #2 fallback must be google/gemini-4-neon: {roles['page_edit']['chain']}",
    )
    require(
        roles["page_edit"].get("generation", {}).get("effort") == "high",
        f"page_edit effort must be high: {roles['page_edit']}",
    )
    for role, expected_primary in expected_primaries.items():
        chain = roles[role]["chain"]
        require(
            chain[0] == expected_primary,
            f"role '{role}' primary drifted from {expected_primary}: {chain}",
        )
        ga_tails = [ref for ref in chain if records.get(ref, {}).get("tier") == "ga"]
        require(
            bool(ga_tails),
            f"role '{role}' lacks a public GA fallback in chain: {chain}",
        )
        for ga_ref in ga_tails:
            rec = records[ga_ref]
            require(
                bool(rec.get("source")) and bool(rec.get("verified")),
                f"GA fallback {ga_ref} must carry source and verified fields: {rec}",
            )

    # Simulate probing the bundled models.yaml with standard public keys that
    # list ONLY public GA models and return 404 on every frontier/preview ID.
    ga_listings = {
        "anthropic": [
            {
                "id": "claude-opus-4-6",
                "max_input_tokens": 1000000,
                "max_tokens": 128000,
                "capabilities": records["anthropic/claude-opus-4-6"]["capabilities"],
            },
            {
                "id": "claude-haiku-4-5-20251001",
                "max_input_tokens": 200000,
                "max_tokens": 64000,
                "capabilities": records["anthropic/claude-haiku-4-5-20251001"][
                    "capabilities"
                ],
            },
        ],
        "google": [
            {"id": "gemini-2.5-pro"},
            {"id": "gemini-2.5-flash"},
            {"id": "gemini-2.5-flash-image"},
        ],
        "openai": [{"id": "gpt-4.1"}],
        "openrouter": [{"id": "openai/gpt-4.1"}],
    }

    original_request = models_module._provider_request

    def not_found_request(provider: str, _url: str):
        raise models_module.ProviderProbeError(provider, 404, "not found")

    models_module._provider_request = not_found_request
    try:
        report = doctor_report(
            bundled,
            fetch_models=lambda provider: ga_listings.get(provider, []),
            probe_model=models_module.probe_provider_model,
            credential_present=lambda _provider: True,
        )
    finally:
        models_module._provider_request = original_request

    require(
        report["ok"] is True,
        f"public-key doctor probe must succeed without error: {report}",
    )
    require(
        report["retired_candidates"] == {},
        f"frontier/preview 404s must never become retired_candidates: {report}",
    )
    preview_statuses = {
        f"{item['provider']}/{item['model']}": item["status"]
        for item in report["models"]
    }
    for frontier_ref in (
        "google/gemini-4-neon",
        "google/gemini-nano-banana-3",
        "anthropic/claude-opus-5-5",
        "openrouter/openai/gpt-6.1-terra",
    ):
        require(
            preview_statuses.get(frontier_ref) == "preview_unavailable",
            f"expected preview_unavailable for {frontier_ref}, got: {preview_statuses.get(frontier_ref)}",
        )

    seeded_text = "# preserve comment header\n" + (ROOT / "models.yaml").read_text(
        encoding="utf-8"
    )
    guarded_path = tmp / "guarded-models.yaml"
    guarded_path.write_text(seeded_text, encoding="utf-8")
    old_models_env = os.environ.get("AGENT_DO_MODELS_FILE")
    try:
        os.environ["AGENT_DO_MODELS_FILE"] = str(guarded_path)
        fixed = apply_doctor_fixes(report, bundled)
    finally:
        if old_models_env is None:
            os.environ.pop("AGENT_DO_MODELS_FILE", None)
        else:
            os.environ["AGENT_DO_MODELS_FILE"] = old_models_env

    for provider_retired in (fixed.get("retired") or {}).values():
        require(
            "gemini-4-neon" not in provider_retired
            and "gemini-nano-banana-3" not in provider_retired
            and "claude-opus-5-5" not in provider_retired,
            f"frontier model destructively retired: {fixed['retired']}",
        )


def check_role_timeouts(tmp: Path) -> None:
    """Per-role timeouts: vision 150s, code 90s, explicit numbers win."""
    import ai_router

    saved = {
        key: os.environ.get(key)
        for key in (
            "AGENT_DO_MODELS_FILE",
            "AGENT_DO_MODEL_VISION",
            "AGENT_DO_MODEL_CODE",
            "ANTHROPIC_API_KEY",
            "OPENAI_API_KEY",
            "OPENROUTER_API_KEY",
            "GOOGLE_API_KEY",
        )
    }
    original_google = ai_router._google_call
    original_anthropic = ai_router._anthropic_call
    captured: list[tuple[str, str, float]] = []

    def fake_call(provider: str):
        def _call(role, model, messages, **kwargs):
            captured.append((provider, role, kwargs["timeout_seconds"]))
            return ai_router.LLMResponse(
                text="{}", provider=provider, model=model, raw=None
            )

        return _call

    try:
        for key in saved:
            os.environ.pop(key, None)
        bundled = load_config()
        roles = bundled.get("roles") or {}
        require(
            roles["vision"].get("timeout") == 150,
            f"models.yaml roles.vision.timeout must be 150: {roles['vision']}",
        )
        require(
            roles["code"].get("timeout") == 90,
            f"models.yaml roles.code.timeout must be 90: {roles['code']}",
        )
        require(
            roles["page_edit"].get("timeout") == 150,
            f"models.yaml roles.page_edit.timeout must be 150: {roles['page_edit']}",
        )
        require(
            ai_router.role_timeout_seconds("vision") == 150.0,
            "vision role timeout did not resolve to 150s",
        )
        require(
            ai_router.role_timeout_seconds("code") == 90.0,
            "code role timeout did not resolve to 90s",
        )
        require(
            ai_router.role_timeout_seconds("page_edit") == 150.0,
            "page_edit role timeout did not resolve to 150s",
        )
        require(
            ai_router.role_timeout_seconds("fast")
            == ai_router.DEFAULT_CLIENT_TIMEOUT_SECONDS
            == 30.0,
            "roles without a timeout must fall back to the 30s client default",
        )
        require(
            ai_router.role_timeout_seconds("no-such-role") == 30.0,
            "unknown roles must fall back to the 30s client default",
        )

        ai_router._google_call = fake_call("google")
        ai_router._anthropic_call = fake_call("anthropic")
        os.environ["GOOGLE_API_KEY"] = "test-google-key"
        ai_router.llm_call("vision", [{"role": "user", "content": "hi"}])
        require(
            captured[-1] == ("google", "vision", 150.0),
            f"llm_call(vision) must pass the 150s role timeout: {captured}",
        )
        ai_router.llm_call(
            "vision", [{"role": "user", "content": "hi"}], timeout_seconds=12
        )
        require(
            captured[-1] == ("google", "vision", 12),
            f"explicit timeout_seconds must win over the role timeout: {captured}",
        )
        os.environ.pop("GOOGLE_API_KEY", None)
        os.environ["ANTHROPIC_API_KEY"] = "test-anthropic-key"
        if ai_router.anthropic is not None:
            ai_router.llm_call("code", [{"role": "user", "content": "hi"}])
            require(
                captured[-1] == ("anthropic", "code", 90.0),
                f"llm_call(code) must pass the 90s role timeout: {captured}",
            )

        broken = tmp / "timeout-models.yaml"
        broken.write_text(
            json.dumps(
                {
                    "version": 1,
                    "roles": {
                        "vision": {"chain": ["google/x"], "timeout": "slow"},
                        "code": {"chain": ["google/x"], "timeout": -5},
                        "deep": {"chain": ["google/x"], "timeout": True},
                    },
                    "models": {},
                }
            ),
            encoding="utf-8",
        )
        os.environ["AGENT_DO_MODELS_FILE"] = str(broken)
        for role in ("vision", "code", "deep"):
            require(
                ai_router.role_timeout_seconds(role) == 30.0,
                f"malformed {role} timeout must fall back to 30s",
            )
    finally:
        ai_router._google_call = original_google
        ai_router._anthropic_call = original_anthropic
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


if __name__ == "__main__":
    main()
