"""Extract, lock, and restore <ref> tags using deterministic __REF_XXX__ tokens."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .code_protector import is_single_heading_line

# Match self-closing <ref .../> first, then paired <ref ...>...</ref>.
REF_TAG_RE = re.compile(
    r'<ref\b(?:[^>"\']|"[^"]*"|\'[^\']*\')*?/>'
    r'|<ref\b(?:[^>"\']|"[^"]*"|\'[^\']*\')*?(?<!/)>.*?</ref>',
    re.S | re.I,
)

_REF_TOKEN_RE = re.compile(r"__REF_(\d{3,})__")
_LOOSE_REF_TOKEN_RE = re.compile(
    r"(?:\*{1,2}[ \t]*)?__\s*REF[_\s-]*(\d{3,})\s*__(?:[ \t]*\*{1,2})?"
)

_MONTH_NUM = {
    "january": "01", "jan": "01", "february": "02", "feb": "02",
    "march": "03", "mar": "03", "april": "04", "apr": "04",
    "may": "05", "june": "06", "jun": "06", "july": "07", "jul": "07",
    "august": "08", "aug": "08", "september": "09", "sep": "09", "sept": "09",
    "october": "10", "oct": "10", "november": "11", "nov": "11",
    "december": "12", "dec": "12",
}

_DATE_TEXT_RE = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),\s+(\d{4})\b",
    re.I,
)
_DATE_DMY_RE = re.compile(
    r"\b(\d{1,2})\s+(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{4})\b",
    re.I,
)


@dataclass(slots=True)
class RefLockResult:
    """Result of replacing <ref> tags with immutable __REF_XXX__ tokens."""

    masked_text: str
    ref_map: dict[str, str] = field(default_factory=dict)
    total_found: int = 0


def _normalize_ref_tag(ref_tag: str) -> str:
    """Keep reference tag intact while normalizing English date strings to ISO."""
    out = _DATE_TEXT_RE.sub(
        lambda m: f"{m.group(3)}-{_MONTH_NUM[m.group(1).lower()]}-{int(m.group(2)):02d}",
        ref_tag,
    )
    out = _DATE_DMY_RE.sub(
        lambda m: f"{m.group(3)}-{_MONTH_NUM[m.group(2).lower()]}-{int(m.group(1)):02d}",
        out,
    )
    return out


def lock_references(wikitext: str) -> RefLockResult:
    """Extract all <ref> tags and replace them with __REF_001__ tokens."""
    matches = list(REF_TAG_RE.finditer(wikitext))
    ref_map: dict[str, str] = {}
    parts: list[str] = []
    last_idx = 0

    for counter, match in enumerate(matches, 1):
        parts.append(wikitext[last_idx : match.start()])
        token = f"__REF_{counter:03d}__"
        ref_map[token] = _normalize_ref_tag(match.group(0))
        parts.append(token)
        last_idx = match.end()

    parts.append(wikitext[last_idx:])
    return RefLockResult(
        masked_text="".join(parts),
        ref_map=ref_map,
        total_found=len(matches),
    )


def find_tokens(text: str) -> list[str]:
    """Return ordered list of __REF_XXX__ tokens present in text."""
    return [f"__REF_{m.group(1)}__" for m in _REF_TOKEN_RE.finditer(text)]


def restore_references(
    text: str,
    ref_map: dict[str, str],
) -> tuple[str, list[str], list[str]]:
    """Restore __REF_XXX__ tokens back to real <ref> tags.

    Returns (restored_text, missing_tokens, unknown_tokens).
    """
    def _clean_token(match: re.Match[str]) -> str:
        candidate = f"__REF_{match.group(1)}__"
        return candidate if candidate in ref_map else match.group(0)

    normalized = _LOOSE_REF_TOKEN_RE.sub(_clean_token, text)
    fixed_lines: list[str] = []
    for line in normalized.splitlines(keepends=True):
        if re.search(r"__REF_\d{3,}__[ \t]*={2,6}", line) and not is_single_heading_line(line.rstrip("\r\n")):
            line = re.sub(r"(__REF_\d{3,}__)[ \t]*(={2,6})", r"\1\n\n\2", line)
        line = re.sub(r"(__REF_\d{3,}__)[ \t]*((?:File|Image|پرونده)\s*:)", r"\1\n\2", line, flags=re.I)
        fixed_lines.append(line)
    normalized = "".join(fixed_lines)

    present_tokens = set(find_tokens(normalized))
    missing_tokens = [tok for tok in ref_map if tok not in present_tokens]
    unknown_tokens = sorted(tok for tok in present_tokens if tok not in ref_map)

    restored = _REF_TOKEN_RE.sub(
        lambda m: ref_map.get(f"__REF_{m.group(1)}__", m.group(0)),
        normalized,
    )
    return restored, missing_tokens, unknown_tokens
