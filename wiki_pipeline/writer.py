"""Section-by-section Gemini API writer for Community Central FA with strict placeholder preservation."""

from __future__ import annotations

import json
import math
import random
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types

from .code_protector import (
    CodeLockResult,
    find_glued_token_lines,
    find_lock_tokens,
    normalize_loose_lock_tokens,
)
from .config import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_GEMINI_TIMEOUT_MS,
    DEFAULT_GLOSSARY_PATH,
    MIN_GEMINI_TIMEOUT_MS,
    SERIES_4_FALLBACK_MODELS,
    validate_gemini_4_plus_model,
)
from .qa_gate import BANNED_BOILERPLATE_PATTERNS, _count_nospace_chars, extract_pure_text
from .ref_manager import find_tokens

_H2_SPLIT_RE = re.compile(r"(?m)^(?===[^=\n].*?==\s*$)")
_H3_SPLIT_RE = re.compile(r"(?m)^(?====[^=\n].*?===\s*$)")
_H2_LINE_RE = re.compile(r"(?m)^==[^=\n].*?==\s*$")
_H2_CAPTURE_RE = re.compile(r"^==\s*([^=\n]+?)\s*==\s*$")
_ALL_HEADINGS_RE = re.compile(r"(?m)^={2,6}[^=\n].*?={2,6}\s*$")
_CODE_FENCE_RE = re.compile(r"^\s*```[a-zA-Z0-9_-]*\s*\n|\n\s*```\s*$")
_FILE_LINK_NAME_RE = re.compile(
    r"\[\[(?:File|Image|پرونده|تصویر)\s*:\s*([^|\]]+)",
    re.I,
)
_GALLERY_BLOCK_RE = re.compile(r"<gallery\b[^>]*>(.*?)</gallery>", re.S | re.I)

_STANDARD_BYPASS_H2: dict[str, str] = {
    "see also": "جستارهای وابسته",
    "references": "منابع",
    "notes": "یادداشت‌ها",
    "external links": "پیوند به بیرون",
    "further help and feedback": "راهنمایی بیشتر و بازخورد",
}
_PROSE_TEMPLATE_PREFIXES = (
    "notice",
    "message box",
    "ombox",
    "ambox",
    "hatnote",
    "for",
    "about",
    "main",
    "see also",
    "centralhelpboxcontents",
    "mainpage",
)
_HTML_WRAPPER_TAG_RE = re.compile(r"</?(?:div|span|center|references|br|hr)\b[^>]*>", re.I)
_SIMPLE_WIKILINK_RE = re.compile(r"\[\[(?!(?:Category|رده|File|Image|پرونده|تصویر)\s*:)[^\]|\n]+\]\]", re.I)
_BARE_EXT_LINK_RE = re.compile(r"\[(?:https?://[^\s\]]+|__URL_\d{3,}__)\]")
_RAW_OPEN_TAG_RE = re.compile(r"<(syntaxhighlight|source|pre|nowiki|gallery|templatedata|math|ref)\b(?:[^>]*)>", re.I)
_SMALL_PAGE_SINGLE_CALL_CHARS = 5500
_HEAVY_CHUNK_TARGET_MAX_CHARS = 5000
_SERVER_BACKOFF_SECONDS: tuple[float, ...] = (15.0, 35.0, 60.0)

SYSTEM_INSTRUCTION = """You are an expert Persian (Farsi) Fandom Community Central editor and technical documentation writer.
Your job is to translate and adapt English Community Central (MediaWiki/Fandom Help, Hub, and Policy) wikitext sections into natural, accurate, authoritative, fluent Persian MediaWiki wikitext.

MANDATORY RULES:
1. COMPLETENESS & NO SUMMARIZATION:
   - Translate 100% of all prose, bullet points, step-by-step instructions, warnings, tips, table headers/cells, and explanations.
   - NEVER summarize, omit, truncate, or skip any sentence, bullet point, table row, or technical note.
   - Write natural, clear technical Persian prose suitable for wiki editors and administrators—never robotic literal calques or filler fluff.

2. STRICT PLACEHOLDER TOKEN LOCKING:
   - The source contains locked immutable tokens: __REF_001__, __CODE_001__, __MAGIC_001__, __TPLPARAM_001__, __URL_001__, __IW_001__.
   - Preserve EVERY locked token EXACTLY verbatim (same letters, digits, underscores, zero spaces inside, no bolding ** around them).
   - NEVER translate, inspect/alter, drop, or invent any __REF_XXX__, __CODE_XXX__, __MAGIC_XXX__, __TPLPARAM_XXX__, __URL_XXX__, or __IW_XXX__ token.
   - Keep line breaks after tokens intact: NEVER glue a heading (== ... ==) or File:... line onto the same line right after a token.
   - Notice __TPLPARAM_XXX__ represents a locked template parameter key (e.g. | __TPLPARAM_001__ = ...): keep __TPLPARAM_XXX__= untouched and translate ONLY the human-readable value after '=' (unless the value is a CSS class, code, or filename).

3. HEADINGS, TEMPLATES, AND INTERNAL LINKS:
   - Preserve the EXACT number and level of headings (== Heading ==, === Subheading ===, etc.). Translate heading titles into natural Persian.
   - Preserve all MediaWiki templates ({{...}}) and wikitables ({|, |-, !, |, |}). Never translate template names or CSS/HTML attributes.
   - For piped external links [__URL_001__ label] and interwiki links [[__IW_001__|label]], keep __URL_XXX__ / __IW_XXX__ untouched and translate ONLY the display label into Persian.
   - For internal Help/Project links like [[Help:Templates|templates]] or [[Help:VisualEditor]], preserve the link target (or translate ONLY the display label after '|', e.g., [[Help:Templates|الگوها]]) unless the target is mapped via the database.

4. FILES, IMAGES, AND CATEGORIES:
   - NEVER translate or modify filenames in [[File:...]], [[Image:...]], |image=..., or <gallery> lines (translate ONLY captions). Never write [[فایل:...]].
   - Keep every <gallery> entry on its own separate line.
   - ONLY emit [[Category:...]] / [[رده:...]] lines if [[Category:...]] appears in the current source section (translate category names to Persian [[رده:...]]).

5. PERSIAN ORTHOGRAPHY & TERMINOLOGY CONSISTENCY:
   - Always use Persian ی and ک (NEVER Arabic ي or ك).
   - Always refer to Fandom consistently as «فندوم» (never the outdated name «ویکیا» unless referring to historical context, and avoid «فن‌دام»).
   - Use proper Persian half-spaces (ZWNJ, نیم‌فاصله) in words like می‌شود، نمی‌شود، جعبه‌اطلاعات، ویکی‌متن، صفحه‌ها، راهنماها.
   - Output ONLY raw MediaWiki wikitext for this section—no markdown code fences (```) and no commentary."""


