"""Strict placeholder locking and restoration for code blocks, template parameters, magic words, URLs, and interwikis."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Protected tag families (case-insensitive)
_CODE_TAG_OPEN_RE = re.compile(
    r'''<!--|<(syntaxhighlight|source|pre|nowiki|code|templatedata|math)\b(?:[^>"']|"[^"]*"|'[^']*')*(/?)>''',
    re.I | re.S,
)

# MediaWiki double-underscore behavior switches (excluding our internal __TOKEN_001__ placeholders)
_MAGIC_SWITCH_RE = re.compile(
    r"__(?!(?:REF|CODE|MAGIC|TPLPARAM|URL|IW)_\d{3,}__)[A-Z][A-Z0-9_]{1,35}__",
)

# Standalone all-caps MediaWiki variable calls like {{PAGENAME}}, {{SITENAME}}, {{BASEPAGENAME}}
_MAGIC_VAR_RE = re.compile(
    r"\{\{\s*(?:PAGENAME|BASEPAGENAME|SUBPAGENAME|FULLPAGENAME|TALKPAGENAME|SUBJECTPAGENAME|"
    r"NAMESPACE|NAMESPACENUMBER|SITENAME|SERVER|SERVERNAME|SCRIPTPATH|STYLEPATH|"
    r"CURRENTYEAR|CURRENTMONTH|CURRENTMONTHNAME|CURRENTDAY|CURRENTTIME|CURRENTTIMESTAMP|"
    r"NUMBEROFARTICLES|NUMBEROFPAGES|NUMBEROFFILES|NUMBEROFUSERS|NUMBEROFEDITS|"
    r"REVISIONID|REVISIONUSER|REVISIONTIMESTAMP|PAGEID|DIRMARK|DIRECTIONMARK|!)\s*\}\}",
)

# Triple-brace template parameter definitions: {{{param|}}} or {{{param}}} or {{{param|default}}}
_TRIPLE_PARAM_EMPTY_RE = re.compile(r"\{\{\{\s*([a-zA-Z0-9_-]+)\s*(?:\|\s*)?\}\}\}")
_TRIPLE_PARAM_DEFAULT_RE = re.compile(r"\{\{\{\s*([a-zA-Z0-9_-]+)\s*\|")

# External URLs outside code blocks
_URL_RE = re.compile(r"https?://[^\s\]\[<>\"'|{}]+", re.I)

# Known non-local interwiki prefixes (excluding language codes handled separately and local File/Help/Template/Category/Project/Special)
_INTERWIKI_PREFIXES = (
    "m",
    "mw",
    "mediawiki",
    "meta",
    "commons",
    "wikipedia",
    "wiktionary",
    "wikibooks",
    "wikiquote",
    "wikisource",
    "wikinews",
    "wikiversity",
    "wikidata",
    "w",
    "c",
    "dev",
    "wikia",
    "fandom",
    "templates",
    "portability",
    "community",
)
_IW_LINK_RE = re.compile(
    r"\[\[(:?(?:" + "|".join(_INTERWIKI_PREFIXES) + r"):[^\]|\n]+?)(\|[^\]]+)?\]\]",
    re.I,
)

# Bottom-of-page interlanguage links (e.g., [[de:...]], [[fr:...]], [[en:...]])
_LANG_INTERWIKI_LINE_RE = re.compile(
    r"(?m)^[ \t]*\[\[(?:[a-z]{2,3}|simple|zh-[a-z]+):[^\]\n]+\]\][ \t]*\r?\n?",
    re.I,
)

_ALL_TOKEN_PATTERNS: dict[str, re.Pattern[str]] = {
    "CODE": re.compile(r"__CODE_(\d{3,})__"),
    "MAGIC": re.compile(r"__MAGIC_(\d{3,})__"),
    "TPLPARAM": re.compile(r"__TPLPARAM_(\d{3,})__"),
    "URL": re.compile(r"__URL_(\d{3,})__"),
    "IW": re.compile(r"__IW_(\d{3,})__"),
}

_LOOSE_TOKEN_RE = re.compile(
    r"(?:\*{1,2}[ \t]*)?__\s*(CODE|MAGIC|TPLPARAM|URL|IW)[_\s-]*(\d{3,})\s*__(?:[ \t]*\*{1,2})?"
)

_SINGLE_HEADING_LINE_RE = re.compile(r"^[ \t]*(={2,6})(?:(?!={2,6}).)+\1[ \t]*$")
_GLUED_TOKEN_HEADING_RE = re.compile(
    r"__(?:REF|CODE|MAGIC|TPLPARAM|URL|IW)_\d{3,}__[ \t]*={2,6}"
)
_GLUED_TOKEN_FILE_RE = re.compile(
    r"__(?:REF|CODE|MAGIC|TPLPARAM|URL|IW)_\d{3,}__[ \t]*(?:File|Image|پرونده)\s*:",
    re.I,
)


def is_single_heading_line(line: str) -> bool:
    """Return True if line is a single well-formed MediaWiki heading (e.g. '==__CODE_001__==')."""
    return bool(_SINGLE_HEADING_LINE_RE.fullmatch(line))


def find_glued_token_lines(text: str) -> list[str]:
    """Return lines where a locked token is glued before a new heading or gallery File: entry.

    Valid headings containing locked tokens (e.g. '==__CODE_001__==' or '=== __CODE_001__ ===')
    are allowed and NOT flagged.
    """
    bad_lines: list[str] = []
    for line in text.splitlines():
        if _GLUED_TOKEN_FILE_RE.search(line):
            bad_lines.append(line.strip())
            continue
        if _GLUED_TOKEN_HEADING_RE.search(line) and not is_single_heading_line(line):
            bad_lines.append(line.strip())
    return bad_lines


@dataclass(slots=True)
class CodeLockResult:
    """Container holding masked wikitext and reversible placeholder maps."""

    masked_text: str
    code_map: dict[str, str] = field(default_factory=dict)
    magic_map: dict[str, str] = field(default_factory=dict)
    tplparam_map: dict[str, str] = field(default_factory=dict)
    url_map: dict[str, str] = field(default_factory=dict)
    iw_map: dict[str, str] = field(default_factory=dict)
    lang_interwikis: list[str] = field(default_factory=list)

    def all_tokens(self) -> list[str]:
        return [
            *self.code_map.keys(),
            *self.magic_map.keys(),
            *self.tplparam_map.keys(),
            *self.url_map.keys(),
            *self.iw_map.keys(),
        ]

    def full_token_map(self) -> dict[str, str]:
        merged: dict[str, str] = {}
        merged.update(self.url_map)
        merged.update(self.iw_map)
        merged.update(self.tplparam_map)
        merged.update(self.magic_map)
        merged.update(self.code_map)
        return merged


def _find_matching_tag_end(text: str, tag_name: str, search_start: int) -> int:
    """Find end index after matching closing </tag_name>, handling nested same tags and <nowiki>."""
    lower_tag = tag_name.lower()
    open_pat = re.compile(
        rf'''<{re.escape(lower_tag)}\b(?:[^>"']|"[^"]*"|'[^']*')*(/?)>''',
        re.I | re.S,
    )
    close_pat = re.compile(rf"</{re.escape(lower_tag)}\s*>", re.I)

    # For raw parser-block tags, MediaWiki closes on the first closing tag (unless nested same tag in <code>).
    if lower_tag in {"syntaxhighlight", "source", "pre", "nowiki", "templatedata", "math"}:
        m_close = close_pat.search(text, search_start)
        return m_close.end() if m_close else -1

    # For <code>, respect nested <code> and inner <nowiki>...</nowiki>
    depth = 1
    pos = search_start
    n = len(text)
    nowiki_open_re = re.compile(r"<nowiki\b[^>]*>", re.I)
    nowiki_close_re = re.compile(r"</nowiki\s*>", re.I)

    while pos < n and depth > 0:
        m_nw = nowiki_open_re.search(text, pos)
        m_op = open_pat.search(text, pos)
        m_cl = close_pat.search(text, pos)
        if not m_cl:
            return -1

        candidates: list[tuple[int, str, re.Match[str]]] = [(m_cl.start(), "close", m_cl)]
        if m_op:
            candidates.append((m_op.start(), "open", m_op))
        if m_nw and not m_nw.group(0).rstrip().endswith("/>"):
            candidates.append((m_nw.start(), "nowiki", m_nw))
        candidates.sort(key=lambda item: item[0])

        _, kind, match = candidates[0]
        if kind == "nowiki":
            m_nw_end = nowiki_close_re.search(text, match.end())
            pos = m_nw_end.end() if m_nw_end else match.end()
        elif kind == "open":
            if not match.group(1):
                depth += 1
            pos = match.end()
        else:
            depth -= 1
            pos = match.end()
    return pos if depth == 0 else -1


def _lock_code_blocks(text: str) -> tuple[str, dict[str, str]]:
    """Lock outermost code/pre/nowiki/syntaxhighlight/source/templatedata/comment blocks."""
    code_map: dict[str, str] = {}
    out: list[str] = []
    pos = 0
    n = len(text)
    counter = 0

    while pos < n:
        m = _CODE_TAG_OPEN_RE.search(text, pos)
        if not m:
            out.append(text[pos:])
            break

        out.append(text[pos : m.start()])
        raw_match = m.group(0)

        if raw_match == "<!--":
            end_comment = text.find("-->", m.end())
            end_idx = (end_comment + 3) if end_comment != -1 else n
        elif m.group(2) == "/":
            end_idx = m.end()
        else:
            tag_name = m.group(1)
            found_end = _find_matching_tag_end(text, tag_name, m.end())
            if found_end == -1:
                # Unclosed tag: leave verbatim without corrupting the rest of the section
                out.append(raw_match)
                pos = m.end()
                continue
            end_idx = found_end

        counter += 1
        token = f"__CODE_{counter:03d}__"
        code_map[token] = text[m.start() : end_idx]
        out.append(token)
        pos = end_idx

    return "".join(out), code_map


def _lock_magic_words(text: str) -> tuple[str, dict[str, str]]:
    magic_map: dict[str, str] = {}
    counter = 0

    def _sub_magic(match: re.Match[str]) -> str:
        nonlocal counter
        counter += 1
        tok = f"__MAGIC_{counter:03d}__"
        magic_map[tok] = match.group(0)
        return tok

    masked = _MAGIC_SWITCH_RE.sub(_sub_magic, text)
    masked = _MAGIC_VAR_RE.sub(_sub_magic, masked)
    return masked, magic_map


def _lock_template_params_in_calls(text: str, start_counter: int = 0) -> tuple[str, dict[str, str]]:
    """Lock named parameter keys (| key =) inside balanced {{...}} template invocations."""
    tplparam_map: dict[str, str] = {}
    counter = start_counter

    def _new_tok(val: str) -> str:
        nonlocal counter
        counter += 1
        tok = f"__TPLPARAM_{counter:03d}__"
        tplparam_map[tok] = val
        return tok

    def _process_segment(seg: str) -> str:
        """Scan seg for balanced {{...}} calls and lock parameter keys inside them."""
        out: list[str] = []
        i = 0
        n = len(seg)
        while i < n:
            if seg[i : i + 2] == "{{":
                if seg[i : i + 3] == "{{{":
                    # Triple-brace param already handled or leave braces untouched
                    out.append("{{{")
                    i += 3
                    continue
                # Find matching '}}'
                depth = 1
                j = i + 2
                while j < n - 1 and depth > 0:
                    if seg[j : j + 2] == "{{":
                        depth += 1
                        j += 2
                    elif seg[j : j + 2] == "}}":
                        depth -= 1
                        j += 2
                    else:
                        j += 1
                if depth != 0:
                    out.append(seg[i:])
                    break
                inner = seg[i + 2 : j - 2]
                out.append("{{" + _rewrite_template_inner(inner) + "}}")
                i = j
            else:
                out.append(seg[i])
                i += 1
        return "".join(out)

    def _rewrite_template_inner(inner: str) -> str:
        # Split inner by top-level pipes ignoring nested {{...}} and [[...]]
        parts: list[str] = []
        buf: list[str] = []
        b_depth = 0
        sq_depth = 0
        k = 0
        m_len = len(inner)
        while k < m_len:
            two = inner[k : k + 2]
            if two == "{{":
                b_depth += 1
                buf.append(two)
                k += 2
            elif two == "}}" and b_depth > 0:
                b_depth -= 1
                buf.append(two)
                k += 2
            elif two == "[[":
                sq_depth += 1
                buf.append(two)
                k += 2
            elif two == "]]" and sq_depth > 0:
                sq_depth -= 1
                buf.append(two)
                k += 2
            elif inner[k] == "|" and b_depth == 0 and sq_depth == 0:
                parts.append("".join(buf))
                buf.clear()
                k += 1
            else:
                buf.append(inner[k])
                k += 1
        parts.append("".join(buf))

        if not parts:
            return inner

        rebuilt_parts = [parts[0]]
        for arg in parts[1:]:
            m_kv = re.match(r"^(\s*)([a-zA-Z0-9_-]+)(\s*=)(.*)$", arg, re.S)
            if m_kv and not m_kv.group(2).startswith("__"):
                lead_ws, key_name, eq_part, val_part = m_kv.groups()
                tok = _new_tok(key_name)
                rebuilt_parts.append(f"{lead_ws}{tok}{eq_part}{_process_segment(val_part)}")
            else:
                rebuilt_parts.append(_process_segment(arg))
        return "|".join(rebuilt_parts)

    # First lock triple-brace parameter definitions outside code blocks
    def _sub_triple_empty(m: re.Match[str]) -> str:
        return _new_tok(m.group(0))

    def _sub_triple_default(m: re.Match[str]) -> str:
        return _new_tok(m.group(0))

    step1 = _TRIPLE_PARAM_EMPTY_RE.sub(_sub_triple_empty, text)
    step2 = _TRIPLE_PARAM_DEFAULT_RE.sub(_sub_triple_default, step1)
    step3 = _process_segment(step2)
    return step3, tplparam_map


def _lock_urls_and_interwikis(text: str) -> tuple[str, dict[str, str], dict[str, str]]:
    url_map: dict[str, str] = {}
    iw_map: dict[str, str] = {}
    url_cnt = 0
    iw_cnt = 0

    def _sub_url(m: re.Match[str]) -> str:
        nonlocal url_cnt
        raw_url = m.group(0)
        # Strip trailing sentence punctuation if not balanced inside URL
        trailing = ""
        while raw_url and raw_url[-1] in ".,;:!?" or (raw_url.endswith(")") and raw_url.count(")") > raw_url.count("(")):
            trailing = raw_url[-1] + trailing
            raw_url = raw_url[:-1]
        url_cnt += 1
        tok = f"__URL_{url_cnt:03d}__"
        url_map[tok] = raw_url
        return tok + trailing

    masked = _URL_RE.sub(_sub_url, text)

    def _sub_iw(m: re.Match[str]) -> str:
        nonlocal iw_cnt
        target = m.group(1)
        label = m.group(2) or ""
        iw_cnt += 1
        tok = f"__IW_{iw_cnt:03d}__"
        iw_map[tok] = target
        return f"[[{tok}{label}]]"

    masked = _IW_LINK_RE.sub(_sub_iw, masked)
    return masked, url_map, iw_map


def extract_language_interwikis(text: str) -> tuple[str, list[str]]:
    """Extract bottom/standalone interlanguage links (e.g., [[de:...]], [[en:...]]) cleanly."""
    found: list[str] = []

    def _collect(m: re.Match[str]) -> str:
        line = m.group(0).strip()
        if line:
            found.append(line)
        return ""

    cleaned = _LANG_INTERWIKI_LINE_RE.sub(_collect, text)
    return cleaned.strip(), found


def lock_protected_constructs(wikitext: str) -> CodeLockResult:
    """Lock code blocks, magic words, template parameter keys, URLs, and inline interwikis.

    Note: <ref> tags should already be locked via ref_manager.lock_references() first.
    """
    no_lang_iw, lang_iws = extract_language_interwikis(wikitext)
    masked, code_map = _lock_code_blocks(no_lang_iw)
    masked, magic_map = _lock_magic_words(masked)
    masked, tplparam_map = _lock_template_params_in_calls(masked)
    masked, url_map, iw_map = _lock_urls_and_interwikis(masked)
    return CodeLockResult(
        masked_text=masked,
        code_map=code_map,
        magic_map=magic_map,
        tplparam_map=tplparam_map,
        url_map=url_map,
        iw_map=iw_map,
        lang_interwikis=lang_iws,
    )


def find_lock_tokens(text: str, prefix: str | None = None) -> list[str]:
    """Return ordered list of placeholder tokens present in text."""
    if prefix:
        pat = _ALL_TOKEN_PATTERNS[prefix]
        return [f"__{prefix}_{m.group(1)}__" for m in pat.finditer(text)]
    combined = re.compile(r"__(CODE|MAGIC|TPLPARAM|URL|IW)_(\d{3,})__")
    return [f"__{m.group(1)}_{m.group(2)}__" for m in combined.finditer(text)]


def normalize_loose_lock_tokens(text: str, valid_tokens: set[str]) -> str:
    """Fix minor LLM spacing/bolding around placeholder tokens if the numbered token is valid."""
    def _clean(m: re.Match[str]) -> str:
        cand = f"__{m.group(1)}_{m.group(2)}__"
        return cand if cand in valid_tokens else m.group(0)

    return _LOOSE_TOKEN_RE.sub(_clean, text)


def restore_protected_constructs(
    text: str,
    lock_result: CodeLockResult,
) -> tuple[str, list[str], list[str]]:
    """Restore all locked placeholders in reverse order.

    Returns (restored_text, missing_tokens, unknown_tokens).
    """
    full_map = lock_result.full_token_map()
    valid_set = set(full_map.keys())
    normalized = normalize_loose_lock_tokens(text, valid_set)

    present = set(find_lock_tokens(normalized))
    missing = [tok for tok in lock_result.all_tokens() if tok not in present]
    unknown = sorted(tok for tok in present if tok not in valid_set)

    # Restore in reverse lock order across 2 passes so nested locks expand completely
    ordered_maps = (
        lock_result.url_map,
        lock_result.iw_map,
        lock_result.tplparam_map,
        lock_result.magic_map,
        lock_result.code_map,
    )
    restored = normalized
    token_re = re.compile(r"__(CODE|MAGIC|TPLPARAM|URL|IW)_(\d{3,})__")
    for _ in range(2):
        for layer_map in ordered_maps:
            if not layer_map:
                continue
            restored = token_re.sub(
                lambda m, lm=layer_map: lm.get(f"__{m.group(1)}_{m.group(2)}__", m.group(0)),
                restored,
            )

    return restored, missing, unknown
