"""Build fandom_ui_glossary.json from live Community Central EN/FA allmessages and curated Fandom UI terms."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from .config import DEFAULT_GLOSSARY_PATH, DEFAULT_SOURCE_APIS, DEFAULT_TARGET_API
from .fetcher import request_json

# Curated authoritative Fandom & MediaWiki UI dictionary (normalized Persian ی/ک)
CURATED_FANDOM_UI_TERMS: dict[str, str] = {
    "Admin": "مدیر",
    "Administrator": "مدیر",
    "Administrators": "مدیران",
    "Bureaucrat": "دیوان‌سالار",
    "Bureaucrats": "دیوان‌سالاران",
    "Content Moderator": "ناظر محتوا",
    "Thread Moderator": "ناظر گفتگوها",
    "Rollback": "واگردانی",
    "Recent Changes": "تغییرات اخیر",
    "Recent changes": "تغییرات اخیر",
    "Infobox": "جعبه‌اطلاعات",
    "Infoboxes": "جعبه‌اطلاعات‌ها",
    "Portable Infobox": "جعبه‌اطلاعات قابل‌حمل",
    "Portable Infoboxes": "جعبه‌اطلاعات‌های قابل‌حمل",
    "Classic infobox": "جعبه‌اطلاعات کلاسیک",
    "Category": "رده",
    "Categories": "رده‌ها",
    "Template": "الگو",
    "Templates": "الگوها",
    "Namespace": "فضای نام",
    "Namespaces": "فضاهای نام",
    "Sandbox": "صفحه تمرین",
    "Message Wall": "دیوار پیام",
    "Special page": "صفحه ویژه",
    "Special pages": "صفحه‌های ویژه",
    "Redirect": "تغییرمسیر",
    "Redirects": "تغییرمسیرها",
    "Double redirect": "تغییرمسیر دوتایی",
    "Soft redirect": "تغییرمسیر نرم",
    "VisualEditor": "ویرایشگر دیداری",
    "Visual Editor": "ویرایشگر دیداری",
    "Source Editor": "ویرایشگر متنی",
    "Source editor": "ویرایشگر متنی",
    "Source mode": "حالت متنی",
    "Visual mode": "حالت دیداری",
    "Community Central": "انجمن مرکزی",
    "Fandom": "فندوم",
    "Fandom Staff": "کارکنان فندوم",
    "Wiki Representative": "نمایندهٔ ویکی",
    "Wiki Specialist": "متخصص ویکی",
    "Wiki Manager": "مدیر ویکی",
    "SOAP": "تیم ضد هرزنامه (SOAP)",
    "Talk page": "صفحه بحث",
    "Talk pages": "صفحه‌های بحث",
    "User page": "صفحه کاربری",
    "User profile": "نمایهٔ کاربری",
    "User blog": "وبلاگ کاربری",
    "User rights": "اختیارات کاربری",
    "User group": "گروه کاربری",
    "Autoconfirmed": "تأییدشدهٔ خودکار",
    "Sysop": "مدیر (Sysop)",
    "Bot": "ربات",
    "BotPassword": "گذرواژهٔ ربات",
    "Discussions": "گفتگوها",
    "Article comments": "دیدگاه‌های مقاله",
    "Forum": "فوروم",
    "Theme Designer": "طراح قالب",
    "Wiki Activity": "فعالیت ویکی",
    "Analytics": "آمار و تحلیل",
    "Admin Dashboard": "پیشخوان مدیریت",
    "Community Page": "صفحهٔ جامعه",
    "Watchlist": "فهرست پیگیری",
    "Preferences": "ترجیحات",
    "Contributions": "مشارکت‌ها",
    "Edit conflict": "تعارض ویرایشی",
    "Edit summary": "خلاصه ویرایش",
    "Minor edit": "ویرایش جزئی",
    "Page history": "تاریخچه صفحه",
    "Revision history": "تاریخچه ویرایش‌ها",
    "Diff": "تفاوت",
    "Upload file": "بارگذاری پرونده",
    "Gallery": "نگارخانه",
    "Slider": "اسلایدر",
    "Tabber": "برگه‌ساز (Tabber)",
    "Poll": "نظرسنجی",
    "Block": "بستن دسترسی",
    "Protect": "محافظت",
    "Protection": "محافظت",
    "Delete": "حذف",
    "Speedy deletion": "حذف سریع",
    "Undelete": "احیا",
    "Move": "انتقال",
    "Patrol": "گشت‌زنی",
    "Abuse Filter": "پالایه ویرایش",
    "Interwiki": "میان‌ویکی",
    "Interwiki link": "پیوند میان‌ویکی",
    "Interlanguage link": "پیوند میان‌زبانی",
    "Transclusion": "تراگنجانش",
    "Substitution": "جایگزینی (subst)",
    "Parser function": "تابع تجزیه‌گر",
    "Magic word": "کلمه جادویی",
    "Magic words": "کلمات جادویی",
    "Module": "پودمان",
    "Extension": "افزونه",
    "Wikitext": "ویکی‌متن",
    "MediaWiki": "مدیاویکی",
    "Main Page": "صفحه اصلی",
    "Help page": "صفحه راهنما",
    "Project page": "صفحه پروژه",
    "File": "پرونده",
    "Disambiguation": "ابهام‌زدایی",
    "Stub": "مقاله خرد",
    "Navigation bar": "نوار ناوبری",
    "Top navigation": "ناوبری بالایی",
    "Dark mode": "حالت تاریک",
    "Light mode": "حالت روشن",
    "Table of contents": "فهرست مطالب",
    "Citation": "یادکرد",
    "References": "منابع",
    "Log": "سیاهه",
    "Logs": "سیاهه‌ها",
    "Special:AllPages": "صفحهٔ ویژهٔ همهٔ صفحه‌ها",
    "Special:RecentChanges": "صفحهٔ ویژهٔ تغییرات اخیر",
    "Special:Upload": "صفحهٔ ویژهٔ بارگذاری",
    "Adoption": "سرپرستی ویکی",
    "Vandalism": "خرابکاری",
    "Spam": "هرزنگاری",
    "Two-factor authentication": "احراز هویت دومرحله‌ای",
}

_UI_INCLUDE_KEYWORDS = (
    "admin", "sysop", "bureaucrat", "moderator", "rollback", "recent", "infobox",
    "category", "template", "namespace", "sandbox", "wall", "special", "redirect",
    "visualeditor", "source", "editor", "edit", "history", "watchlist", "preferences",
    "contributions", "upload", "file", "gallery", "block", "protect", "delete", "move",
    "patrol", "bot", "talk", "user", "forum", "discussion", "theme", "log", "protect",
    "abusefilter", "interwiki", "transclusion", "module", "extension", "diff", "revert",
    "undo", "preview", "summary", "minor", "create", "search", "help", "portal",
)


def _normalize_persian(text: str) -> str:
    cleaned = text.replace("\u064a", "\u06cc").replace("\u0643", "\u06a9").strip()
    cleaned = cleaned.replace("فن‌دام", "فندوم").replace("فندام", "فندوم")
    cleaned = re.sub(r"\bویکیا\b", "فندوم", cleaned)
    return cleaned


def _is_clean_ui_pair(key: str, en_val: str, fa_val: str) -> bool:
    if not en_val or not fa_val or en_val == fa_val:
        return False
    words = en_val.split()
    # Keep only concise UI terms/labels (1-3 words), excluding full sentences and tooltips
    if len(words) > 3 or len(en_val) < 3 or len(en_val) > 28 or len(fa_val) > 45:
        return False
    if any(ch in en_val for ch in ("$", "{{", "}}", "<", ">", "\n", "[", "]", "(", ")", "?", "!", ",", ";", "/")):
        return False
    if any(ch in fa_val for ch in ("$", "{{", "}}", "<", ">", "\n", "[", "]", "(", ")", "?", "!", "؛")):
        return False
    if en_val.endswith(".") or fa_val.endswith("."):
        return False
    if not re.search(r"[A-Za-z]", en_val) or not re.search(r"[\u0600-\u06FF]", fa_val):
        return False
    if re.search(r"^(?:http|www\.|mw-|tag-|action-|right-|group-)", en_val, re.I):
        return False
    kl = key.lower()
    if any(noisy in kl for noisy in ("tooltip-", "-desc", "-help", "-intro", "-summary", "-error", "-warning", "abusefilter-edit-builder-vars")):
        return False
    evl = en_val.lower()
    return any(kw in kl or kw in evl for kw in _UI_INCLUDE_KEYWORDS)


def build_fandom_ui_glossary(
    output_path: Path = DEFAULT_GLOSSARY_PATH,
    source_api: str = DEFAULT_SOURCE_APIS[0],
    target_api: str = DEFAULT_TARGET_API,
) -> dict:
    """Query meta=allmessages from EN and FA Community Central and write fandom_ui_glossary.json."""
    en_resp = request_json(
        source_api,
        {"action": "query", "meta": "allmessages", "ammessages": "*", "amlang": "en"},
        timeout=60,
    )
    fa_resp = request_json(
        target_api,
        {"action": "query", "meta": "allmessages", "ammessages": "*", "amlang": "fa"},
        timeout=60,
    )

    en_msgs = {
        m["name"]: str(m.get("content", ""))
        for m in en_resp.get("query", {}).get("allmessages", [])
        if not m.get("missing") and m.get("content")
    }
    fa_msgs = {
        m["name"]: str(m.get("content", ""))
        for m in fa_resp.get("query", {}).get("allmessages", [])
        if not m.get("missing") and m.get("content")
    }

    curated = {k: _normalize_persian(v) for k, v in CURATED_FANDOM_UI_TERMS.items()}
    curated_lower = {k.lower() for k in curated}

    allmessages_extracted: dict[str, str] = {}
    seen_lower: set[str] = set(curated_lower)

    for key in sorted(set(en_msgs) & set(fa_msgs)):
        ev = re.sub(r"\s+", " ", en_msgs[key]).strip().rstrip(":.")
        fv = _normalize_persian(re.sub(r"\s+", " ", fa_msgs[key]).strip().rstrip(":."))
        if not _is_clean_ui_pair(key, ev, fv):
            continue
        ev_low = ev.lower()
        if ev_low in seen_lower:
            continue
        seen_lower.add(ev_low)
        allmessages_extracted[ev] = fv

    merged: dict[str, str] = {}
    merged.update(curated)
    merged.update(allmessages_extracted)

    payload = {
        "source": {
            "en_api": source_api,
            "fa_api": target_api,
            "en_allmessages_total": len(en_msgs),
            "fa_allmessages_total": len(fa_msgs),
            "curated_count": len(curated),
            "allmessages_extracted_count": len(allmessages_extracted),
            "total_terms": len(merged),
        },
        "curated_en_to_fa": curated,
        "allmessages_en_to_fa": allmessages_extracted,
        "en_to_fa": merged,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Build fandom_ui_glossary.json from Community Central APIs.")
    parser.add_argument("--output", type=Path, default=DEFAULT_GLOSSARY_PATH)
    args = parser.parse_args(argv)

    data = build_fandom_ui_glossary(output_path=args.output)
    src = data["source"]
    print(
        f"Built {args.output}: curated={src['curated_count']}, "
        f"allmessages={src['allmessages_extracted_count']}, total={src['total_terms']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
