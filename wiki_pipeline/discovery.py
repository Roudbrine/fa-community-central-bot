"""Discover, filter, prioritize, and audit Community Central EN/FA pages into cc_pipeline_state.db."""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import DEFAULT_SOURCE_APIS, DEFAULT_STATE_DB_PATH, DEFAULT_TARGET_API, FA_NAMESPACE_NAMES
from .fetcher import request_json
from .publisher import PipelineStateStore

# Foundational Help pages promoted to the front of Priority 1 (ns=12)
CORE_HELP_PRIORITY_ORDER: tuple[str, ...] = (
    "Help:Contents",
    "Help:Getting Started",
    "Help:Editing",
    "Help:VisualEditor",
    "Help:Source editor",
    "Help:Wikitext",
    "Help:Templates",
    "Help:Infoboxes",
    "Help:Infoboxes/Tags",
    "Help:Infoboxes/CSS",
    "Help:Links",
    "Help:Images",
    "Help:Categories",
    "Help:Tables",
    "Help:Namespaces",
    "Help:Redirects",
    "Help:Recent changes",
    "Help:Special pages",
    "Help:User rights",
    "Help:Blocking",
    "Help:Protection",
    "Help:Deletion",
    "Help:Theme Designer",
    "Help:Community CSS and JS",
    "Help:Lua",
    "Help:Magic words",
    "Help:Parser functions",
    "Help:Message Wall",
    "Help:Discussions",
    "Help:Galleries",
    "Help:Cite",
    "Help:Start a new community",
    "Help:Create an account",
)

# Curated initial Persian title hints for well-known Community Central pages
CURATED_FA_TITLES: dict[str, str] = {
    "Help:VisualEditor": "راهنما:ویرایشگر دیداری",
    "Help:Source editor": "راهنما:ویرایشگر متنی",
    "Help:Wikitext": "راهنما:ویکی‌متن",
    "Help:Templates": "راهنما:الگوها",
    "Help:Infoboxes": "راهنما:جعبه‌اطلاعات",
    "Help:Infoboxes/Tags": "راهنما:جعبه‌اطلاعات/برچسب‌ها",
    "Help:Infoboxes/CSS": "راهنما:جعبه‌اطلاعات/CSS",
    "Help:Links": "راهنما:پیوندها",
    "Help:Images": "راهنما:تصویرها",
    "Help:Categories": "راهنما:رده‌ها",
    "Help:Tables": "راهنما:جدول‌ها",
    "Help:Namespaces": "راهنما:فضاهای نام",
    "Help:Redirects": "راهنما:تغییرمسیرها",
    "Help:Special pages": "راهنما:صفحه‌های ویژه",
    "Help:User rights": "راهنما:اختیارات کاربری",
    "Help:Blocking": "راهنما:بستن دسترسی",
    "Help:Protection": "راهنما:محافظت از صفحه‌ها",
    "Help:Deletion": "راهنما:حذف صفحه‌ها",
    "Help:Theme Designer": "راهنما:طراح قالب",
    "Help:Community CSS and JS": "راهنما:CSS و جاوااسکریپت انجمن",
    "Help:Lua": "راهنما:لوآ",
    "Help:Magic words": "راهنما:کلمات جادویی",
    "Help:Parser functions": "راهنما:توابع تجزیه‌گر",
    "Help:Message Wall": "راهنما:دیوار پیام",
    "Help:Discussions": "راهنما:گفتگوها",
    "Help:Galleries": "راهنما:نگارخانه‌ها",
    "Help:Cite": "راهنما:یادکرد منبع",
    "Fandom Policies": "سیاست‌های فن‌دام",
    "Fandom Community Guidelines": "رهنمودهای جامعه فن‌دام",
    "Wiki Rules and Blocking Policy": "قوانین ویکی و سیاست بستن دسترسی",
    "Customization policy": "سیاست سفارشی‌سازی",
    "Community AI Guidelines": "رهنمودهای هوش مصنوعی جامعه",
    "Community Central:Policies": "انجمن مرکزی:سیاست‌ها",
    "Community Central:Guidelines": "انجمن مرکزی:رهنمودها",
    "Community Central:Assume good faith": "انجمن مرکزی:فرض حسن نیت",
    "Community Central:Candidates for speedy deletion": "انجمن مرکزی:نامزدهای حذف سریع",
}