@dataclass(slots=True)
class SectionResult:
    """Result of writing one level-2 section."""

    index: int
    heading: str
    english_wikitext: str
    persian_wikitext: str
    expected_ref_tokens: list[str]
    expected_lock_tokens: list[str]
    attempts: int = 1


@dataclass(slots=True)
class ArticleWriteResult:
    """Aggregated output of writing an entire Community Central article section by section."""

    source_title: str
    fa_title: str
    model_used: str
    persian_wikitext: str
    sections: list[SectionResult] = field(default_factory=list)
    api_calls: int = 0
    bypassed_sections: int = 0
    batched_calls: int = 0
    used_batching: bool = False


def _strip_balanced_templates(body: str) -> tuple[str, bool]:
    """Strip balanced {{...}} calls when they contain no prose arguments; return (stripped, ok)."""
    out: list[str] = []
    i = 0
    n = len(body)
    while i < n:
        if body[i : i + 2] == "{{":
            depth = 1
            j = i + 2
            while j < n - 1 and depth > 0:
                if body[j : j + 2] == "{{":
                    depth += 1
                    j += 2
                elif body[j : j + 2] == "}}":
                    depth -= 1
                    j += 2
                else:
                    j += 1
            if depth != 0:
                return body, False
            tpl_inner = body[i + 2 : j - 2].strip()
            tpl_name = re.sub(r"\s+", " ", tpl_inner.split("|", 1)[0].strip().lower())
            if any(tpl_name == p or tpl_name.startswith(p + " ") for p in _PROSE_TEMPLATE_PREFIXES):
                return body, False
            if re.search(r"\|\s*(?:description|caption|note|text|title|quote)\s*=", tpl_inner, re.I):
                return body, False
            if "|" in tpl_inner:
                args_part = tpl_inner.split("|", 1)[1]
                if re.search(r"[a-zA-Z]{2,}(?:\s+[a-zA-Z]{2,}){3,}", args_part):
                    return body, False
            out.append(" ")
            i = j
        else:
            out.append(body[i])
            i += 1
    return "".join(out), True


def try_bypass_template_section(section_text: str) -> str | None:
    """Bypass strictly template-only/empty boilerplate sections without calling Gemini."""
    lines = section_text.strip().splitlines()
    if len(lines) < 2:
        return None
    m_h2 = _H2_CAPTURE_RE.match(lines[0].strip())
    if not m_h2:
        return None
    heading_key = m_h2.group(1).strip().lower()
    fa_heading = _STANDARD_BYPASS_H2.get(heading_key)
    if not fa_heading:
        return None

    if len(_ALL_HEADINGS_RE.findall(section_text)) != 1:
        return None
    body = "\n".join(lines[1:]).strip()
    if not body:
        return None
    if find_tokens(body) or find_lock_tokens(body) or re.search(
        r"<ref\b|<gallery\b|\[\[(?:File|Image|پرونده|Category|رده)\s*:", body, re.I
    ):
        return None

    check = re.sub(r"<!--.*?-->", " ", body, flags=re.S)
    check, ok = _strip_balanced_templates(check)
    if not ok:
        return None
    check = _HTML_WRAPPER_TAG_RE.sub(" ", check)
    check = _SIMPLE_WIKILINK_RE.sub(" ", check)
    check = _BARE_EXT_LINK_RE.sub(" ", check)
    check = re.sub(r"[\s*\-:;,.!?()\[\]{}|/'\"=]+", "", check)
    if check:
        return None

    return f"== {fa_heading} ==\n{body}".strip()


def _is_wikitext_balanced_prefix(text: str) -> bool:
    """Return True if text has zero unclosed comments, raw XML tags, {{}}, {||}, or [[]]."""
    in_comment = False
    raw_tag: str | None = None
    tpl = 0
    tbl = 0
    lnk = 0
    i = 0
    n = len(text)
    while i < n:
        if in_comment:
            end = text.find("-->", i)
            if end < 0:
                return False
            in_comment = False
            i = end + 3
            continue
        if raw_tag is not None:
            idx = text.lower().find(f"</{raw_tag}", i)
            if idx < 0:
                return False
            gt = text.find(">", idx)
            if gt < 0:
                return False
            raw_tag = None
            i = gt + 1
            continue
        if text.startswith("<!--", i):
            in_comment = True
            i += 4
            continue
        if text[i] == "<":
            m = _RAW_OPEN_TAG_RE.match(text, i)
            if m:
                if not m.group(0).rstrip().endswith("/>"):
                    raw_tag = m.group(1).lower()
                i = m.end()
                continue
        two = text[i : i + 2]
        if two == "{{":
            tpl += 1
            i += 2
        elif two == "}}":
            if tpl > 0:
                tpl -= 1
            i += 2
        elif two == "{|":
            tbl += 1
            i += 2
        elif two == "|}":
            if tbl > 0:
                tbl -= 1
            i += 2
        elif two == "[[":
            lnk += 1
            i += 2
        elif two == "]]":
            if lnk > 0:
                lnk -= 1
            i += 2
        else:
            i += 1
    return not in_comment and raw_tag is None and tpl == 0 and tbl == 0 and lnk == 0


