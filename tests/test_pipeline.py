"""Unit tests for heading token validation, fallback/retry handling, and workflow config."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from google.genai import errors as genai_errors

from wiki_pipeline.code_protector import (
    find_glued_token_lines,
    is_single_heading_line,
    lock_protected_constructs,
    restore_protected_constructs,
)
from wiki_pipeline.config import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_GEMINI_TIMEOUT_MS,
    MIN_GEMINI_TIMEOUT_MS,
    PROJECT_ROOT,
    SERIES_4_FALLBACK_MODELS,
    PipelineConfig,
    validate_gemini_4_plus_model,
)
from wiki_pipeline.qa_gate import run_qa_gate
from wiki_pipeline.ref_manager import lock_references, restore_references
from wiki_pipeline.writer import (
    GeminiSectionWriter,
    _format_short_api_error,
    split_into_sections,
)


class _DummyResponse:
    def __init__(self, text: str) -> None:
        self.text = text
        self.candidates = []


class HeadingTokenValidationTests(unittest.TestCase):
    """Verify locked tokens inside valid headings pass while glued headings fail."""

    def test_valid_headings_with_locked_tokens_are_allowed(self) -> None:
        valid_cases = [
            "==__CODE_001__==\nمتن بخش دربارهٔ این برچسب.",
            "=== __CODE_002__ ===\nجزئیات فنی.",
            "== برچسب __CODE_003__ در الگو ==\nتوضیح.",
            "== __CODE_004__ و __MAGIC_001__ ==\nمتن.",
            "== بخش __REF_001__ ==\nمتن.",
        ]
        for case in valid_cases:
            heading_line = case.splitlines()[0]
            self.assertTrue(is_single_heading_line(heading_line), f"Expected valid heading: {heading_line!r}")
            self.assertEqual(find_glued_token_lines(case), [], f"False positive on: {case!r}")

            tokens = [t for t in ("__CODE_001__", "__CODE_002__", "__CODE_003__", "__CODE_004__", "__MAGIC_001__") if t in case]
            refs = ["__REF_001__"] if "__REF_001__" in case else []
            issues = GeminiSectionWriter._validate_section(case, case, refs, tokens)
            self.assertEqual(issues, [], f"Unexpected validation issues for {case!r}: {issues}")

    def test_invalid_glued_heading_or_file_lines_are_flagged(self) -> None:
        invalid_cases = [
            "some text __CODE_001__==Next Heading==",
            "__CODE_001__==Next Heading==",
            "text __REF_001__ ==Next Heading==",
            "==First== __CODE_001__==Second==",
            "==__CODE_001__== glued prose",
            "توضیح تصویر __CODE_001__File:Example.png",
            "متن __REF_001__پرونده:Example.png",
        ]
        for case in invalid_cases:
            self.assertTrue(find_glued_token_lines(case), f"Expected glued-line failure for: {case!r}")

        src = "Some text __CODE_001__\n\n==Next Heading==\nBody"
        bad_out = "متن __CODE_001__==سرصفحه بعدی==\nبدنه"
        issues = GeminiSectionWriter._validate_section(src, bad_out, [], ["__CODE_001__"])
        self.assertIn("Missing newline after locked token before heading or gallery file", issues)

    def test_ref_inside_heading_not_split_by_restore_or_qa_gate(self) -> None:
        src = "== Heading <ref>Source note</ref> ==\nBody paragraph with enough text."
        locked = lock_references(src)
        restored, missing, unknown = restore_references(locked.masked_text, locked.ref_map)
        self.assertEqual(missing, [])
        self.assertEqual(unknown, [])
        self.assertEqual(restored, src)

        _, report = run_qa_gate(src, restored, locked.ref_map)
        self.assertTrue(report.passed, f"QA failed on heading with ref: {report.failures}")

    def test_glued_ref_before_heading_still_fails_qa_gate(self) -> None:
        src = "Intro<ref>Note</ref>\n\n== Next ==\nBody text here."
        locked = lock_references(src)
        bad_fa = "مقدمه<ref>Note</ref>== بعدی ==\nمتن بدنه در اینجا."
        _, report = run_qa_gate(src, bad_fa, locked.ref_map)
        self.assertFalse(report.passed)
        self.assertIn("Heading glued onto the same line after </ref> tag.", report.failures)

    def test_infobox_tags_like_code_headings_roundtrip(self) -> None:
        wikitext = (
            "==<code>&lt;infobox&gt;</code>==\n"
            "The <code>&lt;infobox&gt;</code> tag holds all others.\n\n"
            "==<code>&lt;title&gt;</code>==\n"
            "The <code>&lt;title&gt;</code> tag states infobox title.\n"
        )
        r_lock = lock_references(wikitext)
        c_lock = lock_protected_constructs(r_lock.masked_text)
        section_tokens = [t for t in c_lock.all_tokens() if t in c_lock.masked_text]
        issues = GeminiSectionWriter._validate_section(c_lock.masked_text, c_lock.masked_text, [], section_tokens)
        self.assertEqual(issues, [])
        restored_c, mc, uc = restore_protected_constructs(c_lock.masked_text, c_lock)
        self.assertEqual((mc, uc), ([], []))
        self.assertEqual(restored_c.strip(), wikitext.strip())


class FallbackAndRetryTests(unittest.TestCase):
    """Verify Gemini 4+ enforcement, exhausted-model tracking, 503/504 backoff, and smart chunking."""

    def test_default_fallback_chain_and_gemini4_policy(self) -> None:
        self.assertEqual(DEFAULT_GEMINI_MODEL, "gemini-4-helium")
        self.assertNotIn("gemini-helium", SERIES_4_FALLBACK_MODELS)
        self.assertNotIn("gemini-4-neon", SERIES_4_FALLBACK_MODELS)
        self.assertNotIn("gemini-4-carbon", SERIES_4_FALLBACK_MODELS)
        self.assertEqual(SERIES_4_FALLBACK_MODELS, ("gemini-4-helium", "gemini-4-hydrogen"))

        for bad in (
            "",
            "gemini-helium",
            "gemini-2.5-flash",
            "gemini-3-pro",
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
            "gemini-4-flash",
        ):
            with self.assertRaises(ValueError, msg=f"Should reject model: {bad!r}"):
                validate_gemini_4_plus_model(bad)
            with self.assertRaises(ValueError):
                PipelineConfig(model=bad)
            with self.assertRaises(ValueError):
                GeminiSectionWriter(api_key="test-key", model=bad)

        with self.assertRaises(ValueError):
            GeminiSectionWriter(
                api_key="test-key",
                model="gemini-4-helium",
                fallback_models=("gemini-4-helium", "gemini-3.5-flash-lite"),
            )

        for good in ("gemini-4-helium", "gemini-4-hydrogen", "models/gemini-4-helium", "gemini-5-pro"):
            self.assertTrue(validate_gemini_4_plus_model(good).startswith("gemini-"))

        self.assertGreaterEqual(DEFAULT_GEMINI_TIMEOUT_MS, 180_000)
        self.assertEqual(MIN_GEMINI_TIMEOUT_MS, 180_000)
        w = GeminiSectionWriter(api_key="test-key", request_timeout_ms=60_000)
        self.assertGreaterEqual(w.request_timeout_ms, 180_000)

    def test_limit_zero_and_429_exhausted_models_skipped_without_looping(self) -> None:
        writer = GeminiSectionWriter(
            api_key="test-key",
            model="gemini-4-helium",
            delay_seconds=0.0,
            max_retries=5,
            fallback_models=("gemini-4-helium", "gemini-4-hydrogen"),
        )
        calls: list[str] = []

        def fake_generate_content(*, model: str, contents: str, config: object) -> _DummyResponse:
            calls.append(model)
            if model == "gemini-4-helium":
                raise genai_errors.ClientError(
                    429,
                    {
                        "error": {
                            "code": 429,
                            "status": "RESOURCE_EXHAUSTED",
                            "message": "Quota exceeded for metric: generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 0",
                        }
                    },
                )
            return _DummyResponse("ترجمه سالم")

        writer.client.models.generate_content = fake_generate_content  # type: ignore[method-assign]

        buf = io.StringIO()
        with redirect_stdout(buf):
            out1 = writer._call_model("prompt 1")
            out2 = writer._call_model("prompt 2")

        self.assertEqual(out1, "ترجمه سالم")
        self.assertEqual(out2, "ترجمه سالم")
        # Exhausted model never re-tried on subsequent call
        self.assertEqual(calls, ["gemini-4-helium", "gemini-4-hydrogen", "gemini-4-hydrogen"])
        self.assertIn("limit: 0", buf.getvalue())

        # When BOTH models exhaust daily quota, stop cleanly without looping back
        def exhaust_remaining(*, model: str, contents: str, config: object) -> _DummyResponse:
            calls.append(model)
            raise genai_errors.ClientError(
                429,
                {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "exceeded your current quota"}},
            )

        writer.client.models.generate_content = exhaust_remaining  # type: ignore[method-assign]
        with self.assertRaises(genai_errors.ClientError), redirect_stdout(io.StringIO()):
            writer._call_model("prompt 3")
        count_before = len(calls)
        with self.assertRaises(genai_errors.ClientError):
            writer._call_model("prompt 4")
        self.assertEqual(len(calls), count_before)

    def test_server_error_progressive_backoff_and_deprioritizes(self) -> None:
        writer = GeminiSectionWriter(
            api_key="test-key",
            model="gemini-4-helium",
            delay_seconds=0.0,
            max_retries=5,
            fallback_models=("gemini-4-helium", "gemini-4-hydrogen"),
        )
        calls: list[str] = []
        sleeps: list[float] = []

        def fake_generate_content(*, model: str, contents: str, config: object) -> _DummyResponse:
            calls.append(model)
            if model == "gemini-4-helium":
                raise genai_errors.ServerError(
                    503,
                    {
                        "error": {
                            "code": 503,
                            "status": "UNAVAILABLE",
                            "message": "This model is currently experiencing high demand.",
                        }
                    },
                )
            return _DummyResponse("خروجی سالم")

        writer.client.models.generate_content = fake_generate_content  # type: ignore[method-assign]

        buf = io.StringIO()
        with (
            patch("wiki_pipeline.writer.time.sleep", side_effect=lambda s: sleeps.append(s)),
            redirect_stdout(buf),
        ):
            out1 = writer._call_model("prompt 1")
            out2 = writer._call_model("prompt 2")

        self.assertEqual(out1, "خروجی سالم")
        self.assertEqual(out2, "خروجی سالم")
        # 1 initial + 3 progressive retries (15s -> 35s -> 60s) on failing gemini-4-helium, then stays on healthy gemini-4-hydrogen
        self.assertEqual(
            calls,
            ["gemini-4-helium"] * 4 + ["gemini-4-hydrogen", "gemini-4-hydrogen"],
        )
        self.assertEqual(len(sleeps), 3)
        self.assertGreaterEqual(sleeps[0], 15.0)
        self.assertGreaterEqual(sleeps[1], 35.0)
        self.assertGreaterEqual(sleeps[2], 60.0)
        logs = buf.getvalue()
        self.assertIn("HTTP 503 UNAVAILABLE", logs)
        self.assertIn("high demand", logs)

    def test_smart_chunking_small_single_call_and_heavy_balanced_split(self) -> None:
        w = GeminiSectionWriter(api_key="test-key", delay_seconds=0.0)

        small_doc = "Intro prose.\n\n== Usage ==\nShort usage guide.\n\n== Help ==\nMore details."
        small_plan = [p for p in w.plan_section_requests(small_doc) if p["kind"] == "llm"]
        self.assertEqual(len(small_plan), 1)

        para = "This is a detailed paragraph about Fandom Community Central documentation and CSS styling rules.\n\n"
        huge_single_section = "== Configuration ==\n" + (para * 95)
        self.assertGreater(len(huge_single_section), 8000)
        parts = split_into_sections(huge_single_section)
        self.assertGreaterEqual(len(parts), 2)
        for p in parts:
            self.assertLessEqual(len(p), 5300)

        heavy_plan = [p for p in w.plan_section_requests(huge_single_section) if p["kind"] == "llm"]
        self.assertGreaterEqual(len(heavy_plan), 2)

    def test_format_short_api_error(self) -> None:
        err = genai_errors.ServerError(
            503,
            {"error": {"code": 503, "status": "UNAVAILABLE", "message": "Service unavailable"}},
        )
        formatted = _format_short_api_error(err)
        self.assertIn("ServerError", formatted)
        self.assertIn("HTTP 503 UNAVAILABLE", formatted)


class WorkflowConfigTests(unittest.TestCase):
    """Ensure GitHub Actions cron schedule is disabled while workflow_dispatch and Gemini 4+ policy hold."""

    def test_workflow_schedule_disabled_and_gemini4_only(self) -> None:
        yml_path = PROJECT_ROOT / ".github" / "workflows" / "cc_sync.yml"
        content = yml_path.read_text(encoding="utf-8")
        active_lines = [line.strip() for line in content.splitlines() if line.strip() and not line.strip().startswith("#")]
        joined = "\n".join(active_lines)
        self.assertIn("workflow_dispatch:", active_lines)
        self.assertNotIn("schedule:", active_lines)
        self.assertFalse(any(line.startswith("- cron:") for line in active_lines))
        self.assertIn("gemini-4-helium", joined)
        self.assertNotIn("gemini-3", joined.lower())
        self.assertNotIn("flash", joined.lower())
        self.assertNotIn("gemini-helium", joined)


if __name__ == "__main__":
    unittest.main()
