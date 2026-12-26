"""Resumable SQLite queue state manager and MediaWiki publisher for Community Central FA."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import (
    DEFAULT_CREDENTIALS_PATH,
    DEFAULT_SOURCE_APIS,
    DEFAULT_STATE_DB_PATH,
    DEFAULT_TARGET_API,
    FA_NAMESPACE_NAMES,
)
from .media_sync import MediaSyncReport, sync_article_media
from .mw_client import MediaWikiClient
from .qa_gate import QAReport
from .template_mapper import ensure_helper_templates

VALID_STATUSES = ("pending", "qa_failed", "published", "existing_complete")
_REDIRECT_TARGET_RE = re.compile(r"^\s*#(?:REDIRECT|تغییر_مسیر|تغییرمسیر)\s*\[\[([^\]|#]+)", re.I)


def build_localized_en_redirect_title(en_title: str, fa_title: str) -> str | None:
    """Compute '<PersianNamespace>:<EnglishTitle>' redirect source if distinct from fa_title."""
    clean_en = en_title.strip()
    clean_fa = fa_title.strip()
    if not clean_en or not clean_fa:
        return None

    candidate = clean_en
    if ":" in clean_en:
        ns_part, rest = clean_en.split(":", 1)
        ns_low = ns_part.strip().lower()
        rest_clean = rest.strip()
        if ns_low == "help":
            candidate = f"{FA_NAMESPACE_NAMES[12]}:{rest_clean}"
        elif ns_low in {"community central", "project"}:
            candidate = f"{FA_NAMESPACE_NAMES[4]}:{rest_clean}"

    if candidate.replace("_", " ").lower() == clean_fa.replace("_", " ").lower():
        return None
    return candidate


def to_arabic_variant(title: str) -> str:
    """Convert Persian ی/ک in a title to Arabic ي/ك to detect legacy redirect duplicates."""
    return title.replace("\u06cc", "\u064a").replace("\u06a9", "\u0643")


class PipelineStateStore:
    """SQLite-backed queue and translation registry in cc_pipeline_state.db."""

    def __init__(self, db_path: Path = DEFAULT_STATE_DB_PATH) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pages (
                    en_title TEXT PRIMARY KEY,
                    fa_title TEXT NOT NULL,
                    namespace INTEGER NOT NULL DEFAULT 0,
                    priority INTEGER NOT NULL DEFAULT 1000,
                    status TEXT NOT NULL CHECK(status IN ('pending', 'qa_failed', 'published', 'existing_complete')),
                    existing_fa_status TEXT,
                    existing_fa_revid INTEGER,
                    existing_fa_size INTEGER,
                    en_size INTEGER,
                    qa_report_json TEXT,
                    output_path TEXT,
                    published_revid INTEGER,
                    error_message TEXT,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cols = {row[1] for row in conn.execute("PRAGMA table_info(pages)").fetchall()}
            migrations = {
                "namespace": "ALTER TABLE pages ADD COLUMN namespace INTEGER NOT NULL DEFAULT 0",
                "priority": "ALTER TABLE pages ADD COLUMN priority INTEGER NOT NULL DEFAULT 1000",
                "existing_fa_status": "ALTER TABLE pages ADD COLUMN existing_fa_status TEXT",
                "existing_fa_revid": "ALTER TABLE pages ADD COLUMN existing_fa_revid INTEGER",
                "existing_fa_size": "ALTER TABLE pages ADD COLUMN existing_fa_size INTEGER",
                "en_size": "ALTER TABLE pages ADD COLUMN en_size INTEGER",
            }
            for col_name, ddl in migrations.items():
                if col_name not in cols:
                    conn.execute(ddl)
            conn.commit()

    def enqueue_page(
        self,
        en_title: str,
        fa_title: str,
        namespace: int = 0,
        priority: int | None = None,
        status: str = "pending",
        existing_fa_status: str | None = None,
        existing_fa_revid: int | None = None,
        existing_fa_size: int | None = None,
        en_size: int | None = None,
    ) -> None:
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid status '{status}'; expected one of {VALID_STATUSES}")
        now = datetime.now(timezone.utc).isoformat()
        prio = 1000 if priority is None else int(priority)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pages (
                    en_title, fa_title, namespace, priority, status,
                    existing_fa_status, existing_fa_revid, existing_fa_size, en_size, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(en_title) DO UPDATE SET
                    fa_title = CASE
                        WHEN pages.status IN ('published', 'existing_complete') THEN pages.fa_title
                        ELSE excluded.fa_title
                    END,
                    namespace = excluded.namespace,
                    priority = CASE
                        WHEN ? IS NOT NULL THEN excluded.priority
                        ELSE pages.priority
                    END,
                    status = CASE
                        WHEN pages.status = 'published' THEN 'published'
                        ELSE excluded.status
                    END,
                    existing_fa_status = COALESCE(excluded.existing_fa_status, pages.existing_fa_status),
                    existing_fa_revid = COALESCE(excluded.existing_fa_revid, pages.existing_fa_revid),
                    existing_fa_size = COALESCE(excluded.existing_fa_size, pages.existing_fa_size),
                    en_size = COALESCE(excluded.en_size, pages.en_size),
                    updated_at = excluded.updated_at
                """,
                (
                    en_title, fa_title, int(namespace), prio, status,
                    existing_fa_status, existing_fa_revid, existing_fa_size, en_size, now,
                    priority,
                ),
            )
            conn.commit()

    def update_fa_title(self, en_title: str, fa_title: str) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE pages SET fa_title = ?, updated_at = ? WHERE en_title = ?",
                (fa_title, now, en_title),
            )
            conn.commit()
            return cur.rowcount > 0

    def get_page(self, en_title: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM pages WHERE en_title = ?", (en_title,)).fetchone()
            return dict(row) if row else None

    def list_by_status(self, status: str) -> list[dict]:
        if status not in VALID_STATUSES:
            raise ValueError(f"Unsupported status: {status}")
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM pages WHERE status = ? ORDER BY priority ASC, rowid ASC",
                (status,),
            ).fetchall()
            return [dict(r) for r in rows]

    def count_by_status(self) -> dict[str, int]:
        counts = {s: 0 for s in VALID_STATUSES}
        with self._connect() as conn:
            for row in conn.execute("SELECT status, COUNT(*) AS cnt FROM pages GROUP BY status").fetchall():
                counts[str(row["status"])] = int(row["cnt"])
        return counts

    def count_by_namespace_and_status(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT namespace, status, COUNT(*) AS cnt FROM pages GROUP BY namespace, status ORDER BY namespace ASC, status ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_title_map(self) -> dict[str, str]:
        """Return mapping of en_title -> fa_title for all pages with translated Persian titles."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT en_title, fa_title, status FROM pages"
            ).fetchall()
        title_map: dict[str, str] = {}
        for r in rows:
            en_t = str(r["en_title"])
            fa_t = str(r["fa_title"])
            st = str(r["status"])
            if st in {"published", "existing_complete"} or re.search(r"[\u0600-\u06FF]", fa_t.split(":", 1)[-1]):
                title_map[en_t] = fa_t
        return title_map

    def mark_status(
        self,
        en_title: str,
        fa_title: str,
        status: str,
        qa_report: QAReport | None = None,
        output_path: Path | None = None,
        published_revid: int | None = None,
        error_message: str | None = None,
        namespace: int | None = None,
    ) -> None:
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid status '{status}'; expected one of {VALID_STATUSES}")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pages (
                    en_title, fa_title, namespace, status, qa_report_json,
                    output_path, published_revid, error_message, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(en_title) DO UPDATE SET
                    fa_title = excluded.fa_title,
                    status = excluded.status,
                    qa_report_json = excluded.qa_report_json,
                    output_path = excluded.output_path,
                    published_revid = COALESCE(excluded.published_revid, pages.published_revid),
                    error_message = excluded.error_message,
                    updated_at = excluded.updated_at
                """,
                (
                    en_title,
                    fa_title,
                    int(namespace or 0),
                    status,
                    qa_report.to_json() if qa_report else None,
                    str(output_path) if output_path else None,
                    published_revid,
                    error_message,
                    now,
                ),
            )
            conn.commit()


