#!/usr/bin/env python3
"""Unit and authority integration tests for `models.yaml` media role and `lib/ai_router.py` (`_google_call` schema + `media_call`)."""

from __future__ import annotations

from base64 import b64encode
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

import ai_router  # noqa: E402
import models  # noqa: E402
import quantities  # noqa: E402


class CrossLabRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, {}, clear=True))
        self.stack.enter_context(patch.object(ai_router, "anthropic", object()))
        self.stack.enter_context(patch.object(ai_router, "openai", object()))
        self.calls = []
        self.missing_families = set()
        for provider in ("anthropic", "openai", "openrouter", "google"):
            self.stack.enter_context(
                patch.object(
                    ai_router, f"_{provider}_call", side_effect=self.fake_call(provider)
                )
            )

    def fake_call(self, provider):
        def call(role, model, messages, **kwargs):
            self.calls.append((provider, model, kwargs))
            if models.model_family(provider, model) in self.missing_families:
                error = RuntimeError("model not found")
                error.status_code = 404
                raise error
            return ai_router.LLMResponse("ok", provider, model, None)

        return call

    def test_rival_selected_with_anthropic_credentials_present(self) -> None:
        for key, provider, model, family in (
            ("OPENROUTER_API_KEY", "openrouter", "openai/gpt-6.2-sol", "openai"),
            ("GOOGLE_API_KEY", "google", "gemini-4-neon", "google"),
        ):
            with (
                self.subTest(provider=provider),
                patch.dict(
                    os.environ,
                    {
                        "ANTHROPIC_API_KEY": "test",
                        key: "test",
                        "AGENT_DO_MODEL_STEWARD_INTAKE": "anthropic/claude-opus-5-5",
                    },
                    clear=True,
                ),
            ):
                response = ai_router.llm_call(
                    "steward_intake", [], exclude_families={"anthropic"}
                )
                self.assertEqual(
                    (response.provider, response.model, response.family),
                    (provider, model, family),
                )
                self.assertEqual(self.calls[-1][2]["timeout_seconds"], 180)
        self.assertEqual(len(self.calls), 2)

    def test_input_budget_uses_actual_credential_ready_model(self) -> None:
        with (
            patch.dict(os.environ, {"GOOGLE_API_KEY": "test"}),
            patch.object(
                ai_router, "input_token_budget", return_value=750000
            ) as budget,
        ):
            response = ai_router.llm_call(
                "steward_intake",
                [],
                input_tokens=700000,
                exclude_families={"anthropic"},
                strict_family_exclusion=True,
            )
        self.assertEqual(response.provider, "google")
        budget.assert_called_once_with(response.provider, response.model)
        self.assertEqual(len(self.calls), 1)

    def test_input_overflow_refuses_before_transport_including_fallback(self) -> None:
        with (
            patch.dict(
                os.environ, {"OPENROUTER_API_KEY": "test", "GOOGLE_API_KEY": "test"}
            ),
            patch.object(ai_router, "input_token_budget", side_effect=[750000, 150000]),
        ):
            self.missing_families = {"openai"}
            with self.assertRaisesRegex(
                ValueError, "complete input requires 700000.*budget is 150000"
            ):
                ai_router.llm_call(
                    "steward_intake",
                    [],
                    input_tokens=700000,
                    exclude_families={"anthropic"},
                    strict_family_exclusion=True,
                )
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][0], "openrouter")

    def test_legacy_calls_do_not_opt_into_input_admission(self) -> None:
        with (
            patch.dict(os.environ, {"GOOGLE_API_KEY": "test"}),
            patch.object(ai_router, "input_token_budget") as budget,
        ):
            ai_router.llm_call("steward_intake", [])
            budget.assert_not_called()
        for invalid in (-1, True, 1.5, "10"):
            with self.assertRaisesRegex(ValueError, "nonnegative integer"):
                ai_router.llm_call("steward_intake", [], input_tokens=invalid)

    def test_strict_missing_credentials_or_sdk_never_calls_same_lab(self) -> None:
        with (
            patch.dict(
                os.environ, {"ANTHROPIC_API_KEY": "test", "OPENAI_API_KEY": "test"}
            ),
            patch.object(ai_router, "openai", None),
        ):
            with self.assertRaisesRegex(
                RuntimeError, "steward_intake.*excluded families: anthropic"
            ):
                ai_router.llm_call(
                    "steward_intake",
                    [],
                    model_override="anthropic/custom",
                    exclude_families={" Anthropic "},
                    strict_family_exclusion=True,
                )
        self.assertEqual(self.calls, [])

    def test_fallback_exhausts_all_rivals_before_same_lab(self) -> None:
        with patch.dict(
            os.environ,
            {
                "ANTHROPIC_API_KEY": "test",
                "OPENAI_API_KEY": "test",
                "OPENROUTER_API_KEY": "test",
                "GOOGLE_API_KEY": "test",
            },
        ):
            self.missing_families = {"openai", "google"}
            response = ai_router.llm_call(
                "steward_intake", [], exclude_families={"anthropic"}
            )
        self.assertEqual(response.family, "anthropic")
        expected = models.candidates("steward_intake", exclude_families={"anthropic"})
        first_same = next(
            i for i, c in enumerate(expected) if c["family"] == "anthropic"
        )
        self.assertEqual(
            [(p, m) for p, m, _ in self.calls],
            [(c["provider"], c["model"]) for c in expected[: first_same + 1]],
        )

    def test_strict_exhaustion_never_falls_back_to_author(self) -> None:
        with patch.dict(
            os.environ, {"ANTHROPIC_API_KEY": "test", "OPENROUTER_API_KEY": "test"}
        ):
            self.missing_families = {"openai"}
            with self.assertRaisesRegex(RuntimeError, "model chain exhausted"):
                ai_router.llm_call(
                    "steward_intake",
                    [],
                    exclude_families={"anthropic"},
                    strict_family_exclusion=True,
                )
        self.assertTrue(self.calls)
        self.assertTrue(all(p == "openrouter" for p, _, _ in self.calls))

    def test_explicit_override_wins_only_in_preference_mode(self) -> None:
        with patch.dict(
            os.environ, {"ANTHROPIC_API_KEY": "test", "OPENROUTER_API_KEY": "test"}
        ):
            preferred = ai_router.llm_call(
                "steward_intake",
                [],
                model_override="anthropic/custom",
                exclude_families={"anthropic"},
            )
            strict = ai_router.llm_call(
                "steward_intake",
                [],
                model_override="anthropic/custom",
                exclude_families={"anthropic"},
                strict_family_exclusion=True,
            )
        self.assertEqual((preferred.model, preferred.family), ("custom", "anthropic"))
        self.assertEqual(strict.family, "openai")

    def test_family_receipt_compatibility_and_cap_tokens(self) -> None:
        self.assertEqual(
            ai_router.LLMResponse("ok", "openrouter", "openai/test", None).family, ""
        )
        with (
            patch.dict(os.environ, {"OPENROUTER_API_KEY": "test"}),
            patch.object(
                ai_router,
                "candidates",
                return_value=[{"provider": "openrouter", "model": "openai/test"}],
            ),
        ):
            self.assertEqual(ai_router.llm_call("steward_intake", []).family, "openai")
        with patch.object(ai_router, "load_config", return_value={}):
            self.assertEqual(ai_router._cap_tokens("openai", "test", 42), 42)


