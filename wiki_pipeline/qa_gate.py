"""Persian orthography normalization and strict QA Gate for Community Central articles."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field

from .code_protector import CodeLockResult, _lock_code_blocks, find_lock_tokens, is_single_heading_line, lock_protected_constructs
from .ref_manager import REF_TAG_RE, find_tokens

_H2_LINE_RE = re.compile(r"(?m)^==[^=\n].*?==\s*$")
_ALL_HEADINGS_RE = re.compile(r"(?m)^={2,6}[^=\n].*?={2,6}\s*$")
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_CAT_INTERWIKI_RE = re.compile(
    r"\[\[(?:Category|رده|[a-z]{2,3}|simple|zh-[a-z]+):[^\]]+\]\]",
    re.I,
)
_EXT_LINK_RE = re.compile(r"\[https?://[^\s\]]+(?:\s+([^\]]+))?\]", re.I)
_WIKILINK_PIPE_RE = re.compile(r"\[\[([^|\]]+)\|([^\]]+)\]\]")
_WIKILINK_PLAIN_RE = re.compile(r"\[\[([^\]]+)\]\]")
_BAD_FILE_NS_RE = re.compile(r"\[\[فایل\s*:", re.I)
_GALLERY_BLOCK_RE = re.compile(r"<gallery\b[^>]*>(.*?)</gallery>", re.S | re.I)
_CODE_FENCE_RE = re.compile(r"(?m)^[ \t]*```")
_VALID_MEDIA_EXT_RE = re.compile(
    r"\.(?:png|jpe?g|gif|webp|svg|ogg|oga|ogv|wav|mp3|mp4|mov|mkv|flac|webm|avif|pdf)$",
    re.I,
)
_CODE_TOKEN_RE = re.compile(r"__CODE_\d{3,}__")
_INTERLANG_MASK_RE = re.compile(
    r"\[\[(?:[a-z]{2,3}|simple|zh-[a-z]+):[^\]\n]+\]\]",
    re.I,
)

BANNED_BOILERPLATE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("یکی از موضوعات مرتبط در انجمن مرکزی", re.compile(r"یکی\s+از\s+موضوعات\s+مرتبط\s+در\s+انجمن\s+مرکزی")),
    ("موارد و اجزای مرتبط در این بخش", re.compile(r"موارد\s+و\s+اجزای\s+مرتبط\s+در\s+این\s+بخش")),
    ("در ارتباط با ... عمل می‌کند", re.compile(r"در\s+ارتباط\s+با\s+.{1,100}?\s+عمل\s+می[‌\s]*کند")),
)


@dataclass(slots=True)
class QAReport:
    """Numerical, structural, and lock-integrity QA report."""

    passed: bool
    failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    en_word_count: int = 0
    fa_word_count: int = 0
    en_pure_chars: int = 0
    fa_pure_chars: int = 0
    length_ratio_pct: float = 0.0
    word_ratio_pct: float = 0.0
    en_h2_count: int = 0
    fa_h2_count: int = 0
    en_all_headings_count: int = 0
    fa_all_headings_count: int = 0
    en_refs_count: int = 0
    fa_refs_count: int = 0
    en_code_blocks_count: int = 0
    fa_code_blocks_count: int = 0
    unrestored_tokens: list[str] = field(default_factory=list)
    missing_expected_refs: list[str] = field(default_factory=list)
    missing_expected_codes: list[str] = field(default_factory=list)
    boilerplate_hits: list[str] = field(default_factory=list)
    arabic_char_count: int = 0
    broken_file_links: list[str] = field(default_factory=list)
    en_file_count: int = 0
    fa_file_count: int = 0

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)


def _apply_persian_orthography(text: str) -> str:
    """Normalize Arabic ي/ك and Persian ZWNJ half-spaces on raw prose text."""
    zwnj = "\u200c"
    out = text.replace("\u064a", "\u06cc").replace("\u0643", "\u06a9")

    out = re.sub(r"\u200c{2,}", zwnj, out)
    out = re.sub(
        r"(?<=[\s()\[\]{}<>|«»،؛.!?:\"'=/\\-])\u200c+|\u200c+(?=[\s()\[\]{}<>|«»،؛.!?:\"'=/\\-])",
        "",
        out,
    )
    out = re.sub(r"(?<![\u0600-\u06FF\u200c])(ن?می)\s+(?=[\u0621-\u06FF]{2,})", rf"\1{zwnj}", out)

    plural_pat = r"ها(?:ی(?:ی|م|ت|ش|مان|تان|شان)?|ست)?"
    out = re.sub(rf"(?<=[\u0621-\u06FF])\s+({plural_pat})(?![\u0621-\u06FF\u200c])", rf"{zwnj}\1", out)
    out = re.sub(rf"(?<=\]\])\s+({plural_pat})(?![\u0621-\u06FF\u200c])", rf"{zwnj}\1", out)

    out = re.sub(r"(?<=[\u0621-\u06FF])\s+(ترین)(?![\u0621-\u06FF\u200c])", rf"{zwnj}\1", out)
    out = re.sub(
        r"(?<=ه)\s+(تر|ای|ام|ات|اش|اند|ایم|اید)(?![\u0621-\u06FF\u200c])",
        rf"{zwnj}\1",
        out,
    )
    return out


def _strip_code_blocks_clean(text: str) -> str:
    """Replace balanced code/nowiki/pre/syntaxhighlight/comment blocks with spaces."""
    masked, _ = _lock_code_blocks(text)
    return _CODE_TOKEN_RE.sub(" ", masked)


def normalize_persian_wikitext(text: str) -> str:
    """Apply Persian orthography normalization while leaving locked code blocks and interlanguage links untouched."""
    masked, code_map = _lock_code_blocks(text)
    lang_map: dict[str, str] = {}

    def _mask_lang(m: re.Match[str]) -> str:
        tok = f"__LANGIW_{len(lang_map) + 1:03d}__"
        lang_map[tok] = m.group(0)
        return tok

    masked = _INTERLANG_MASK_RE.sub(_mask_lang, masked)
    normalized = _apply_persian_orthography(masked)
    if lang_map:
        normalized = re.sub(r"__LANGIW_\d{3,}__", lambda m: lang_map.get(m.group(0), m.group(0)), normalized)
    for _ in range(2):
        normalized = _CODE_TOKEN_RE.sub(lambda m: code_map.get(m.group(0), m.group(0)), normalized)
    return normalized


def _strip_file_links_keep_caption(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    file_start_re = re.compile(r"\[\[(?:File|Image|پرونده)\s*:", re.I)

    while i < n:
        m = file_start_re.search(text, i)
        if not m:
            out.append(text[i:])
            break
        out.append(text[i : m.start()])
        j = m.end()
        depth = 1
        while j < n - 1 and depth > 0:
            if text[j : j + 2] == "[[":
                depth += 1
                j += 2
            elif text[j : j + 2] == "]]":
                depth -= 1
                j += 2
            else:
                j += 1
        inner = text[m.end() : j - 2] if depth == 0 else text[m.end() :]
        parts = [p.strip() for p in inner.split("|")]
        caption_parts = [
            p for p in parts[1:]
            if not re.match(
                r"^(?:thumb|thumbnail|frame|frameless|border|left|right|center|none|upright(?:=[^|]+)?|\d+x?\d*px|alt=.*)$",
                p,
                re.I,
            )
        ]
        out.append(" " + " ".join(caption_parts) + " ")
        i = j if depth == 0 else n
    return "".join(out)


def extract_pure_text(wikitext: str) -> str:
    """Extract clean readable prose (excluding code blocks, tags, and markup) for EN vs FA comparison."""
    t = _strip_code_blocks_clean(wikitext)
    t = REF_TAG_RE.sub(" ", t)
    t = _CAT_INTERWIKI_RE.sub(" ", t)
    t = _strip_file_links_keep_caption(t)
    t = _EXT_LINK_RE.sub(lambda m: f" {m.group(1) or ''} ", t)
    t = _WIKILINK_PIPE_RE.sub(r" \2 ", t)
    t = _WIKILINK_PLAIN_RE.sub(r" \1 ", t)
    t = _HTML_TAG_RE.sub(" ", t)
    t = re.sub(r"\{\{|\}\}|\{\||\|\}|\|-", " ", t)
    t = re.sub(r"\|\s*[a-zA-Z0-9_-]+\s*=", " ", t)
    t = re.sub(r"[|!=*#]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _count_words(clean_text: str) -> int:
    return len(re.findall(r"[^\W_]+(?:[\u200c'-][^\W_]+)*", clean_text, re.U))


def _count_nospace_chars(clean_text: str) -> int:
    return len(re.sub(r"\s+", "", clean_text))


def _extract_and_validate_files(wikitext: str) -> tuple[list[str], list[str]]:
    """Extract media filenames outside code blocks and validate link formatting."""
    cleaned = _strip_code_blocks_clean(wikitext)
    filenames: list[str] = []
    errors: list[str] = []

    if _BAD_FILE_NS_RE.search(cleaned):
        errors.append("Invalid Persian namespace [[فایل:...]] found (must use [[File:...]] or [[پرونده:...]]).")

    file_start_re = re.compile(r"\[\[(?:File|Image|پرونده)\s*:", re.I)
    n = len(cleaned)
    pos = 0
    while pos < n:
        m = file_start_re.search(cleaned, pos)
        if not m:
            break
        j = m.end()
        depth = 1
        while j < n - 1 and depth > 0:
            if cleaned[j : j + 2] == "[[":
                depth += 1
                j += 2
            elif cleaned[j : j + 2] == "]]":
                depth -= 1
                j += 2
            else:
                j += 1
        if depth != 0:
            snippet = cleaned[m.start() : m.start() + 60].replace("\n", " ")
            errors.append(f"Unclosed file link: {snippet}")
            break
        raw_inner = cleaned[m.end() : j - 2]
        fname = raw_inner.split("|", 1)[0].strip()
        if not fname:
            errors.append("Empty filename in [[File:...]] tag.")
        elif "http://" in fname.lower() or "https://" in fname.lower():
            errors.append(f"URL placed inside [[File:...]]: {fname}")
        elif not _VALID_MEDIA_EXT_RE.search(fname):
            errors.append(f"File link missing valid media extension: {fname}")
        else:
            filenames.append(fname)
        pos = j

    open_g = len(re.findall(r"<gallery\b[^>]*>", cleaned, re.I))
    close_g = len(re.findall(r"</gallery>", cleaned, re.I))
    if open_g != close_g:
        errors.append(f"Mismatched <gallery> tags (open={open_g}, close={close_g}).")

    for g in _GALLERY_BLOCK_RE.finditer(cleaned):
        for raw_line in g.group(1).splitlines():
            line = raw_line.strip()
            if not line or line.startswith("<"):
                continue
            fname = line.split("|", 1)[0].strip()
            if fname.lower().startswith(("file:", "image:", "پرونده:")):
                fname = fname.split(":", 1)[1].strip()
            if not fname or not _VALID_MEDIA_EXT_RE.search(fname):
                errors.append(f"Broken gallery file entry: {line[:60]}")
                continue
            filenames.append(fname)

    return filenames, errors


def _has_balanced_brackets(text: str, reference_text: str | None = None) -> tuple[bool, str]:
    stripped = _strip_code_blocks_clean(text)
    ref_stripped = _strip_code_blocks_clean(reference_text) if reference_text is not None else ""

    sq_diff = stripped.count("[[") - stripped.count("]]")
    ref_sq_diff = (ref_stripped.count("[[") - ref_stripped.count("]]")) if reference_text is not None else 0
    if sq_diff != 0 and sq_diff != ref_sq_diff:
        return False, f"Unbalanced [[ vs ]] ({stripped.count('[[')} vs {stripped.count(']]')})"

    br_diff = stripped.count("{{") - stripped.count("}}")
    ref_br_diff = (ref_stripped.count("{{") - ref_stripped.count("}}")) if reference_text is not None else 0
    if br_diff != 0 and br_diff != ref_br_diff:
        return False, f"Unbalanced {{ vs }} ({stripped.count('{{')} vs {stripped.count('}}')})"

    return True, ""


def run_qa_gate(
    en_wikitext: str,
    fa_wikitext: str,
    expected_ref_map: dict[str, str],
    expected_code_locks: CodeLockResult | None = None,
    min_length_ratio: float = 0.65,
) -> tuple[str, QAReport]:
    """Normalize Persian prose and enforce mandatory Community Central QA checks."""
    normalized_fa = normalize_persian_wikitext(fa_wikitext)
    failures: list[str] = []
    warnings: list[str] = []

    en_pure = extract_pure_text(en_wikitext)
    fa_pure = extract_pure_text(normalized_fa)

    en_words = _count_words(en_pure)
    fa_words = _count_words(fa_pure)
    en_pure_chars = _count_nospace_chars(en_pure)
    fa_pure_chars = _count_nospace_chars(fa_pure)

    length_ratio = (fa_pure_chars / en_pure_chars) if en_pure_chars else 1.0
    word_ratio = (fa_words / en_words) if en_words else 1.0

    if en_pure_chars >= 60 and length_ratio < min_length_ratio:
        failures.append(
            f"Pure text length ratio {length_ratio * 100:.1f}% is below mandatory {min_length_ratio * 100:.0f}% threshold."
        )

    # Count headings outside code blocks
    en_no_code = _strip_code_blocks_clean(en_wikitext)
    fa_no_code = _strip_code_blocks_clean(normalized_fa)
    en_h2 = len(_H2_LINE_RE.findall(en_no_code))
    fa_h2 = len(_H2_LINE_RE.findall(fa_no_code))
    en_all_h = len(_ALL_HEADINGS_RE.findall(en_no_code))
    fa_all_h = len(_ALL_HEADINGS_RE.findall(fa_no_code))

    if en_h2 != fa_h2:
        failures.append(f"Level-2 heading (==) count mismatch: EN={en_h2}, FA={fa_h2}.")
    if en_all_h != fa_all_h:
        failures.append(f"Total heading (==..======) count mismatch: EN={en_all_h}, FA={fa_all_h}.")
    for line in normalized_fa.splitlines():
        if re.search(r"</ref>[ \t]*={2,6}", line, re.I) and not is_single_heading_line(line):
            failures.append("Heading glued onto the same line after </ref> tag.")
            break

    unrestored = find_tokens(normalized_fa) + find_lock_tokens(normalized_fa)
    if unrestored:
        failures.append(f"Unrestored placeholder tokens remain: {', '.join(unrestored[:10])}")

    fa_refs = REF_TAG_RE.findall(normalized_fa)
    missing_refs: list[str] = []
    for tok, ref_tag in expected_ref_map.items():
        if ref_tag not in normalized_fa and normalize_persian_wikitext(ref_tag) not in normalized_fa:
            missing_refs.append(tok)
    if missing_refs:
        failures.append(f"Missing restored <ref> tags for tokens: {', '.join(missing_refs)}")
    if len(fa_refs) != len(expected_ref_map):
        failures.append(
            f"Reference count mismatch: expected {len(expected_ref_map)} <ref> tags, found {len(fa_refs)}."
        )

    missing_codes: list[str] = []
    en_code_count = 0
    fa_code_count = 0
    if expected_code_locks is not None:
        en_code_count = len(expected_code_locks.code_map)
        fa_locked_now = lock_protected_constructs(normalized_fa)
        fa_code_count = len(fa_locked_now.code_map)
        for tok, code_val in expected_code_locks.code_map.items():
            if code_val not in normalized_fa:
                missing_codes.append(tok)
        if missing_codes:
            failures.append(f"Locked code/markup blocks altered or missing: {', '.join(missing_codes[:10])}")
        for tok, url_val in expected_code_locks.url_map.items():
            if url_val not in normalized_fa:
                failures.append(f"Locked URL altered or missing ({tok}): {url_val[:60]}")
        for tok, iw_val in expected_code_locks.iw_map.items():
            if iw_val not in normalized_fa:
                failures.append(f"Locked interwiki target altered or missing ({tok}): {iw_val[:60]}")
        for tok, mw_val in expected_code_locks.magic_map.items():
            if mw_val not in normalized_fa:
                failures.append(f"Locked magic word altered or missing ({tok}): {mw_val}")

    boilerplate_hits = [label for label, pat in BANNED_BOILERPLATE_PATTERNS if pat.search(normalized_fa)]
    if boilerplate_hits:
        failures.append(f"Forbidden boilerplate phrases found: {', '.join(boilerplate_hits)}")

    # Check Arabic ي/ك only outside locked code blocks and interlanguage links
    fa_prose_only = _INTERLANG_MASK_RE.sub("", fa_no_code)
    arabic_chars = len(re.findall(r"[\u064a\u0643]", fa_prose_only))
    if arabic_chars > 0:
        failures.append(f"Arabic ي/ك characters remain outside code blocks: {arabic_chars}")

    en_files, _ = _extract_and_validate_files(en_wikitext)
    fa_files, file_errors = _extract_and_validate_files(normalized_fa)
    en_file_set = {f.replace("_", " ").lower() for f in en_files}
    for f in fa_files:
        if f.replace("_", " ").lower() not in en_file_set:
            file_errors.append(f"Unknown or translated file name not in EN source: {f}")
    if len(fa_files) != len(en_files):
        file_errors.append(f"File count mismatch: EN={len(en_files)}, FA={len(fa_files)}")
    if file_errors:
        failures.extend(file_errors)

    balanced, bal_msg = _has_balanced_brackets(normalized_fa, en_wikitext)
    if not balanced:
        failures.append(bal_msg)

    if _CODE_FENCE_RE.search(fa_no_code):
        failures.append("Markdown code fence ``` leaked into final wikitext.")

    report = QAReport(
        passed=(len(failures) == 0),
        failures=failures,
        warnings=warnings,
        en_word_count=en_words,
        fa_word_count=fa_words,
        en_pure_chars=en_pure_chars,
        fa_pure_chars=fa_pure_chars,
        length_ratio_pct=round(length_ratio * 100.0, 2),
        word_ratio_pct=round(word_ratio * 100.0, 2),
        en_h2_count=en_h2,
        fa_h2_count=fa_h2,
        en_all_headings_count=en_all_h,
        fa_all_headings_count=fa_all_h,
        en_refs_count=len(expected_ref_map),
        fa_refs_count=len(fa_refs),
        en_code_blocks_count=en_code_count,
        fa_code_blocks_count=fa_code_count,
        unrestored_tokens=unrestored,
        missing_expected_refs=missing_refs,
        missing_expected_codes=missing_codes,
        boilerplate_hits=boilerplate_hits,
        arabic_char_count=arabic_chars,
        broken_file_links=file_errors,
        en_file_count=len(en_files),
        fa_file_count=len(fa_files),
    )
    return normalized_fa, report
