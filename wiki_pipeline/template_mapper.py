"""Template mapping and RTL-friendly helper templates for Community Central FA."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

# Lightweight helper templates installed ONLY if missing on FA Community Central.
RTL_HELPER_TEMPLATES: dict[str, str] = {
    "Template:Enabled by default": (
        "<includeonly>{{اعلان|متن='''فعال به‌طور پیش‌فرض:''' این ویژگی به‌طور پیش‌فرض در ویکی‌های فن‌دام فعال است.}}</includeonly>"
        "<noinclude>[[رده:الگوهای پیام]]</noinclude>"
    ),
    "Template:Extension": (
        "<includeonly>{{اعلان|متن='''افزونهٔ مدیاویکی:''' این راهنما به افزونهٔ '''{{{1|}}}''' مربوط است.}}</includeonly>"
        "<noinclude>[[رده:الگوهای پیام]]</noinclude>"
    ),
    "Template:Help and feedback section": (
        "<includeonly>\n"
        "* برای دریافت کمک بیشتر، از [[فوروم:میز کمک|میز کمک انجمن مرکزی]] یا صفحهٔ [[انجمن مرکزی:گزارش‌دادن اشکال|گزارش اشکال و تماس با فن‌دام]] استفاده کنید.\n"
        "</includeonly><noinclude>[[رده:الگوهای راهنما]]</noinclude>"
    ),
    "Template:Code": '<includeonly><code dir="ltr">{{{1|}}}</code></includeonly><noinclude>[[رده:الگوهای متن]]</noinclude>',
    "Template:Key": (
        '<includeonly><kbd style="padding:1px 5px;border:1px solid #aaa;border-radius:3px;'
        'font-size:90%;background:rgba(128,128,128,0.12);" dir="ltr">{{{1|}}}</kbd></includeonly>'
        "<noinclude>[[رده:الگوهای متن]]</noinclude>"
    ),
    "Template:See also": (
        "<includeonly><div class=\"hatnote\" style=\"font-style:italic;margin-bottom:0.5em;\">"
        "همچنین ببینید: [[{{{1|}}}]]{{#if:{{{2|}}}|، [[{{{2}}}]]}}{{#if:{{{3|}}}|، [[{{{3}}}]]}}"
        "</div></includeonly><noinclude>[[رده:الگوهای یادداشت]]</noinclude>"
    ),
    "Template:Main": (
        "<includeonly><div class=\"hatnote\" style=\"font-style:italic;margin-bottom:0.5em;\">"
        "مقالهٔ اصلی: [[{{{1|}}}]]{{#if:{{{2|}}}|، [[{{{2}}}]]}}"
        "</div></includeonly><noinclude>[[رده:الگوهای یادداشت]]</noinclude>"
    ),
    "Template:For": (
        "<includeonly><div class=\"hatnote\" style=\"font-style:italic;margin-bottom:0.5em;\">"
        "برای {{{1|موضوعات دیگر}}}، [[{{{2|}}}]] را ببینید."
        "</div></includeonly><noinclude>[[رده:الگوهای یادداشت]]</noinclude>"
    ),
}

# Map English template names to existing Persian templates already present on FA Community Central
SIMPLE_TEMPLATE_RENAMES: dict[str, str] = {
    "Notice": "اعلان",
    "Documentation": "توضیحات",
    "doc": "توضیحات",
    "Shortcut": "میان‌بر",
    "Policies": "سیاست‌ها",
    "Policy": "سیاست‌ها",
    "Welcome": "خوشامد",
    "Cite web": "یادکرد وب",
    "Wikipedia": "ویکی‌پدیا",
    "Template": "الگو",
    "tl": "الگو",
    "Infobox": "صفحه اطلاعات",
}


@dataclass(slots=True)
class TemplateMapResult:
    """Result of mapping EN Community Central templates onto existing FA equivalents."""

    wikitext: str
    replacements_applied: list[str] = field(default_factory=list)


def map_templates(wikitext: str) -> TemplateMapResult:
    """Map simple EN template aliases to native FA Community Central templates outside code blocks."""
    applied: list[str] = []
    mapped = wikitext

    for src_name, dst_name in SIMPLE_TEMPLATE_RENAMES.items():
        pat = re.compile(rf"(\{{\{{\s*){re.escape(src_name)}(\s*(?:\||\}}))")
        if pat.search(mapped):
            mapped = pat.sub(rf"\1{dst_name}\2", mapped)
            applied.append(f"{src_name}->{dst_name}")

    # Normalize [[فایل:...]] typo if any leaked into [[پرونده:...]]
    if re.search(r"\[\[فایل\s*:", mapped):
        mapped = re.sub(r"\[\[فایل\s*:", "[[پرونده:", mapped)
        applied.append("فایل->پرونده")

    return TemplateMapResult(wikitext=mapped, replacements_applied=applied)


def ensure_helper_templates(
    client: Any,
    templates: dict[str, str] | None = None,
    delay_sec: float = 1.6,
    only_missing: bool = True,
) -> dict[str, str]:
    """Install lightweight RTL helper templates once onto FA Community Central if missing."""
    target_map = templates or RTL_HELPER_TEMPLATES
    titles = list(target_map.keys())
    to_install = dict(target_map)

    if only_missing:
        existing_set: set[str] = set()
        for i in range(0, len(titles), 40):
            chunk = titles[i : i + 40]
            res = client.request(
                {
                    "action": "query",
                    "titles": "|".join(chunk),
                    "prop": "info",
                    "format": "json",
                    "formatversion": "2",
                },
                method="GET",
            )
            for pg in res.get("query", {}).get("pages", []):
                if not pg.get("missing"):
                    title_str = str(pg.get("title", ""))
                    existing_set.add(title_str)
                    if title_str.startswith("الگو:"):
                        existing_set.add("Template:" + title_str[len("الگو:") :])
        to_install = {
            k: v
            for k, v in target_map.items()
            if k not in existing_set and ("الگو:" + k.split(":", 1)[-1]) not in existing_set
        }

    installed: dict[str, str] = {}
    if not to_install:
        return installed

    token = client.refresh_csrf_token()
    for tpl_title, tpl_body in to_install.items():
        resp = client.request(
            {
                "action": "edit",
                "title": tpl_title,
                "text": tpl_body,
                "summary": "",
                "bot": "1",
                "token": token,
                "format": "json",
            }
        )
        installed[tpl_title] = str(resp.get("edit", {}).get("result", "ok"))
        time.sleep(max(1.5, delay_sec))

    return installed
