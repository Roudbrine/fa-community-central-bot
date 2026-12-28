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
from wiki_pipeline.config import PROJECT_ROOT, SERIES_4_FALLBACK_MODELS
from wiki_pipeline.qa_gate import run_qa_gate
from wiki_pipeline.ref_manager import lock_references, restore_references
from wiki_pipeline.writer import GeminiSectionWriter, _format_short_api_error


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
    """Verify Free-Tier fallback chain excludes limit-0 models and skips/falls back rapidly."""

    def test_default_fallback_chain_excludes_limit_zero_models(self) -> None:
        self.assertNotIn("gemini-4-neon", SERIES_4_FALLBACK_MODELS)
        self.assertNotIn("gemini-4-carbon", SERIES_4_FALLBACK_MODELS)
        self.assertEqual(
            SERIES_4_FALLBACK_MODELS,
            ("gemini-4-helium", "gemini-helium", "gemini-4-hydrogen"),
        )

    def test_limit_zero_model_skipped_immediately_without_retries(self) -> None:
        writer = GeminiSectionWriter(
            api_key="test-key",
            model="gemini-4-neon",
            delay_seconds=0.0,
            max_retries=5,
            fallback_models=("gemini-4-neon", "gemini-helium"),
        )
        calls: list[str] = []

        def fake_generate_content(*, model: str, contents: str, config: object) -> _DummyResponse:
            calls.append(model)
            if model == "gemini-4-neon":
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
        # gemini-4-neon called only once total (skipped immediately on limit: 0 and excluded on 2nd call)
        self.assertEqual(calls, ["gemini-4-neon", "gemini-helium", "gemini-helium"])
        self.assertIn("limit: 0", buf.getvalue())

    def test_server_error_caps_retries_prints_http_code_and_deprioritizes(self) -> None:
        writer = GeminiSectionWriter(
            api_key="test-key",
            model="gemini-4-helium",
            delay_seconds=0.0,
            max_retries=5,
            fallback_models=("gemini-4-helium", "gemini-helium"),
        )
        calls: list[str] = []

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
        with patch("wiki_pipeline.writer.time.sleep", return_value=None), redirect_stdout(buf):
            out1 = writer._call_model("prompt 1")
            out2 = writer._call_model("prompt 2")

        self.assertEqual(out1, "خروجی سالم")
        self.assertEqual(out2, "خروجی سالم")
        # Only 2 tries on failing gemini-4-helium (not 5!), then stays on healthy gemini-helium
        self.assertEqual(calls, ["gemini-4-helium", "gemini-4-helium", "gemini-helium", "gemini-helium"])
        logs = buf.getvalue()
        self.assertIn("HTTP 503 UNAVAILABLE", logs)
        self.assertIn("high demand", logs)

    def test_format_short_api_error(self) -> None:
        err = genai_errors.ServerError(
            503,
            {"error": {"code": 503, "status": "UNAVAILABLE", "message": "Service unavailable"}},
        )
        formatted = _format_short_api_error(err)
        self.assertIn("ServerError", formatted)
        self.assertIn("HTTP 503 UNAVAILABLE", formatted)


class WorkflowConfigTests(unittest.TestCase):
    """Ensure GitHub Actions cron schedule is disabled while workflow_dispatch remains active."""

    def test_workflow_schedule_disabled(self) -> None:
        yml_path = PROJECT_ROOT / ".github" / "workflows" / "cc_sync.yml"
        content = yml_path.read_text(encoding="utf-8")
        active_lines = [line.strip() for line in content.splitlines() if line.strip() and not line.strip().startswith("#")]
        self.assertIn("workflow_dispatch:", active_lines)
        self.assertFalse(any(line.startswith("schedule:") or line.startswith("- cron:") for line in active_lines))


if __name__ == "__main__":
    unittest.main()