class ModelsMediaAuthorityTests(unittest.TestCase):
    def test_media_role_resolves_nano_banana_3_with_capabilities(self) -> None:
        self.assertIn("media", models.VALID_ROLES)
        resolved = models.resolve("media")
        self.assertEqual(resolved["provider"], "google")
        self.assertEqual(resolved["model"], "gemini-nano-banana-3")
        record = resolved["capabilities"]
        self.assertEqual(record["api_id"], "gemini-nano-banana-3")
        self.assertEqual(record["endpoint"], "generateContent")
        self.assertEqual(record["modalities"], ["text", "image"])
        caps = record["capabilities"]
        self.assertTrue(caps["image_input"]["supported"])
        self.assertTrue(caps["svg_layering"]["supported"])
        self.assertTrue(caps["layer_decomposition"]["supported"])

    def test_media_role_honors_env_override(self) -> None:
        with patch.dict(os.environ, {"AGENT_DO_MODEL_MEDIA": "google/gemini-4-neon"}):
            resolved = models.resolve("media")
            self.assertEqual(resolved["provider"], "google")
            self.assertEqual(resolved["model"], "gemini-4-neon")

    def test_quantity_authority_exposes_nano_banana_3_limits_with_provenance(
        self,
    ) -> None:
        min_plates = quantities.lookup("google.nano_banana_3.min_plates")
        max_plates = quantities.lookup("google.nano_banana_3.max_plates")
        timeout_s = quantities.lookup("google.nano_banana_3.timeout_s")

        self.assertEqual(min_plates["value"], 3)
        self.assertEqual(min_plates["unit"], "plates")
        self.assertTrue(min_plates["provenance"].get("source"))
        self.assertTrue(min_plates["provenance"].get("verified"))

        self.assertEqual(max_plates["value"], 6)
        self.assertEqual(max_plates["unit"], "plates")
        self.assertEqual(timeout_s["value"], 300)
        self.assertEqual(timeout_s["unit"], "seconds")

    def test_models_yaml_survives_doctor_roundtrip_without_comments(self) -> None:
        config = models.load_config()
        with tempfile.TemporaryDirectory() as tmp:
            copy_path = Path(tmp) / "models.yaml"
            with patch.dict(os.environ, {"AGENT_DO_MODELS_FILE": str(copy_path)}):
                models.write_config(config)
                reloaded = models.load_config()
                self.assertEqual(
                    reloaded["roles"]["media"]["chain"],
                    [
                        "google/gemini-nano-banana-3",
                        "google/gemini-2.5-flash-image",
                    ],
                )
                rec = reloaded["models"]["google/gemini-nano-banana-3"]
                self.assertEqual(rec["api_id"], "gemini-nano-banana-3")
                self.assertEqual(rec["verified"], "2026-12-14")
                lim = reloaded["limits"]["google/nano_banana_3"]
                self.assertEqual(lim["min_plates"]["value"], 3)
                self.assertEqual(lim["max_plates"]["value"], 6)
                self.assertEqual(lim["timeout_s"]["value"], 300)