def _split_oversized_block_on_paragraphs(
    block: str,
    max_chars: int = _HEAVY_CHUNK_TARGET_MAX_CHARS,
) -> list[str]:
    """Split an oversized wikitext section on paragraph or line boundaries at balanced syntax points."""
    clean = block.strip()
    if len(clean) <= max_chars:
        return [clean] if clean else []

    sep = "\n\n"
    units = [u for u in re.split(r"\n{2,}", clean) if u.strip()]
    if len(units) <= 1:
        sep = "\n"
        units = clean.splitlines()
        if len(units) <= 1:
            return [clean]

    num_chunks = max(2, math.ceil(len(clean) / max_chars))
    target_cap = min(max_chars, math.ceil(len(clean) / num_chunks) + 250)

    out: list[str] = []
    buf: list[str] = []
    buf_len = 0
    for unit in units:
        if buf:
            cand_prefix = sep.join(buf)
            projected = buf_len + len(sep) + len(unit)
            if projected > target_cap and len(cand_prefix) >= 400 and _is_wikitext_balanced_prefix(cand_prefix):
                out.append(cand_prefix.strip())
                buf = [unit]
                buf_len = len(unit)
                continue
        buf.append(unit)
        buf_len += (len(sep) if len(buf) > 1 else 0) + len(unit)

    if buf:
        last_piece = sep.join(buf).strip()
        if out and len(last_piece) < 350 and len(out[-1]) + len(sep) + len(last_piece) <= max_chars + 400:
            out[-1] = f"{out[-1]}{sep}{last_piece}".strip()
        elif last_piece:
            out.append(last_piece)
    return out


def split_into_sections(wikitext: str, max_section_chars: int = _HEAVY_CHUNK_TARGET_MAX_CHARS) -> list[str]:
    """Split article into lead + level-2 sections, sub-splitting heavy sections on === or paragraphs."""
    raw_chunks = [chunk for chunk in _H2_SPLIT_RE.split(wikitext) if chunk.strip()]
    out_chunks: list[str] = []
    for chunk in raw_chunks:
        if len(chunk) <= max_section_chars:
            out_chunks.append(chunk)
            continue
        subchunks = [sub for sub in _H3_SPLIT_RE.split(chunk) if sub.strip()]
        if len(subchunks) > 1:
            num_target = max(2, math.ceil(len(chunk) / max_section_chars))
            balanced_cap = min(max_section_chars, math.ceil(len(chunk) / num_target) + 250)
            grouped: list[str] = []
            buf: list[str] = []
            buf_len = 0
            for sub in subchunks:
                buf_joined = "".join(buf)
                if buf and _is_wikitext_balanced_prefix(buf_joined) and buf_len + len(sub) > balanced_cap:
                    grouped.append(buf_joined.strip())
                    buf = [sub]
                    buf_len = len(sub)
                else:
                    buf.append(sub)
                    buf_len += len(sub)
            if buf:
                grouped.append("".join(buf).strip())
            for grp in grouped:
                out_chunks.extend(_split_oversized_block_on_paragraphs(grp, max_chars=max_section_chars))
        else:
            out_chunks.extend(_split_oversized_block_on_paragraphs(chunk, max_chars=max_section_chars))
    return out_chunks


def _normalize_fa_term(term: str) -> str:
    return term.replace("\u064a", "\u06cc").replace("\u0643", "\u06a9").strip()


def _load_glossary_pairs(glossary_path: Path) -> list[tuple[str, str, int]]:
    """Load Fandom UI EN->FA terminology prioritizing curated entries over allmessages.

    Returns list of (en_key_lower, formatted_hint_line, priority_tier), sorted so
    tier 1 (curated_en_to_fa) ALWAYS ranks ahead of tier 2 (allmessages_en_to_fa).
    """
    if not glossary_path.exists():
        return []
    raw = json.loads(glossary_path.read_text(encoding="utf-8"))
    entries: dict[str, tuple[str, int]] = {}

    def _add_dict(mapping: dict[str, Any], tier: int) -> None:
        for en_term, fa_term in mapping.items():
            if not isinstance(en_term, str) or not isinstance(fa_term, str):
                continue
            clean_en = en_term.strip()
            clean_fa = _normalize_fa_term(fa_term)
            if not clean_en or not clean_fa or "%s" in clean_en or "%s" in clean_fa or "$" in clean_en:
                continue
            key = clean_en.lower()
            if len(key) < 3 or key in entries:
                continue
            # Skip overly verbose sentence-like entries if loaded from an older glossary file
            if tier > 1 and (len(clean_en.split()) > 3 or len(clean_en) > 28):
                continue
            entries[key] = (f"{clean_en} -> {clean_fa}", tier)

    if isinstance(raw.get("curated_en_to_fa"), dict):
        _add_dict(raw["curated_en_to_fa"], tier=1)
    if isinstance(raw.get("allmessages_en_to_fa"), dict):
        _add_dict(raw["allmessages_en_to_fa"], tier=2)
    if isinstance(raw.get("en_to_fa"), dict):
        _add_dict(raw["en_to_fa"], tier=2)

    return sorted(
        [(k, line, tier) for k, (line, tier) in entries.items()],
        key=lambda item: (item[2], -len(item[0])),
    )