class WikiPublisher:
    """Publishes QA-verified Persian articles, syncs helper templates/media, and prevents double redirects."""

    def __init__(
        self,
        credentials_path: Path = DEFAULT_CREDENTIALS_PATH,
        api_url: str = DEFAULT_TARGET_API,
        publish_delay_sec: float = 1.8,
        state_store: PipelineStateStore | None = None,
        source_apis: tuple[str, ...] = DEFAULT_SOURCE_APIS,
        bot_username: str = "",
        bot_password: str = "",
    ) -> None:
        self.credentials_path = credentials_path
        self.api_url = api_url
        self.publish_delay_sec = max(1.5, float(publish_delay_sec))
        self.state_store = state_store or PipelineStateStore()
        self.source_apis = source_apis
        self.bot_username = bot_username
        self.bot_password = bot_password
        self._client: MediaWikiClient | None = None
        self._csrf_token: str | None = None
        self._last_edit_ts = 0.0
        self._templates_checked = False

    def _ensure_client(self) -> tuple[MediaWikiClient, str]:
        if self._client is None:
            username = (
                self.bot_username
                or os.getenv("FANDOM_USERNAME", "").strip()
                or os.getenv("FANDOM_BOT_USERNAME", "").strip()
                or os.getenv("WIKI_BOT_USERNAME", "").strip()
                or os.getenv("BOT_USERNAME", "").strip()
            )
            password = (
                self.bot_password
                or os.getenv("FANDOM_PASSWORD", "").strip()
                or os.getenv("FANDOM_BOT_PASSWORD", "").strip()
                or os.getenv("WIKI_BOT_PASSWORD", "").strip()
                or os.getenv("BOT_PASSWORD", "").strip()
            )
            if not (username and password):
                if not self.credentials_path.exists():
                    raise FileNotFoundError(
                        "Fandom credentials not found. Set FANDOM_USERNAME/FANDOM_PASSWORD env vars "
                        f"or provide {self.credentials_path}."
                    )
                creds = json.loads(self.credentials_path.read_text(encoding="utf-8"))
                username = str(creds["username"]).strip()
                password = str(creds["password"]).strip()
            client = MediaWikiClient(api_url=self.api_url, timeout=60, retries=8)
            client.login(username, password)
            self._csrf_token = client.refresh_csrf_token()
            self._client = client
        if not self._csrf_token:
            self._csrf_token = self._client.refresh_csrf_token()
        return self._client, self._csrf_token

    def _respect_publish_delay(self) -> None:
        elapsed = time.monotonic() - self._last_edit_ts
        if self._last_edit_ts > 0 and elapsed < self.publish_delay_sec:
            time.sleep(self.publish_delay_sec - elapsed)

    def _edit_page(self, title: str, text: str, summary: str = "") -> int:
        # Always enforce empty edit summary across all edits on Community Central FA.
        _ = summary
        self._respect_publish_delay()
        client, token = self._ensure_client()
        resp = client.request(
            {
                "action": "edit",
                "title": title,
                "text": text,
                "summary": "",
                "bot": "1",
                "token": token,
                "format": "json",
            }
        )
        self._last_edit_ts = time.monotonic()
        return int(resp.get("edit", {}).get("newrevid", 0) or 0)

    def fix_incoming_redirects(
        self,
        old_title: str,
        target_title: str,
    ) -> list[dict[str, Any]]:
        """Update any redirects pointing to old_title so they point directly to target_title."""
        client, _ = self._ensure_client()
        incoming: list[str] = []
        blcontinue = ""

        while True:
            params: dict[str, str] = {
                "action": "query",
                "list": "backlinks",
                "bltitle": old_title,
                "blfilterredir": "redirects",
                "bllimit": "max",
                "format": "json",
                "formatversion": "2",
            }
            if blcontinue:
                params["blcontinue"] = blcontinue
            res = client.request(params, method="GET")
            for item in res.get("query", {}).get("backlinks", []):
                t = str(item.get("title", ""))
                if t and t not in {old_title, target_title}:
                    incoming.append(t)
            blcontinue = str(res.get("continue", {}).get("blcontinue", ""))
            if not blcontinue:
                break

        updated: list[dict[str, Any]] = []
        for src_title in incoming:
            revid = self._edit_page(src_title, f"#REDIRECT [[{target_title}]]", "")
            updated.append({"title": src_title, "target": target_title, "revid": revid})
        return updated

    def redirect_and_fix_incoming(
        self,
        old_title: str,
        target_title: str,
        create_if_missing: bool = False,
    ) -> dict[str, Any]:
        """Redirect old_title -> target_title safely (never clobbering real content) and fix double redirects."""
        if old_title == target_title:
            return {"old_title": old_title, "redirect_revid": None, "incoming_updated": []}

        client, _ = self._ensure_client()
        q = client.request(
            {
                "action": "query",
                "titles": old_title,
                "prop": "revisions|info",
                "rvprop": "content",
                "rvslots": "main",
                "format": "json",
                "formatversion": "2",
            },
            method="GET",
        )
        pg = (q.get("query", {}).get("pages") or [{}])[0]
        exists = not pg.get("missing")
        is_redir = bool(pg.get("redirect"))
        redirect_revid: int | None = None

        # Only touch existing pages if they are already redirects, or create if missing
        if (exists and is_redir) or (not exists and create_if_missing):
            current_txt = ""
            if exists and pg.get("revisions"):
                current_txt = pg["revisions"][0].get("slots", {}).get("main", {}).get("content", "")
            m = _REDIRECT_TARGET_RE.match(current_txt)
            current_target = m.group(1).strip() if m else ""
            if current_target != target_title:
                redirect_revid = self._edit_page(old_title, f"#REDIRECT [[{target_title}]]", "")

        incoming_updated = self.fix_incoming_redirects(old_title, target_title)
        return {
            "old_title": old_title,
            "existed": exists,
            "redirect_revid": redirect_revid,
            "incoming_updated": incoming_updated,
        }

    def publish_page(
        self,
        en_title: str,
        fa_title: str,
        wikitext: str,
        qa_report: QAReport,
        summary: str = "",
        dry_run: bool = False,
        output_path: Path | None = None,
        auto_sync_templates: bool = True,
        auto_sync_media: bool = True,
        auto_fix_arabic_redirects: bool = True,
        auto_create_en_redirect: bool = True,
        force: bool = False,
    ) -> int | None:
        """Enforce QA Gate, protect complete existing FA pages, sync media, and publish."""
        _ = summary  # summary is strictly empty

        existing_row = self.state_store.get_page(en_title)
        if not dry_run and not force and existing_row and existing_row.get("status") == "existing_complete":
            raise PermissionError(
                f"Refusing to overwrite complete human-written Persian page '{existing_row.get('fa_title')}' for '{en_title}'."
            )

        if not qa_report.passed:
            err = "; ".join(qa_report.failures)
            self.state_store.mark_status(
                en_title=en_title,
                fa_title=fa_title,
                status="qa_failed",
                qa_report=qa_report,
                output_path=output_path,
                error_message=err,
            )
            raise ValueError(f"QA Gate blocked upload for '{en_title}' -> '{fa_title}': {err}")

        if dry_run:
            # Do not clobber existing_complete status during dry-run tests
            target_status = (
                "existing_complete"
                if existing_row and existing_row.get("status") == "existing_complete"
                else "pending"
            )
            self.state_store.mark_status(
                en_title=en_title,
                fa_title=fa_title,
                status=target_status,
                qa_report=qa_report,
                output_path=output_path,
                error_message=None,
            )
            return None

        client, _ = self._ensure_client()

        if auto_sync_templates and not self._templates_checked:
            installed = ensure_helper_templates(client, delay_sec=self.publish_delay_sec, only_missing=True)
            if installed:
                print(f"  [Templates] Installed {len(installed)} missing RTL templates: {list(installed.keys())}", flush=True)
            self._templates_checked = True

        if auto_sync_media:
            sync_report: MediaSyncReport = sync_article_media(
                client=client,
                fa_title=fa_title,
                wikitext=wikitext,
                source_apis=self.source_apis,
                upload_delay_sec=self.publish_delay_sec,
                verbose=True,
            )
            if sync_report.failed:
                print(f"  [MediaSync warning] Failed files: {sync_report.failed}", flush=True)

        revid = self._edit_page(
            title=fa_title,
            text=wikitext,
            summary="",
        )

        if auto_fix_arabic_redirects:
            ar_title = to_arabic_variant(fa_title)
            if ar_title != fa_title:
                redir_info = self.redirect_and_fix_incoming(ar_title, fa_title, create_if_missing=False)
                if redir_info.get("redirect_revid") or redir_info.get("incoming_updated"):
                    print(f"  [DoubleRedirectGuard] {redir_info}", flush=True)

        if auto_create_en_redirect and en_title and en_title != fa_title:
            # Create redirect from '<PersianNamespace>:<EnglishTitle>' (e.g. راهنما:Preferences -> راهنما:ترجیحات)
            # when missing, with empty summary, so earlier [[راهنما:Preferences]] links never stay red.
            localized_en_title = build_localized_en_redirect_title(en_title, fa_title)
            if localized_en_title:
                q_en = client.request(
                    {
                        "action": "query",
                        "titles": localized_en_title,
                        "prop": "info",
                        "format": "json",
                        "formatversion": "2",
                    },
                    method="GET",
                )
                pg_en = (q_en.get("query", {}).get("pages") or [{}])[0]
                if pg_en.get("missing") or pg_en.get("redirect"):
                    en_redir_info = self.redirect_and_fix_incoming(
                        localized_en_title, fa_title, create_if_missing=True
                    )
                    if en_redir_info.get("redirect_revid") or en_redir_info.get("incoming_updated"):
                        print(f"  [EnRedirectSync] {en_redir_info}", flush=True)

        self.state_store.mark_status(
            en_title=en_title,
            fa_title=fa_title,
            status="published",
            qa_report=qa_report,
            output_path=output_path,
            published_revid=revid,
            error_message=None,
        )
        return revid