class GoogleJsonSchemaTests(unittest.TestCase):
    def test_google_call_passes_both_response_mime_type_and_response_json_schema(
        self,
    ) -> None:
        schema = {
            "type": "object",
            "properties": {
                "clean": {"type": "boolean"},
                "defects": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["clean", "defects"],
        }
        captured: dict = {}

        def fake_post(url, headers, body, *, timeout_seconds, max_retries):
            captured["url"] = url
            captured["headers"] = headers
            captured["body"] = body
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": "internal spatial reasoning"},
                                {"text": json.dumps({"clean": True, "defects": []})},
                            ]
                        }
                    }
                ]
            }

        with (
            patch.dict(os.environ, {"GOOGLE_API_KEY": "test-google-key"}, clear=False),
            patch.object(ai_router, "_http_json_post", side_effect=fake_post),
        ):
            resp = ai_router._google_call(
                "vision",
                "gemini-4-neon",
                [{"role": "user", "content": "Audit this viewport"}],
                json_schema=schema,
                images=[],
                max_tokens=4096,
                timeout_seconds=30.0,
                max_retries=1,
            )

        self.assertEqual(resp.provider, "google")
        self.assertEqual(json.loads(resp.text), {"clean": True, "defects": []})
        gen_cfg = captured["body"]["generationConfig"]
        self.assertEqual(gen_cfg["responseMimeType"], "application/json")
        self.assertEqual(gen_cfg["responseJsonSchema"], schema)

    def test_google_call_omits_json_fields_when_no_schema_given(self) -> None:
        captured: dict = {}

        def fake_post(url, headers, body, *, timeout_seconds, max_retries):
            captured["body"] = body
            return {"candidates": [{"content": {"parts": [{"text": "plain reply"}]}}]}

        with (
            patch.dict(os.environ, {"GOOGLE_API_KEY": "test-google-key"}, clear=False),
            patch.object(ai_router, "_http_json_post", side_effect=fake_post),
        ):
            resp = ai_router._google_call(
                "vision",
                "gemini-4-neon",
                [{"role": "user", "content": "Hello"}],
                json_schema=None,
                images=[],
                max_tokens=1024,
                timeout_seconds=15.0,
                max_retries=0,
            )

        self.assertEqual(resp.text, "plain reply")
        gen_cfg = captured["body"]["generationConfig"]
        self.assertNotIn("responseMimeType", gen_cfg)
        self.assertNotIn("responseJsonSchema", gen_cfg)