def _match_glossary_hints(
    section_text: str,
    glossary_pairs: list[tuple[str, str, int]],
    limit: int = 30,
    max_allmessages: int = 10,
) -> list[str]:
    lowered = section_text.lower()
    curated_hits: list[str] = []
    allmsg_hits: list[str] = []

    for key, line, tier in glossary_pairs:
        if key not in lowered:
            continue
        if not re.search(rf"(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])", lowered):
            continue
        if tier == 1:
            curated_hits.append(line)
        elif len(allmsg_hits) < max_allmessages:
            allmsg_hits.append(line)

        if len(curated_hits) >= limit:
            break

    combined = curated_hits[:limit]
    remaining = limit - len(combined)
    if remaining > 0:
        combined.extend(allmsg_hits[:remaining])
    return combined


def _extract_file_names(text: str) -> list[str]:
    names: list[str] = []
    for m in _FILE_LINK_NAME_RE.finditer(text):
        names.append(m.group(1).strip())
    for g in _GALLERY_BLOCK_RE.finditer(text):
        for raw_line in g.group(1).splitlines():
            line = raw_line.strip()
            if not line or line.startswith("<"):
                continue
            fname = line.split("|", 1)[0].strip()
            if fname.lower().startswith(("file:", "image:", "پرونده:", "تصویر:")):
                fname = fname.split(":", 1)[1].strip()
            if fname:
                names.append(fname)
    return names


def _fix_nested_file_line_brackets(text: str) -> str:
    fixed_lines: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if (
            s.lower().startswith(("[[file:", "[[image:", "[[پرونده:", "[[تصویر:"))
            and s.count("[[") == s.count("]]") + 1
            and s.endswith("]]]")
        ):
            line = line.rstrip() + "]"
        fixed_lines.append(line)
    return "\n".join(fixed_lines) + ("\n" if text.endswith("\n") else "")


def _strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()
    return _fix_nested_file_line_brackets(cleaned)


def _extract_retry_delay_seconds(exc: Exception) -> float | None:
    msg = str(exc)
    m = re.search(r"retry(?:\s+in|\s+delay)?\s*[:=]?\s*([0-9]+(?:\.[0-9]+)?)\s*s", msg, re.I)
    return float(m.group(1)) if m else None


def _is_zero_limit_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "limit: 0" in msg and any(
        k in msg for k in ("quota", "free_tier", "resource_exhausted", "generaterequests")
    )


def _is_daily_quota_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    if _is_zero_limit_error(exc):
        return True
    if "generaterequestsperday" in msg or "requests per day limit exceeded" in msg:
        return True
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        status = str(getattr(exc, "status", "")).upper()
        if code == 429 or status == "RESOURCE_EXHAUSTED":
            return any(
                k in msg
                for k in ("perday", "per_day", "daily", "quota", "free_tier", "exceeded your current quota", "limit: 0")
            )
    return any(k in msg for k in ("quota", "free_tier", "limit: 0")) and (
        "429" in msg or "resource_exhausted" in msg
    )


def _is_server_or_timeout_error(exc: Exception) -> bool:
    if isinstance(exc, (OSError, TimeoutError, ConnectionError)):
        return True
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        if code in {500, 502, 503, 504}:
            return True
        status = str(getattr(exc, "status", "")).upper()
        if status in {"UNAVAILABLE", "INTERNAL", "DEADLINE_EXCEEDED"}:
            return True
    type_name = type(exc).__name__.lower()
    if any(k in type_name for k in ("servererror", "readerror", "connecterror", "protocolerror", "networkerror", "timeout", "transport")):
        return True
    msg = str(exc).lower()
    return any(
        k in msg
        for k in ("503", "502", "504", "500", "unavailable", "timed out", "timeout", "winerror", "connection", "aborted", "reset", "eof")
    )


def _format_short_api_error(exc: Exception, max_len: int = 140) -> str:
    """Format concise HTTP status code and summary for retry logging."""
    name = type(exc).__name__
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        status = str(getattr(exc, "status", "") or "").strip()
        raw_msg = str(getattr(exc, "message", "") or "").strip()
        if not raw_msg:
            m = re.search(r"['\"]message['\"]\s*:\s*['\"]([^'\"]+)['\"]", str(exc))
            raw_msg = m.group(1).strip() if m else str(exc)
        raw_msg = re.sub(r"\s+", " ", raw_msg)
        header = " ".join(part for part in (f"HTTP {code}" if code else "", status) if part)
        detail = f"{header}: {raw_msg}" if header else raw_msg
        out = f"{name} ({detail})"
    else:
        raw_msg = re.sub(r"\s+", " ", str(exc)).strip()
        out = f"{name}: {raw_msg}" if raw_msg else name
    out = re.sub(
        r"AIza[0-9A-Za-z_-]{10,}|([?&](?:key|api_key|token|lgpassword)=)[^&\s\"']+",
        lambda m: f"{m.group(1)}***" if m.group(1) else "AIza***",
        out,
        flags=re.I,
    )
    if len(out) > max_len:
        return out[: max_len - 3].rstrip() + "..."
    return out


def _is_retryable_api_error(exc: Exception) -> bool:
    if _is_server_or_timeout_error(exc):
        return True
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        if code == 429:
            return True
        status = str(getattr(exc, "status", "")).upper()
        if status == "RESOURCE_EXHAUSTED":
            return True
    msg = str(exc).lower()
    return any(k in msg for k in ("429", "resource_exhausted", "rate limit"))


