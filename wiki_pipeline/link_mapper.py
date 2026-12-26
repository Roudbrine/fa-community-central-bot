"""Internal wikilink mapper using cc_pipeline_state.db title registry and standard Persian namespaces."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Matches local wikilinks [[Target]] or [[Target#Section|Display]] (excluding File/Image/Category/interwikis/tokens)
_WIKILINK_RE = re.compile(r"\[\[([^\]|\n]+?)(\|[^\]\n]*)?\]\]")

_SKIP_PREFIXES = (
    "file:",
    "image:",
    "پرونده:",
    "تصویر:",
    "category:",
    "رده:",
    "special:",
    "ویژه:",
    "media:",
    "__iw_",
    "__",
)

_LOCAL_NS_TO_EN: dict[str, tuple[int, str]] = {
    "help:": (12, "Help"),
    "راهنما:": (12, "Help"),
    "community central:": (4, "Community Central"),
    "project:": (4, "Community Central"),
    "انجمن مرکزی:": (4, "Community Central"),
    "template:": (10, "Template"),
    "الگو:": (10, "Template"),
    "mediawiki:": (8, "MediaWiki"),
    "مدیاویکی:": (8, "MediaWiki"),
}


@dataclass(slots=True)
class LinkMapResult:
    """Result of mapping internal wikilinks to Persian DB targets."""

    wikitext: str
    mapped_links: list[str] = field(default_factory=list)
    standardized_ns_links: int = 0


def _normalize_title_key(title: str) -> str:
    clean = title.strip().replace("_", " ")
    clean = re.sub(r"\s+", " ", clean)
    if ":" in clean:
        ns, rest = clean.split(":", 1)
        ns_norm = ns.strip().lower()
        rest_norm = rest.strip()
        if rest_norm:
            rest_norm = rest_norm[0].lower() + rest_norm[1:]
        return f"{ns_norm}:{rest_norm}"
    if clean:
        return clean[0].lower() + clean[1:]
    return clean


def build_normalized_title_index(title_map: dict[str, str]) -> dict[str, str]:
    """Build case/underscore-insensitive index mapping EN titles -> translated FA titles."""
    idx: dict[str, str] = {}
    for en_title, fa_title in title_map.items():
        if not en_title or not fa_title:
            continue
        idx[_normalize_title_key(en_title)] = fa_title
        # Also index Project: alias for Community Central:
        if en_title.lower().startswith("community central:"):
            proj_alias = "Project:" + en_title.split(":", 1)[1]
            idx[_normalize_title_key(proj_alias)] = fa_title
    return idx


def _is_already_persian_title(title: str) -> bool:
    return bool(re.search(r"[\u0600-\u06FF]", title))


def _standardize_unmapped_target(target_no_anchor: str) -> tuple[str, bool]:
    """Convert Help:/Community Central:/Project: prefixes to standard Persian namespace prefixes."""
    stripped = target_no_anchor.strip()
    low = stripped.lower()
    if low.startswith("help:"):
        rest = stripped.split(":", 1)[1].strip()
        return f"راهنما:{rest}", True
    if low.startswith("community central:"):
        rest = stripped.split(":", 1)[1].strip()
        return f"انجمن مرکزی:{rest}", True
    if low.startswith("project:"):
        rest = stripped.split(":", 1)[1].strip()
        return f"انجمن مرکزی:{rest}", True
    return stripped, False


def map_internal_links(
    wikitext: str,
    title_map: dict[str, str],
) -> LinkMapResult:
    """Map [[Help:...]], [[Community Central:...]], and known main pages to Persian DB targets.

    Should be run while code blocks are locked (e.g., __CODE_001__) so code examples are never modified.
    """
    norm_index = build_normalized_title_index(title_map)
    mapped_links: list[str] = []
    standardized_count = 0

    def _replace(m: re.Match[str]) -> str:
        nonlocal standardized_count
        raw_target = m.group(1).strip()
        pipe_part = m.group(2) or ""

        low_target = raw_target.lower()
        if not raw_target or raw_target.startswith("#") or any(low_target.startswith(p) for p in _SKIP_PREFIXES):
            return m.group(0)

        # Skip external-looking colons for interlanguage/interwiki links not locked yet
        if ":" in raw_target:
            prefix = raw_target.split(":", 1)[0].lstrip(":").lower()
            if f"{prefix}:" not in _LOCAL_NS_TO_EN and len(prefix) <= 6 and prefix.isalpha():
                return m.group(0)

        if "#" in raw_target:
            page_part, anchor = raw_target.split("#", 1)
            anchor_suffix = f"#{anchor.strip()}"
        else:
            page_part = raw_target
            anchor_suffix = ""

        # Convert Persian namespace prefix back to EN lookup key if needed
        lookup_page = page_part.strip()
        low_page = lookup_page.lower()
        for ns_prefix, (_, en_ns) in _LOCAL_NS_TO_EN.items():
            if low_page.startswith(ns_prefix):
                rest = lookup_page[len(ns_prefix) :].strip()
                lookup_page = f"{en_ns}:{rest}" if en_ns else rest
                break

        norm_key = _normalize_title_key(lookup_page)
        fa_target = norm_index.get(norm_key)

        if fa_target and _is_already_persian_title(fa_target):
            new_target = f"{fa_target}{anchor_suffix}"
            if new_target != raw_target:
                mapped_links.append(f"{raw_target} -> {new_target}")
            return f"[[{new_target}{pipe_part}]]"

        # If target is already Persian (e.g. [[راهنما:ویرایشگر دیداری]]), keep as-is
        if _is_already_persian_title(page_part):
            return m.group(0)

        # Otherwise preserve standard Persian namespace structure for untranslated Help/Project links
        std_page, changed = _standardize_unmapped_target(page_part)
        if changed:
            standardized_count += 1
            new_target = f"{std_page}{anchor_suffix}"
            return f"[[{new_target}{pipe_part}]]"

        return m.group(0)

    updated = _WIKILINK_RE.sub(_replace, wikitext)
    return LinkMapResult(
        wikitext=updated,
        mapped_links=mapped_links,
        standardized_ns_links=standardized_count,
    )