class MediaCallTests(unittest.TestCase):
    def test_media_call_unary_svg_layering_and_ordered_inline_data_decoding(
        self,
    ) -> None:
        svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100"/></svg>'
        preview_png = b"\x89PNG\r\n\x1a\nfake-preview-bytes"
        captured: dict = {}

        def fake_post(url, headers, body, *, timeout_seconds, max_retries):
            captured["url"] = url
            captured["headers"] = headers
            captured["body"] = body
            captured["timeout_seconds"] = timeout_seconds
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": "planning layers"},
                                {"text": "Generated 2 semantic layers"},
                                {
                                    "inlineData": {
                                        "mimeType": "image/svg+xml",
                                        "data": b64encode(svg_bytes).decode("ascii"),
                                    }
                                },
                                {
                                    "inlineData": {
                                        "mimeType": "image/png",
                                        "data": b64encode(preview_png).decode("ascii"),
                                    }
                                },
                            ]
                        }
                    }
                ],
                "usageMetadata": {"promptTokenCount": 42, "candidatesTokenCount": 512},
            }

        with (
            patch.dict(os.environ, {"GOOGLE_API_KEY": "nb3-secret"}, clear=False),
            patch.object(ai_router, "_http_json_post", side_effect=fake_post),
        ):
            result = ai_router.media_call(
                "media",
                prompt="Create layered editorial SVG",
                image_config={
                    "task": "SVG_LAYERING",
                    "aspectRatio": "16:9",
                    "imageSize": "2K",
                },
                response_modalities=["TEXT", "IMAGE"],
            )

        self.assertIn(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-nano-banana-3:generateContent",
            captured["url"],
        )
        self.assertEqual(captured["headers"]["x-goog-api-key"], "nb3-secret")
        self.assertEqual(captured["timeout_seconds"], 300.0)

        # Must be strictly unary single-turn user contents
        contents = captured["body"]["contents"]
        self.assertEqual(len(contents), 1)
        self.assertEqual(contents[0]["role"], "user")
        self.assertEqual(
            contents[0]["parts"], [{"text": "Create layered editorial SVG"}]
        )

        gen_cfg = captured["body"]["generationConfig"]
        self.assertEqual(gen_cfg["responseModalities"], ["TEXT", "IMAGE"])
        self.assertEqual(
            gen_cfg["imageConfig"],
            {"task": "SVG_LAYERING", "aspectRatio": "16:9", "imageSize": "2K"},
        )

        self.assertEqual(result["model"], "gemini-nano-banana-3")
        self.assertEqual(result["text"], "Generated 2 semantic layers")
        self.assertEqual(len(result["inline_data"]), 2)
        self.assertEqual(
            result["inline_data"][0],
            {"mime_type": "image/svg+xml", "data": svg_bytes},
        )
        self.assertEqual(
            result["inline_data"][1],
            {"mime_type": "image/png", "data": preview_png},
        )
        self.assertEqual(result["usage"]["promptTokenCount"], 42)
        self.assertIsInstance(result["elapsed_ms"], int)

    def test_media_call_supports_input_images_and_thinking_level(self) -> None:
        plate0 = b"\x89PNG\r\n\x1a\nplate-0"
        plate1 = b"\x89PNG\r\n\x1a\nplate-1"
        plate2 = b"\x89PNG\r\n\x1a\nplate-2"
        captured: dict = {}

        def fake_post(url, headers, body, *, timeout_seconds, max_retries):
            captured["body"] = body
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "inlineData": {
                                        "mimeType": "image/png",
                                        "data": b64encode(p).decode("ascii"),
                                    }
                                }
                                for p in (plate0, plate1, plate2)
                            ]
                        }
                    }
                ]
            }

        with tempfile.TemporaryDirectory() as tmp:
            ref_webp = Path(tmp) / "scene.webp"
            ref_webp.write_bytes(b"RIFF\x00\x00\x00\x00WEBPfake")
            with (
                patch.dict(os.environ, {"GOOGLE_API_KEY": "nb3-secret"}, clear=False),
                patch.object(ai_router, "_http_json_post", side_effect=fake_post),
            ):
                result = ai_router.media_call(
                    "media",
                    prompt="Decompose into 3 RGBA layers",
                    images=[ref_webp],
                    image_config={
                        "task": "LAYER_DECOMPOSITION",
                        "background": "TRANSPARENT",
                    },
                    response_modalities=["IMAGE"],
                    thinking_level="high",
                    timeout=240,
                )

        parts = captured["body"]["contents"][0]["parts"]
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[0]["inlineData"]["mimeType"], "image/webp")
        self.assertEqual(parts[1], {"text": "Decompose into 3 RGBA layers"})
        self.assertEqual(
            captured["body"]["generationConfig"]["thinkingConfig"],
            {"thinkingLevel": "HIGH"},
        )
        self.assertEqual(
            [item["data"] for item in result["inline_data"]], [plate0, plate1, plate2]
        )

    def test_media_call_hydrates_google_api_key_from_creds_fallback(self) -> None:
        captured: dict = {}

        def fake_post(url, headers, body, *, timeout_seconds, max_retries):
            captured["headers"] = headers
            return {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}

        fake_proc = subprocess.CompletedProcess(
            args=["agent-do", "creds", "get", "GOOGLE_API_KEY", "--reveal"],
            returncode=0,
            stdout="hydrated-from-keychain\n",
            stderr="",
        )
        env_without_google = {
            k: v for k, v in os.environ.items() if k != "GOOGLE_API_KEY"
        }
        with (
            patch.dict(os.environ, env_without_google, clear=True),
            patch.object(
                ai_router, "_run_creds_reveal", return_value=fake_proc
            ) as run_mock,
            patch.object(ai_router, "_http_json_post", side_effect=fake_post),
        ):
            ai_router.media_call("media", prompt="Test creds fallback")

        run_mock.assert_called_once_with("GOOGLE_API_KEY")
        self.assertEqual(
            captured["headers"]["x-goog-api-key"], "hydrated-from-keychain"
        )

    def test_media_call_fails_closed_when_key_missing_everywhere(self) -> None:
        failed_proc = subprocess.CompletedProcess(
            args=["agent-do", "creds", "get", "GOOGLE_API_KEY", "--reveal"],
            returncode=1,
            stdout="",
            stderr="missing",
        )
        env_without_google = {
            k: v for k, v in os.environ.items() if k != "GOOGLE_API_KEY"
        }
        with (
            patch.dict(os.environ, env_without_google, clear=True),
            patch.object(ai_router, "_run_creds_reveal", return_value=failed_proc),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                ai_router.media_call("media", prompt="Should fail")
            self.assertIn("GOOGLE_API_KEY", str(ctx.exception))

    def test_media_call_falls_back_to_ga_flash_image_on_404_and_400_not_found(
        self,
    ) -> None:
        from urllib.error import HTTPError
        import io

        png_bytes = b"\x89PNG\r\n\x1a\nga-fallback-raster"
        called_urls: list[str] = []
        called_bodies: list[dict] = []

        for status_code, err_body in (
            (
                404,
                '{"error":{"code":404,"message":"models/gemini-nano-banana-3 is not found"}}',
            ),
            (
                400,
                '{"error":{"code":400,"message":"models/gemini-nano-banana-3 is not a valid model"}}',
            ),
        ):
            called_urls.clear()
            called_bodies.clear()

            def fake_post(
                url,
                headers,
                body,
                *,
                timeout_seconds,
                max_retries,
                sc=status_code,
                eb=err_body,
            ):
                called_urls.append(url)
                called_bodies.append(body)
                if "gemini-nano-banana-3" in url:
                    err = HTTPError(
                        url, sc, "Model Error", {}, io.BytesIO(eb.encode("utf-8"))
                    )
                    setattr(err, "_agent_do_error_body", eb)
                    raise err
                return {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"text": "Generated via GA fallback"},
                                    {
                                        "inlineData": {
                                            "mimeType": "image/png",
                                            "data": b64encode(png_bytes).decode(
                                                "ascii"
                                            ),
                                        }
                                    },
                                ]
                            }
                        }
                    ]
                }

            with (
                patch.dict(
                    os.environ, {"GOOGLE_API_KEY": "public-google-key"}, clear=False
                ),
                patch.object(ai_router, "_http_json_post", side_effect=fake_post),
            ):
                result = ai_router.media_call(
                    "media",
                    prompt="Generate clean raster hero",
                    thinking_level="HIGH",
                )

            self.assertEqual(len(called_urls), 2)
            self.assertIn("gemini-nano-banana-3:generateContent", called_urls[0])
            self.assertIn("gemini-2.5-flash-image:generateContent", called_urls[1])
            # GA gemini-2.5-flash-image declares thinking_level.supported=False, so thinkingConfig is omitted
            self.assertNotIn("thinkingConfig", called_bodies[1]["generationConfig"])
            self.assertEqual(result["model"], "gemini-2.5-flash-image")
            self.assertEqual(result["inline_data"][0]["data"], png_bytes)

    def test_media_call_emits_actionable_diagnostics_when_fallback_lacks_svg_or_layers(
        self,
    ) -> None:
        from urllib.error import HTTPError
        import io

        for task_name, expected_cap in (
            ("SVG_LAYERING", "svg_layering"),
            ("LAYER_DECOMPOSITION", "layer_decomposition"),
        ):
            called_urls: list[str] = []

            def fake_post(url, headers, body, *, timeout_seconds, max_retries):
                called_urls.append(url)
                err = HTTPError(url, 404, "Not Found", {}, io.BytesIO(b"not found"))
                raise err

            with (
                patch.dict(
                    os.environ, {"GOOGLE_API_KEY": "public-google-key"}, clear=False
                ),
                patch.object(ai_router, "_http_json_post", side_effect=fake_post),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    ai_router.media_call(
                        "media",
                        prompt="Decompose layered graphic",
                        image_config={"task": task_name, "aspectRatio": "16:9"},
                    )

            msg = str(ctx.exception)
            self.assertEqual(len(called_urls), 1)
            self.assertIn("gemini-nano-banana-3", msg)
            self.assertIn("gemini-2.5-flash-image", msg)
            self.assertIn(task_name, msg)
            self.assertIn(expected_cap, msg)
            self.assertIn("AGENT_DO_MODEL_MEDIA", msg)


if __name__ == "__main__":
    unittest.main(verbosity=2)