class GeminiSectionWriter:
    """Writes Persian Community Central articles section-by-section using Gemini 4+ models."""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_GEMINI_MODEL,
        delay_seconds: float = 6.0,
        max_retries: int = 5,
        glossary_path: Path = DEFAULT_GLOSSARY_PATH,
        request_timeout_ms: int = DEFAULT_GEMINI_TIMEOUT_MS,
        fallback_models: tuple[str, ...] = SERIES_4_FALLBACK_MODELS,
    ) -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY is missing. Set it in .env or environment variables.")
        self.api_key = api_key
        self.request_timeout_ms = max(MIN_GEMINI_TIMEOUT_MS, int(request_timeout_ms))
        self.client = self._new_client()
        self.model = validate_gemini_4_plus_model(model)
        validated_fb: list[str] = []
        for m in fallback_models:
            if not m:
                continue
            vm = validate_gemini_4_plus_model(m)
            if vm != self.model and vm not in validated_fb:
                validated_fb.append(vm)
        self.fallback_models = tuple(validated_fb)
        self.delay_seconds = max(0.0, float(delay_seconds))
        self.max_retries = max(1, int(max_retries))
        self.glossary_pairs = _load_glossary_pairs(glossary_path=glossary_path)
        self._last_call_ts = 0.0
        self.api_calls = 0
        self.models_used: list[str] = []
        self._exhausted_models: set[str] = set()
        self._deprioritized_models: list[str] = []
        self._last_quota_exc: Exception | None = None

    def _new_client(self) -> genai.Client:
        return genai.Client(
            api_key=self.api_key,
            http_options=genai_types.HttpOptions(timeout=self.request_timeout_ms),
        )

    def _respect_rate_limit(self) -> None:
        if self._last_call_ts <= 0 or self.delay_seconds <= 0:
            return
        elapsed = time.monotonic() - self._last_call_ts
        remaining = self.delay_seconds - elapsed
        if remaining > 0:
            time.sleep(remaining)

    def _ordered_available_models(self) -> tuple[str, ...]:
        """Return non-exhausted models with healthy models ahead of recently failing models."""
        configured = tuple(dict.fromkeys((self.model, *self.fallback_models)))
        available = [m for m in configured if m not in self._exhausted_models]
        healthy = [m for m in available if m not in self._deprioritized_models]
        degraded = [m for m in self._deprioritized_models if m in available]
        return tuple([*healthy, *degraded])

    def _call_model(self, prompt: str, system_instruction: str = SYSTEM_INSTRUCTION) -> str:
        last_exc: Exception | None = None
        config = genai_types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=0.25,
            max_output_tokens=32768,
        )

        models_to_try = self._ordered_available_models()
        if not models_to_try:
            if self._last_quota_exc is not None:
                raise self._last_quota_exc
            raise RuntimeError("All configured Gemini 4+ models are exhausted.")

        for model_idx, active_model in enumerate(models_to_try):
            server_failures = 0
            max_server_retries = min(3, max(0, self.max_retries - 1))

            for attempt in range(self.max_retries):
                self._respect_rate_limit()
                try:
                    self._last_call_ts = time.monotonic()
                    self.api_calls += 1
                    response = self.client.models.generate_content(
                        model=active_model,
                        contents=prompt,
                        config=config,
                    )
                    candidates = getattr(response, "candidates", None) or []
                    if candidates:
                        finish_reason = str(getattr(candidates[0], "finish_reason", "") or "")
                        if "MAX_TOKENS" in finish_reason.upper():
                            raise RuntimeError(f"Output truncated at MAX_TOKENS for model {active_model}")
                    text = (response.text or "").strip()
                    if not text:
                        raise RuntimeError("Gemini returned an empty response")
                    self.models_used.append(active_model)
                    if active_model in self._deprioritized_models:
                        self._deprioritized_models.remove(active_model)
                    return _strip_code_fences(text)
                except Exception as exc:
                    last_exc = exc
                    short_err = _format_short_api_error(exc)
                    if _is_daily_quota_error(exc):
                        self._exhausted_models.add(active_model)
                        self._last_quota_exc = exc
                        reason = "limit: 0 on Free Tier" if _is_zero_limit_error(exc) else "daily quota exhausted"
                        if model_idx + 1 < len(models_to_try):
                            print(
                                f"  [Gemini quota] {active_model} ({reason}: {short_err}); skipping immediately -> {models_to_try[model_idx + 1]}",
                                flush=True,
                            )
                            break
                        raise
                    if not _is_retryable_api_error(exc):
                        raise

                    is_server_err = _is_server_or_timeout_error(exc)
                    if is_server_err:
                        server_failures += 1
                        retries_exhausted = server_failures > max_server_retries or (attempt + 1 >= self.max_retries)
                        retry_label = f"{server_failures}/{max_server_retries}"
                    else:
                        retries_exhausted = attempt + 1 >= self.max_retries
                        retry_label = f"{attempt + 1}/{self.max_retries}"

                    if retries_exhausted:
                        if is_server_err and active_model not in self._deprioritized_models:
                            self._deprioritized_models.append(active_model)
                        if model_idx + 1 < len(models_to_try):
                            print(
                                f"  [Gemini fallback] {active_model} unavailable ({short_err}); switching to {models_to_try[model_idx + 1]}",
                                flush=True,
                            )
                            break
                        raise

                    if is_server_err:
                        base_wait = _SERVER_BACKOFF_SECONDS[min(server_failures - 1, len(_SERVER_BACKOFF_SECONDS) - 1)]
                        wait = base_wait + random.uniform(0.5, 2.5)
                    else:
                        backoff = min(60.0, 5.0 * (2**attempt) + random.uniform(0.5, 2.0))
                        server_wait = _extract_retry_delay_seconds(exc)
                        wait = min(60.0, max(backoff, server_wait + 1.0)) if server_wait else backoff

                    print(
                        f"  [Gemini retry {retry_label}] {active_model}: {short_err} -> sleeping {wait:.1f}s",
                        flush=True,
                    )
                    if not isinstance(exc, genai_errors.APIError):
                        self.client = self._new_client()
                    time.sleep(wait)

        err_summary = _format_short_api_error(last_exc) if last_exc is not None else "unknown error"
        raise RuntimeError(f"Gemini call failed after retries across {models_to_try}: {err_summary}")

    def translate_page_title(self, en_title: str, namespace: int = 0) -> str:
        """Translate an English Community Central page title into natural Persian with the proper namespace."""
        ns_prefix = ""
        core_en = en_title
        if namespace == 12 or en_title.lower().startswith("help:"):
            ns_prefix = "راهنما:"
            core_en = en_title.split(":", 1)[1].strip() if ":" in en_title else en_title
        elif namespace == 4 or en_title.lower().startswith(("community central:", "project:")):
            ns_prefix = "انجمن مرکزی:"
            core_en = en_title.split(":", 1)[1].strip() if ":" in en_title else en_title

        hints = _match_glossary_hints(core_en, self.glossary_pairs, limit=15)
        hint_block = "\n".join(f"- {h}" for h in hints) if hints else "- (none)"
        prompt = (
            f"Translate this Fandom Community Central wiki page title into concise, natural Persian.\n"
            f"Source English page title (without namespace): {core_en}\n"
            f"Glossary hints:\n{hint_block}\n\n"
            "Rules:\n"
            "- Return ONLY the translated Persian title (without namespace prefix, without quotes, without punctuation at the end).\n"
            "- Keep proper nouns/product names like Fandom, CSS, JS, Lua, DPL3, Cargo, Discord, VisualEditor clear or paired cleanly if standard.\n"
            "- Use Persian ی and ک and proper half-spaces (نیم‌فاصله)."
        )
        raw = self._call_model(
            prompt,
            system_instruction="You translate MediaWiki page titles into concise, natural Persian. Return ONLY the title string.",
        )
        clean = raw.strip().splitlines()[0].strip().strip("\"'«»`")
        for prefix in ("راهنما:", "انجمن مرکزی:", "Help:", "Community Central:"):
            if clean.lower().startswith(prefix.lower()):
                clean = clean[len(prefix) :].strip()
        clean = clean.replace("\u064a", "\u06cc").replace("\u0643", "\u06a9")
        return f"{ns_prefix}{clean}" if clean else en_title

    @staticmethod
    def _validate_section(
        src_section: str,
        out_section: str,
        expected_ref_tokens: list[str],
        expected_lock_tokens: list[str],
    ) -> list[str]:
        issues: list[str] = []

        # Validate <ref> tokens
        out_refs = find_tokens(out_section)
        exp_ref_cnt = Counter(expected_ref_tokens)
        out_ref_cnt = Counter(out_refs)
        missing_refs = [t for t, c in exp_ref_cnt.items() if out_ref_cnt[t] < c]
        extra_refs = [t for t, c in out_ref_cnt.items() if c > exp_ref_cnt[t]]
        if missing_refs:
            issues.append(f"Missing reference tokens: {', '.join(missing_refs)}")
        if extra_refs:
            issues.append(f"Extra or invented reference tokens: {', '.join(extra_refs)}")

        # Validate code/magic/tplparam/url/iw lock tokens
        valid_locks = set(expected_lock_tokens)
        normalized_out = normalize_loose_lock_tokens(out_section, valid_locks)
        out_locks = find_lock_tokens(normalized_out)
        exp_lock_cnt = Counter(expected_lock_tokens)
        out_lock_cnt = Counter(out_locks)
        missing_locks = [t for t, c in exp_lock_cnt.items() if out_lock_cnt[t] < c]
        extra_locks = [t for t, c in out_lock_cnt.items() if c > exp_lock_cnt[t]]
        if missing_locks:
            issues.append(f"Missing locked placeholder tokens: {', '.join(missing_locks[:12])}")
        if extra_locks:
            issues.append(f"Unknown or duplicated placeholder tokens: {', '.join(extra_locks[:12])}")

        src_h2 = len(_H2_LINE_RE.findall(src_section))
        out_h2 = len(_H2_LINE_RE.findall(normalized_out))
        if src_h2 != out_h2:
            issues.append(f"Level-2 heading count mismatch (expected {src_h2}, got {out_h2})")

        src_all_h = len(_ALL_HEADINGS_RE.findall(src_section))
        out_all_h = len(_ALL_HEADINGS_RE.findall(normalized_out))
        if src_all_h != out_all_h:
            issues.append(f"Total heading count mismatch (expected {src_all_h}, got {out_all_h})")

        src_files = _extract_file_names(src_section)
        out_files = _extract_file_names(normalized_out)
        src_files_norm = {f.replace("_", " ").lower() for f in src_files}
        bad_files = [f for f in out_files if f.replace("_", " ").lower() not in src_files_norm]
        if bad_files:
            issues.append(f"Corrupted or unknown file names: {', '.join(bad_files)}")
        if len(out_files) != len(src_files):
            issues.append(f"File link count mismatch (expected {len(src_files)}, got {len(out_files)})")

        if not re.search(r"\[\[(?:Category|رده):", src_section, re.I) and re.search(
            r"\[\[(?:Category|رده):", normalized_out, re.I
        ):
            issues.append("Unexpected [[Category:...]] added to a section that has none in source")

        if find_glued_token_lines(normalized_out):
            issues.append("Missing newline after locked token before heading or gallery file")

        if normalized_out.count("[[") != normalized_out.count("]]"):
            issues.append(f"Unbalanced [[ vs ]] ({normalized_out.count('[[')} vs {normalized_out.count(']]')})")
        if normalized_out.count("{{") != normalized_out.count("}}") and (
            normalized_out.count("{{") - normalized_out.count("}}")
        ) != (src_section.count("{{") - src_section.count("}}")):
            issues.append(f"Unbalanced {{ vs }} ({normalized_out.count('{{')} vs {normalized_out.count('}}')})")

        return issues

    def _build_section_prompt(
        self,
        source_title: str,
        fa_title: str,
        section_index: int,
        total_sections: int,
        section_text: str,
        expected_ref_tokens: list[str],
        expected_lock_tokens: list[str],
    ) -> str:
        glossary_hints = _match_glossary_hints(section_text, self.glossary_pairs)
        glossary_block = "\n".join(f"- {g}" for g in glossary_hints) if glossary_hints else "- (No glossary matches in this section)"
        ref_str = ", ".join(expected_ref_tokens) if expected_ref_tokens else "None"
        lock_str = ", ".join(expected_lock_tokens) if expected_lock_tokens else "None"
        src_h2 = len(_H2_LINE_RE.findall(section_text))
        src_all_h = len(_ALL_HEADINGS_RE.findall(section_text))

        return (
            f"Article: English '{source_title}' -> Persian '{fa_title}'\n"
            f"Section {section_index + 1} of {total_sections}\n"
            f"Required exact counts in output: level-2 headings={src_h2}, total headings={src_all_h}\n"
            f"Required exact reference tokens to preserve verbatim: {ref_str}\n"
            f"Required exact locked code/magic/param/URL/interwiki tokens to preserve verbatim: {lock_str}\n\n"
            f"Official Fandom/MediaWiki Persian UI terminology (MANDATORY for consistency):\n{glossary_block}\n\n"
            f"Translate the following locked MediaWiki section into complete, fluent Persian wikitext:\n\n"
            f"--- SOURCE SECTION START ---\n{section_text}\n--- SOURCE SECTION END ---"
        )

    def _write_chunk(
        self,
        source_title: str,
        fa_title: str,
        chunk_index: int,
        total_chunks: int,
        chunk_text: str,
        expected_ref_tokens: list[str],
        expected_lock_tokens: list[str],
        verbose: bool,
    ) -> tuple[str, int, list[str]]:
        prompt = self._build_section_prompt(
            source_title=source_title,
            fa_title=fa_title,
            section_index=chunk_index,
            total_sections=total_chunks,
            section_text=chunk_text,
            expected_ref_tokens=expected_ref_tokens,
            expected_lock_tokens=expected_lock_tokens,
        )
        out_chunk = self._call_model(prompt)
        valid_locks = set(expected_lock_tokens)
        out_chunk = normalize_loose_lock_tokens(out_chunk, valid_locks)
        attempts = 1
        issues: list[str] = []

        for repair_try in range(2):
            issues = self._validate_section(chunk_text, out_chunk, expected_ref_tokens, expected_lock_tokens)
            if not issues:
                break
            attempts += 1
            if verbose:
                print(f"    [Section repair {repair_try + 1}] {'; '.join(issues)}", flush=True)
            repair_prompt = (
                f"{prompt}\n\n"
                f"Your previous draft had these validation errors that MUST be fixed:\n"
                + "\n".join(f"- {iss}" for iss in issues)
                + f"\n\nPrevious draft:\n{out_chunk}\n\n"
                f"Return ONLY the corrected raw MediaWiki wikitext for this section."
            )
            out_chunk = normalize_loose_lock_tokens(self._call_model(repair_prompt), valid_locks)

        return out_chunk, attempts, issues

    @staticmethod
    def _batch_qa_issues(batch_src: str, batch_out: str) -> list[str]:
        issues: list[str] = []
        en_chars = _count_nospace_chars(extract_pure_text(batch_src))
        fa_chars = _count_nospace_chars(extract_pure_text(batch_out))
        if en_chars > 80 and (fa_chars / en_chars) < 0.65:
            issues.append(f"Batched length ratio {(fa_chars / en_chars) * 100:.1f}% < 65.0%")
        bp = [lbl for lbl, pat in BANNED_BOILERPLATE_PATTERNS if pat.search(batch_out)]
        if bp:
            issues.append(f"Boilerplate detected: {', '.join(bp)}")
        return issues

    def plan_section_requests(
        self,
        masked_english_wikitext: str,
        enable_batching: bool = True,
        max_batch_chars: int | None = None,
    ) -> list[dict[str, Any]]:
        """Keep small/medium pages (<=5500 chars) in 1 call; balance heavy pages into <=5000-char chunks."""
        sections = split_into_sections(masked_english_wikitext, max_section_chars=_HEAVY_CHUNK_TARGET_MAX_CHARS)
        classified: list[tuple[str, str, str | None]] = []
        total_llm_chars = 0
        for sec in sections:
            bypassed = try_bypass_template_section(sec)
            if bypassed is not None:
                classified.append(("bypass", sec, bypassed))
            else:
                classified.append(("llm", sec, None))
                total_llm_chars += len(sec)

        if max_batch_chars is not None:
            effective_cap = max_batch_chars
        elif total_llm_chars <= _SMALL_PAGE_SINGLE_CALL_CHARS:
            effective_cap = _SMALL_PAGE_SINGLE_CALL_CHARS
        else:
            num_target = max(2, math.ceil(total_llm_chars / _HEAVY_CHUNK_TARGET_MAX_CHARS))
            effective_cap = min(
                _HEAVY_CHUNK_TARGET_MAX_CHARS,
                math.ceil(total_llm_chars / num_target) + 250,
            )

        items: list[dict[str, Any]] = []
        idx = 0
        while idx < len(classified):
            kind, sec, bypassed = classified[idx]
            if kind == "bypass":
                items.append({"kind": "bypass", "sections": [sec], "output": bypassed})
                idx += 1
                continue

            if not enable_batching:
                items.append({"kind": "llm", "sections": [sec]})
                idx += 1
                continue

            group = [sec]
            group_chars = len(sec)
            j = idx + 1
            while j < len(classified):
                n_kind, n_sec, _ = classified[j]
                if n_kind == "bypass":
                    break
                if group_chars + 2 + len(n_sec) > effective_cap:
                    break
                group.append(n_sec)
                group_chars += 2 + len(n_sec)
                j += 1
            items.append({"kind": "llm", "sections": group})
            idx = j
        return items

    def write_article(
        self,
        source_title: str,
        fa_title: str,
        locked_wikitext: str,
        code_locks: CodeLockResult | None = None,
        verbose: bool = True,
        enable_batching: bool = True,
        max_batch_chars: int | None = None,
    ) -> ArticleWriteResult:
        """Write article using strict placeholder protection, template bypass, and batched section translation."""
        plan = self.plan_section_requests(
            locked_wikitext,
            enable_batching=enable_batching,
            max_batch_chars=max_batch_chars,
        )
        results: list[SectionResult] = []
        self.api_calls = 0
        self.models_used.clear()
        bypassed_count = 0
        batched_calls = 0
        used_batching = False
        sec_counter = 0

        llm_units = [p for p in plan if p["kind"] == "llm"]
        llm_pos = 0

        for unit in plan:
            group: list[str] = unit["sections"]
            if unit["kind"] == "bypass":
                bypassed_count += 1
                src = group[0]
                first_line = src.splitlines()[0].strip() if src.splitlines() else "<bypass>"
                if verbose:
                    print(f"  [Bypass] {first_line[:60]} (chars={len(src)} -> 0 API calls)", flush=True)
                results.append(
                    SectionResult(
                        index=sec_counter,
                        heading=first_line,
                        english_wikitext=src,
                        persian_wikitext=unit["output"],
                        expected_ref_tokens=[],
                        expected_lock_tokens=[],
                        attempts=0,
                    )
                )
                sec_counter += 1
                continue

            llm_pos += 1
            if len(group) == 1:
                sec = group[0]
                first_line = sec.splitlines()[0].strip() if sec.splitlines() else "<lead>"
                exp_refs = find_tokens(sec)
                exp_locks = find_lock_tokens(sec)
                if verbose:
                    print(
                        f"  [Writer {llm_pos}/{len(llm_units)}] {first_line[:60]} "
                        f"(chars={len(sec)}, refs={len(exp_refs)}, locks={len(exp_locks)})",
                        flush=True,
                    )
                out_sec, attempts, _ = self._write_chunk(
                    source_title, fa_title, llm_pos - 1, len(llm_units), sec, exp_refs, exp_locks, verbose
                )
                results.append(
                    SectionResult(
                        index=sec_counter,
                        heading=first_line,
                        english_wikitext=sec,
                        persian_wikitext=out_sec,
                        expected_ref_tokens=exp_refs,
                        expected_lock_tokens=exp_locks,
                        attempts=attempts,
                    )
                )
                sec_counter += 1
                continue

            used_batching = True
            batch_src = "\n\n".join(group)
            batch_refs = find_tokens(batch_src)
            batch_locks = find_lock_tokens(batch_src)
            first_line = group[0].splitlines()[0].strip() if group[0].splitlines() else "<batch>"
            if verbose:
                print(
                    f"  [BatchWriter {llm_pos}/{len(llm_units)}] {len(group)} sections ({first_line[:40]}..., "
                    f"chars={len(batch_src)}, refs={len(batch_refs)}, locks={len(batch_locks)})",
                    flush=True,
                )
            out_batch, attempts, issues = self._write_chunk(
                source_title, fa_title, llm_pos - 1, len(llm_units), batch_src, batch_refs, batch_locks, verbose
            )
            if not issues:
                issues = self._batch_qa_issues(batch_src, out_batch)

            if not issues:
                batched_calls += 1
                results.append(
                    SectionResult(
                        index=sec_counter,
                        heading=f"{first_line} (+{len(group) - 1} merged)",
                        english_wikitext=batch_src,
                        persian_wikitext=out_batch,
                        expected_ref_tokens=batch_refs,
                        expected_lock_tokens=batch_locks,
                        attempts=attempts,
                    )
                )
                sec_counter += len(group)
            else:
                if verbose:
                    print(
                        f"    [Batch fallback] {'; '.join(issues)} -> retrying {len(group)} sections individually",
                        flush=True,
                    )
                for sub_i, sec in enumerate(group, 1):
                    s_first = sec.splitlines()[0].strip() if sec.splitlines() else "<lead>"
                    s_refs = find_tokens(sec)
                    s_locks = find_lock_tokens(sec)
                    if verbose:
                        print(
                            f"    [Fallback {sub_i}/{len(group)}] {s_first[:55]} (chars={len(sec)}, refs={len(s_refs)}, locks={len(s_locks)})",
                            flush=True,
                        )
                    s_out, s_att, _ = self._write_chunk(
                        source_title, fa_title, sub_i - 1, len(group), sec, s_refs, s_locks, verbose
                    )
                    results.append(
                        SectionResult(
                            index=sec_counter,
                            heading=s_first,
                            english_wikitext=sec,
                            persian_wikitext=s_out,
                            expected_ref_tokens=s_refs,
                            expected_lock_tokens=s_locks,
                            attempts=s_att,
                        )
                    )
                    sec_counter += 1

        combined = "\n\n".join(r.persian_wikitext.strip() for r in results).strip() + "\n"

        # Preserve/append interlanguage links cleanly at the end of the page
        if code_locks and code_locks.lang_interwikis:
            lang_lines = [iw for iw in code_locks.lang_interwikis if not iw.lower().startswith("[[fa:")]
            if not any(iw.lower().startswith("[[en:") for iw in lang_lines):
                lang_lines.append(f"[[en:{source_title}]]")
            lang_lines = sorted(dict.fromkeys(lang_lines), key=lambda s: s.lower())
            combined = combined.rstrip() + "\n" + "\n".join(lang_lines) + "\n"
        elif not re.search(r"\[\[en:[^\]]+\]\]", combined, re.I):
            combined = combined.rstrip() + f"\n[[en:{source_title}]]\n"

        return ArticleWriteResult(
            source_title=source_title,
            fa_title=fa_title,
            model_used=", ".join(dict.fromkeys(self.models_used)) or self.model,
            persian_wikitext=combined,
            sections=results,
            api_calls=self.api_calls,
            bypassed_sections=bypassed_count,
            batched_calls=batched_calls,
            used_batching=used_batching,
        )