# Known existing FA pages that lack a formal MediaWiki langlink
MANUAL_FA_TO_EN_MAP: dict[str, str] = {
    "انجمن مرکزی": "Community Central",
    "Community Programs Hub": "Community Programs Hub",
    "Admin Plus": "Admin Plus",
    "دیسکورد": "Discord",
    "انجمن مرکزی:مدیران": "Community Central:Admins",
    "انجمن مرکزی:گزارش‌دادن اشکال": "Help:Contacting Fandom",
    "راهنما:مشارکت برای تازه‌واردان": "Help:Contributing For Newcomers",
    "راهنما:راهنماها و توصیه‌ها": "Help:Guides And Advice",
    "راهنما:شروع به کار": "Help:Getting Started",
    "راهنما:گام‌های بعدی شما در فن‌دام/فهرست تازه‌های وبلاگ": "Help:Your Next Steps on Fandom/Blog Feed",
    "راهنما:مسیر شما برای تبدیل شدن به کاربر حرفه‌ای": "Help:Your Next Steps on Fandom/Blog Feed",
    "راهنما:ایجاد حساب کاربری": "Help:Create an account",
    "راهنما:تغییرات اخیر": "Help:Recent changes",
    "راهنما:ویرایش صفحه‌ها": "Help:Editing",
    "راهنما:مطالب": "Help:Contents",
    "راهنما:نخستین گام‌ها در فن‌دام": "Help:Your First Steps on Fandom",
    "راهنما:اولین قدم‌های شما در فن‌دام": "Help:Your First Steps on Fandom",
    "راهنما:نخستین گام‌ها در فن‌دام/فهرست تازه‌های وبلاگ": "Help:Your First Steps on Fandom/Blog Feed",
    "راهنما:گام‌های بعدی شما در فن‌دام": "Help:Your Next Steps on Fandom",
    "راهنما:گام‌های بعدی شما در مورد فن‌دام": "Help:Your Next Steps on Fandom",
    "انجمن مرکزی:ویکیا چه چیزی نیست": "What Fandom is not",
    "انجمن مرکزی:راهنمای حق تکثیر": "Copyright",
    "شروع ویکیای جدید": "Help:Start a new community",
}

_NON_ENGLISH_SUFFIX_RE = re.compile(
    r"/(?:ar|ca|cs|de|el|es|fi|fr|he|hi|hu|id|it|ja|ko|nl|pl|pt|pt-br|ro|ru|sv|th|tr|uk|vi|zh|zh-hans|zh-hant)$",
    re.I,
)
_USER_LEAK_PREFIX_RE = re.compile(
    r"^(?:User|Użytkownik|Usuario|Benutzer|Utilisateur|Utente|کاربر)\s*:",
    re.I,
)


@dataclass(slots=True)
class DiscoveryStats:
    """Summary counts from EN/FA Community Central discovery."""

    raw_en_counts: dict[int, int] = field(default_factory=dict)
    filtered_en_counts: dict[int, int] = field(default_factory=dict)
    excluded_counts: dict[int, int] = field(default_factory=dict)
    fa_nonredirect_counts: dict[int, int] = field(default_factory=dict)
    existing_complete_count: int = 0
    existing_incomplete_count: int = 0
    pending_total: int = 0
    license_template: str = ""
    license_candidates: list[str] = field(default_factory=list)


def _fetch_allpages(api_url: str, ns: int, filterredir: str = "nonredirects") -> list[dict[str, Any]]:
    pages: list[dict[str, Any]] = []
    apcontinue = ""
    while True:
        params: dict[str, str] = {
            "action": "query",
            "list": "allpages",
            "apnamespace": str(ns),
            "apfilterredir": filterredir,
            "aplimit": "max",
        }
        if apcontinue:
            params["apcontinue"] = apcontinue
        res = request_json(api_url, params, timeout=45)
        pages.extend(res.get("query", {}).get("allpages", []))
        apcontinue = str(res.get("continue", {}).get("apcontinue", ""))
        if not apcontinue:
            break
    return pages


