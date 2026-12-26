"""CLI entrypoint for Community Central FA pipeline."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from .code_protector import (
    lock_protected_constructs,
    restore_protected_constructs,
)
from .config import DEFAULT_GEMINI_MODEL, DEFAULT_SOURCE_APIS, PipelineConfig
from .fetcher import fetch_english_wikitext
from .link_mapper import map_internal_links
from .publisher import PipelineStateStore, WikiPublisher
from .qa_gate import QAReport, normalize_persian_wikitext, run_qa_gate
from .ref_manager import lock_references, restore_references
from .template_mapper import map_templates
from .writer import GeminiSectionWriter


def print_qa_report(en_title: str, fa_title: str, source_api: str, model: str, report: QAReport) -> None:
    """Print structured numerical QA and lock-integrity report."""
    status = "PASSED" if report.passed else "FAILED"
    print("\n================ QA GATE REPORT ================")
    print(f"Status                  : {status}")
    print(f"Page                    : {en_title} -> {fa_title}")
    print(f"Source API              : {source_api}")
    print(f"Gemini Model            : {model}")
    print("------------------------------------------------")
    print(f"Words (EN vs FA)        : {report.en_word_count} vs {report.fa_word_count} ({report.word_ratio_pct:.2f}%)")
    print(f"Pure chars (EN vs FA)   : {report.en_pure_chars} vs {report.fa_pure_chars} ({report.length_ratio_pct:.2f}% | min 65.0%)")
    print(f"H2 Headings (EN vs FA)  : {report.en_h2_count} vs {report.fa_h2_count}")
    print(f"All Headings (EN vs FA) : {report.en_all_headings_count} vs {report.fa_all_headings_count}")
    print(f"Refs (EN vs FA)         : {report.en_refs_count} vs {report.fa_refs_count}")
    print(f"Locked code blocks      : EN={report.en_code_blocks_count} vs FA={report.fa_code_blocks_count}")
    print(f"Files (EN vs FA)        : {report.en_file_count} vs {report.fa_file_count} (broken={len(report.broken_file_links)})")
    print(f"Unrestored tokens       : {len(report.unrestored_tokens)}")
    print(f"Boilerplate hits        : {len(report.boilerplate_hits)}")
    print(f"Remaining Arabic ي/ك    : {report.arabic_char_count}")
    if report.warnings:
        print("Warnings                :")
        for w in report.warnings:
            print(f"  - {w}")
    if report.failures:
        print("Failures                :")
        for f in report.failures:
            print(f"  - {f}")
    print("================================================\n", flush=True)


def _needs_title_translation(en_title: str, current_fa_title: str) -> bool:
    if not current_fa_title or current_fa_title == en_title:
        return True
    core = current_fa_title.split(":", 1)[-1].strip()
    return not bool(re.search(r"[\u0600-\u06FF]", core))


def run_single_page(
    page_title: str,
    fa_title: str,
    cfg: PipelineConfig,
    dry_run: bool = True,
    output_path: Path | None = None,
    resume: bool = False,
    writer: GeminiSectionWriter | None = None,
    publisher: WikiPublisher | None = None,
) -> int:
    """Execute Fetch -> Lock (<ref>, code, magic, tplparam, URL, IW) -> Translate -> Map Links -> Restore -> QA Gate -> Publish."""
    state_store = publisher.state_store if publisher else PipelineStateStore(cfg.state_db_path)
    existing = state_store.get_page(page_title)
    if existing and existing.get("status") == "existing_complete":
        print(
            f"Skipping '{page_title}' (protected complete human-written Persian page '{existing.get('fa_title')}').",
            flush=True,
        )
        return 0
    if resume and existing and existing.get("status") == "published":
        print(f"Skipping '{page_title}' (already published in state DB, revid={existing.get('published_revid')}).")
        return 0

    print(f"[1/6] Fetching English wikitext for '{page_title}'...", flush=True)
    fetched = fetch_english_wikitext(page_title, source_apis=cfg.source_apis, retries=cfg.max_retries)
    print(
        f"  Fetched from {fetched.source_api} (canonical='{fetched.canonical_title}', ns={fetched.namespace}, revid={fetched.revid}, chars={len(fetched.wikitext)})",
        flush=True,
    )

    print("[2/6] Locking <ref>, code blocks, magic words, template params, URLs, and interwikis...", flush=True)
    locked_refs = lock_references(fetched.wikitext)
    code_locks = lock_protected_constructs(locked_refs.masked_text)
    print(
        f"  Locked: refs={len(locked_refs.ref_map)}, code={len(code_locks.code_map)}, "
        f"magic={len(code_locks.magic_map)}, tplparam={len(code_locks.tplparam_map)}, "
        f"url={len(code_locks.url_map)}, iw={len(code_locks.iw_map)}, lang_iw={len(code_locks.lang_interwikis)}",
        flush=True,
    )

    active_writer = writer or GeminiSectionWriter(
        api_key=cfg.gemini_api_key,
        model=cfg.model,
        delay_seconds=cfg.request_delay_sec,
        max_retries=cfg.max_retries,
        glossary_path=cfg.glossary_path,
    )

    resolved_fa_title = fa_title.strip() or (existing.get("fa_title") if existing else "") or fetched.canonical_title
    if _needs_title_translation(fetched.canonical_title, resolved_fa_title):
        resolved_fa_title = active_writer.translate_page_title(fetched.canonical_title, namespace=fetched.namespace)
        state_store.enqueue_page(
            en_title=page_title,
            fa_title=resolved_fa_title,
            namespace=fetched.namespace,
            en_size=len(fetched.wikitext.encode("utf-8")),
        )
    elif not existing:
        state_store.enqueue_page(
            en_title=page_title,
            fa_title=resolved_fa_title,
            namespace=fetched.namespace,
            en_size=len(fetched.wikitext.encode("utf-8")),
        )

    print(
        f"[3/6] Translating sections via Gemini ({cfg.model}, delay={cfg.request_delay_sec:.1f}s) -> '{resolved_fa_title}'...",
        flush=True,
    )
    write_result = active_writer.write_article(
        source_title=fetched.canonical_title,
        fa_title=resolved_fa_title,
        locked_wikitext=code_locks.masked_text,
        code_locks=code_locks,
        verbose=True,
    )

    title_map = state_store.get_title_map()

    def _postprocess_and_qa(raw_persian: str) -> tuple[str, QAReport]:
        # Map internal links and templates while code blocks are STILL locked as __CODE_XXX__
        link_res = map_internal_links(raw_persian, title_map)
        if link_res.mapped_links:
            print(f"  Mapped internal links ({len(link_res.mapped_links)}): {link_res.mapped_links[:6]}", flush=True)
        tpl_res = map_templates(link_res.wikitext)
        if tpl_res.replacements_applied:
            print(f"  Mapped templates ({len(tpl_res.replacements_applied)}): {sorted(set(tpl_res.replacements_applied))}", flush=True)

        prose_norm = normalize_persian_wikitext(tpl_res.wikitext)
        restored_code, missing_code, unknown_code = restore_protected_constructs(prose_norm, code_locks)
        restored_all, missing_refs, unknown_refs = restore_references(restored_code, locked_refs.ref_map)

        final_txt, report = run_qa_gate(
            en_wikitext=fetched.wikitext,
            fa_wikitext=restored_all,
            expected_ref_map=locked_refs.ref_map,
            expected_code_locks=code_locks,
        )
        if missing_code:
            report.failures.append(f"Missing restored code/lock tokens: {missing_code[:10]}")
            report.passed = False
        if unknown_code:
            report.failures.append(f"Unknown code/lock tokens emitted: {unknown_code[:10]}")
            report.passed = False
        if missing_refs:
            report.warnings.append(f"Restore pass reported missing ref tokens: {missing_refs}")
        if unknown_refs:
            report.failures.append(f"Unknown __REF_XXX__ tokens emitted: {unknown_refs}")
            report.passed = False
        return final_txt, report

    print("[4/6] Mapping [[Help:...]] links, restoring locks, and running QA Gate...", flush=True)
    final_fa, qa_report = _postprocess_and_qa(write_result.persian_wikitext)

    if not qa_report.passed and write_result.used_batching:
        print(
            f"  [QA Gate batched fallback] Batched draft failed ({'; '.join(qa_report.failures)}); "
            f"re-running single-section mode...",
            flush=True,
        )
        write_result = active_writer.write_article(
            source_title=fetched.canonical_title,
            fa_title=resolved_fa_title,
            locked_wikitext=code_locks.masked_text,
            code_locks=code_locks,
            verbose=True,
            enable_batching=False,
        )
        final_fa, qa_report = _postprocess_and_qa(write_result.persian_wikitext)

    safe_slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", fetched.canonical_title).strip("_").lower() or "page"
    resolved_out = output_path or (cfg.project_root / "wiki_pipeline_outputs" / f"{safe_slug}.wikitext")
    resolved_out.parent.mkdir(parents=True, exist_ok=True)
    resolved_out.write_text(final_fa, encoding="utf-8")
    print(f"[5/6] Saved Persian output -> {resolved_out}", flush=True)
    print(
        f"  Gemini usage: model(s)={write_result.model_used}, api_calls={write_result.api_calls}, "
        f"bypassed={write_result.bypassed_sections}, batched_calls={write_result.batched_calls}",
        flush=True,
    )

    print_qa_report(fetched.canonical_title, resolved_fa_title, fetched.source_api, write_result.model_used, qa_report)

    print("[6/6] Publisher / State update...", flush=True)
    active_publisher = publisher or WikiPublisher(
        credentials_path=cfg.credentials_path,
        api_url=cfg.target_api,
        publish_delay_sec=cfg.publish_delay_sec,
        state_store=state_store,
        source_apis=cfg.source_apis,
        bot_username=cfg.bot_username,
        bot_password=cfg.bot_password,
    )
    try:
        revid = active_publisher.publish_page(
            en_title=page_title,
            fa_title=resolved_fa_title,
            wikitext=final_fa,
            qa_report=qa_report,
            summary="",
            dry_run=dry_run,
            output_path=resolved_out,
        )
    except ValueError as exc:
        print(f"  [BLOCKED BY QA GATE] {exc}", file=sys.stderr)
        return 2

    if dry_run:
        print("  DRY RUN complete: 0 edits sent to wiki.")
    else:
        print(f"  Published '{resolved_fa_title}' successfully (revid={revid}).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Community Central EN->FA translation pipeline.")
    parser.add_argument("--page", required=True, help="English page title (e.g. Help:Infoboxes)")
    parser.add_argument("--fa-title", default="", help="Optional explicit Persian target page title")
    parser.add_argument("--model", default=DEFAULT_GEMINI_MODEL, help=f"Gemini model ID (default: {DEFAULT_GEMINI_MODEL})")
    parser.add_argument("--delay", type=float, default=6.0, help="Seconds between Gemini API requests (default: 6.0)")
    parser.add_argument("--publish-delay", type=float, default=1.8, help="Seconds between MediaWiki edits (default: 1.8)")
    parser.add_argument("--source-api", default="", help="Override English MediaWiki API URL")
    parser.add_argument("--output", type=Path, default=None, help="Local output .wikitext file path")
    parser.add_argument("--env", type=Path, default=None, help="Path to .env file")
    parser.add_argument("--dry-run", action="store_true", help="Do not publish to wiki; write local file & QA report only")
    parser.add_argument("--resume", action="store_true", help="Skip if already marked published in SQLite state DB")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    args = build_parser().parse_args(argv)
    source_apis = (args.source_api,) if args.source_api else DEFAULT_SOURCE_APIS
    cfg = PipelineConfig.load(
        env_path=args.env,
        model=args.model,
        request_delay_sec=args.delay,
        publish_delay_sec=args.publish_delay,
        source_apis=source_apis,
    )
    return run_single_page(
        page_title=args.page.strip(),
        fa_title=args.fa_title.strip(),
        cfg=cfg,
        dry_run=args.dry_run,
        output_path=args.output,
        resume=args.resume,
    )