def _fetch_pages_sizes_and_contents(
    api_url: str,
    titles: list[str],
    include_content: bool = False,
    lllang: str | None = None,
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(titles), 40):
        chunk = titles[i : i + 40]
        params: dict[str, str] = {
            "action": "query",
            "titles": "|".join(chunk),
            "prop": "revisions|info" + ("|langlinks" if lllang else ""),
            "rvprop": ("content|size|ids" if include_content else "size|ids"),
            "rvslots": "main",
        }
        if lllang:
            params["lllang"] = lllang
            params["lllimit"] = "max"
        res = request_json(api_url, params, timeout=45)
        for pg in res.get("query", {}).get("pages", []):
            if pg.get("missing"):
                continue
            revs = pg.get("revisions") or []
            rev = revs[0] if revs else {}
            content = rev.get("slots", {}).get("main", {}).get("content", "") if include_content else ""
            out[str(pg["title"])] = {
                "title": str(pg["title"]),
                "ns": int(pg.get("ns", 0)),
                "pageid": int(pg.get("pageid", 0)),
                "revid": int(rev.get("revid", 0) or 0),
                "size": int(rev.get("size", 0) or 0),
                "langlinks": pg.get("langlinks", []),
                "content": content,
            }
    return out


def _strip_markup_for_lang_ratio(txt: str) -> str:
    t = re.sub(r"<!--.*?-->", " ", txt, flags=re.S)
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"\[\[(?:[a-z]{2,3}|simple|zh-[a-z]+|Category|رده|File|Image|پرونده):[^\]]+\]\]", " ", t, flags=re.I)
    t = re.sub(r"\[\[[^|\]]+\|([^\]]+)\]\]", r" \1 ", t)
    t = re.sub(r"\[\[([^\]]+)\]\]", r" \1 ", t)
    t = re.sub(r"\{\{[^}]*\}\}", " ", t)
    return t


def _persian_prose_ratio(txt: str) -> float:
    pure = _strip_markup_for_lang_ratio(txt)
    fa_chars = len(re.findall(r"[\u0600-\u06FF]", pure))
    en_chars = len(re.findall(r"[A-Za-z]", pure))
    total = fa_chars + en_chars
    return (fa_chars / total) if total else 0.0


def should_exclude_en_page(title: str, ns: int, size: int = 1) -> tuple[bool, str]:
    """Filter out Talk, User/Blog, archives, sandboxes, duplicate /doc, RfAs, and non-English subpages."""
    if ns in {1, 2, 3, 5, 7, 11, 13, 15, 500, 1200}:
        return True, "excluded_namespace"
    if _USER_LEAK_PREFIX_RE.match(title):
        return True, "leaked_user_page"
    if size == 0:
        return True, "empty_page"

    # Archive / sandbox / doc / test subpages
    if re.search(r"(?:(?::|/)Archives?(?:\b|\s|\d|/)|\(archive\)$|\bForum Archive$)", title, re.I):
        return True, "archive_page"
    if re.search(r"(?:/sandbox$|/doc$|/test$|^Community Central:Sandbox(?:$|/)|^Test\s)", title, re.I):
        return True, "sandbox_test_doc"
    if _NON_ENGLISH_SUFFIX_RE.search(title) or title == "Help:Fandom Community Central/other languages":
        return True, "non_english_subpage"

    if ns == 4:
        if re.match(r"^Community Central:RfA/", title, re.I):
            return True, "rfa_vote_subpage"
        if re.match(r"^Community Central:Fandom communities on Facebook/", title, re.I):
            return True, "facebook_directory_subpage"
        if title in {
            "Community Central:Featured Wikians/nominations",
            "Community Central:Unusedimages",
            "Community Central:Unusedtemplates",
            "Community Central:Unusedtemplates/Footers",
            "Community Central:Not a valid community",
        }:
            return True, "en_maintenance_or_archive"

    return False, ""


def default_fa_placeholder_title(en_title: str, ns: int) -> str:
    """Return curated Persian title if known, else localized Persian namespace + English slug."""
    if en_title in CURATED_FA_TITLES:
        return CURATED_FA_TITLES[en_title]
    if ns == 12 and en_title.lower().startswith("help:"):
        return f"{FA_NAMESPACE_NAMES[12]}:{en_title.split(':', 1)[1].strip()}"
    if ns == 4 and en_title.lower().startswith(("community central:", "project:")):
        return f"{FA_NAMESPACE_NAMES[4]}:{en_title.split(':', 1)[1].strip()}"
    return en_title


def sync_discovery_queue(
    state_store: PipelineStateStore,
    source_api: str = DEFAULT_SOURCE_APIS[0],
    target_api: str = DEFAULT_TARGET_API,
) -> DiscoveryStats:
    """Scan EN and FA Community Central wikis and populate cc_pipeline_state.db cleanly."""
    stats = DiscoveryStats()

    # 1. Fetch all EN non-redirect pages in Help (12), Main (0), Project (4)
    en_raw_by_ns: dict[int, list[str]] = {}
    en_all_titles: list[str] = []
    for ns in (12, 0, 4):
        rows = _fetch_allpages(source_api, ns, "nonredirects")
        titles = [str(r["title"]) for r in rows]
        en_raw_by_ns[ns] = titles
        stats.raw_en_counts[ns] = len(titles)
        en_all_titles.extend(titles)

    en_meta = _fetch_pages_sizes_and_contents(source_api, en_all_titles, include_content=False, lllang="fa")

    # 2. Fetch all FA existing pages (nonredirects + redirects) in ns 12, 0, 4
    fa_all_nonred: list[str] = []
    fa_all_red: list[str] = []
    for ns in (12, 0, 4):
        nonred = [str(r["title"]) for r in _fetch_allpages(target_api, ns, "nonredirects")]
        red = [str(r["title"]) for r in _fetch_allpages(target_api, ns, "redirects")]
        stats.fa_nonredirect_counts[ns] = len(nonred)
        fa_all_nonred.extend(nonred)
        fa_all_red.extend(red)

    fa_meta = _fetch_pages_sizes_and_contents(target_api, fa_all_nonred, include_content=True, lllang="en")

    # Build EN -> list of matching FA pages
    en_to_fa_candidates: dict[str, list[dict[str, Any]]] = {}
    for fa_title, info in fa_meta.items():
        en_match = ""
        ll = info.get("langlinks") or []
        if ll:
            en_match = str(ll[0].get("title", "")).strip()
        if not en_match:
            en_match = MANUAL_FA_TO_EN_MAP.get(fa_title, "")
        if not en_match:
            # Check direct inline [[en:...]] in wikitext
            m_en = re.search(r"\[\[en:([^\]|#]+)", info.get("content", ""), re.I)
            if m_en:
                en_match = m_en.group(1).strip()
        if en_match:
            en_to_fa_candidates.setdefault(en_match.lower(), []).append(info)

    # Also check exact-title FA matches (e.g., Community Programs Hub, Admin Plus, Discord)
    fa_by_lower = {t.lower(): info for t, info in fa_meta.items()}

    # 3. Filter and enqueue in strict priority tiers:
    #    Tier 1 (ns=12): 1000..1999 (core Help pages 1000..1049, rest 1050+)
    #    Tier 2 (ns=0):  2000..2999
    #    Tier 3 (ns=4):  3000..3999
    core_help_rank = {t.lower(): idx for idx, t in enumerate(CORE_HELP_PRIORITY_ORDER)}

    for ns, tier_base in ((12, 1000), (0, 2000), (4, 3000)):
        kept: list[str] = []
        excluded = 0
        for t in en_raw_by_ns[ns]:
            sz = int(en_meta.get(t, {}).get("size", 1))
            drop, _ = should_exclude_en_page(t, ns, size=sz)
            if drop:
                excluded += 1
            else:
                kept.append(t)

        stats.filtered_en_counts[ns] = len(kept)
        stats.excluded_counts[ns] = excluded

        if ns == 12:
            kept.sort(key=lambda title: (0, core_help_rank[title.lower()], title.lower()) if title.lower() in core_help_rank else (1, 0, title.lower()))
        else:
            kept.sort(key=str.lower)

        for offset, en_title in enumerate(kept):
            priority = tier_base + offset
            en_size = int(en_meta.get(en_title, {}).get("size", 0))

            # Check EN->FA langlink + FA->EN candidates + exact title match
            candidates = list(en_to_fa_candidates.get(en_title.lower(), []))
            en_ll = en_meta.get(en_title, {}).get("langlinks") or []
            if en_ll:
                ll_fa_title = str(en_ll[0].get("title", "")).strip()
                if ll_fa_title in fa_meta and fa_meta[ll_fa_title] not in candidates:
                    candidates.append(fa_meta[ll_fa_title])
            if en_title.lower() in fa_by_lower and fa_by_lower[en_title.lower()] not in candidates:
                candidates.append(fa_by_lower[en_title.lower()])

            # Also check localized namespace exact title (e.g. راهنما:..., انجمن مرکزی:...)
            loc_cand = default_fa_placeholder_title(en_title, ns).lower()
            if loc_cand in fa_by_lower and fa_by_lower[loc_cand] not in candidates:
                candidates.append(fa_by_lower[loc_cand])

            # Pick the best (highest Persian content / largest) existing FA candidate if any
            best_fa: dict[str, Any] | None = None
            best_score = -1.0
            for c in candidates:
                c_ratio = _persian_prose_ratio(c.get("content", ""))
                score = c_ratio * 10000.0 + float(c.get("size", 0))
                if score > best_score:
                    best_score = score
                    best_fa = c

            if best_fa is not None:
                fa_title = str(best_fa["title"])
                fa_size = int(best_fa.get("size", 0))
                fa_revid = int(best_fa.get("revid", 0))
                fa_ratio = _persian_prose_ratio(best_fa.get("content", ""))

                is_main_page = en_title == "Community Central"
                is_complete = is_main_page or (
                    fa_size >= 500
                    and fa_ratio >= 0.70
                    and (en_size == 0 or fa_size >= 0.35 * en_size)
                )

                if is_complete:
                    stats.existing_complete_count += 1
                    state_store.enqueue_page(
                        en_title=en_title,
                        fa_title=fa_title,
                        namespace=ns,
                        priority=priority,
                        status="existing_complete",
                        existing_fa_status="complete",
                        existing_fa_revid=fa_revid,
                        existing_fa_size=fa_size,
                        en_size=en_size,
                    )
                else:
                    stats.existing_incomplete_count += 1
                    # Keep existing Persian title if it contains Persian letters, else placeholder
                    chosen_fa_title = fa_title if re.search(r"[\u0600-\u06FF]", fa_title) else default_fa_placeholder_title(en_title, ns)
                    state_store.enqueue_page(
                        en_title=en_title,
                        fa_title=chosen_fa_title,
                        namespace=ns,
                        priority=priority,
                        status="pending",
                        existing_fa_status="incomplete_or_stub",
                        existing_fa_revid=fa_revid,
                        existing_fa_size=fa_size,
                        en_size=en_size,
                    )
            else:
                state_store.enqueue_page(
                    en_title=en_title,
                    fa_title=default_fa_placeholder_title(en_title, ns),
                    namespace=ns,
                    priority=priority,
                    status="pending",
                    existing_fa_status="missing",
                    existing_fa_revid=None,
                    existing_fa_size=None,
                    en_size=en_size,
                )

    stats.pending_total = len(state_store.list_by_status("pending"))
    return stats


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Discover Community Central pages and populate cc_pipeline_state.db.")
    parser.add_argument("--db", type=Path, default=DEFAULT_STATE_DB_PATH)
    args = parser.parse_args(argv)

    store = PipelineStateStore(args.db)
    stats = sync_discovery_queue(store)

    print("=== COMMUNITY CENTRAL DISCOVERY SUMMARY ===")
    for ns, label in ((12, "Help (ns=12)"), (0, "Main (ns=0)"), (4, "Project (ns=4)")):
        print(
            f"  {label:16s}: EN_nonredir={stats.raw_en_counts.get(ns, 0):3d}, "
            f"excluded={stats.excluded_counts.get(ns, 0):3d}, "
            f"queued_scope={stats.filtered_en_counts.get(ns, 0):3d}, "
            f"FA_nonredir={stats.fa_nonredirect_counts.get(ns, 0):2d}"
        )
    print(f"  Existing complete (protected): {stats.existing_complete_count}")
    print(f"  Existing incomplete/stub     : {stats.existing_incomplete_count}")
    print(f"  Total pending in DB          : {stats.pending_total}")
    print(f"  DB counts                    : {store.count_by_status()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
