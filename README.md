# fa-community-central-bot

Automated, resumable English-to-Persian (`community.fandom.com` -> `community.fandom.com/fa`) translation and publishing pipeline for **Fandom Community Central**.

## Features
- **Prioritized Queue (`cc_pipeline_state.db`)**:
  1. Help namespace (`ns=12` -> `راهنما:`)
  2. Main namespace hubs (`ns=0`)
  3. Project policies & admin guides (`ns=4` -> `انجمن مرکزی:`)
- **Existing Page Protection**: Detects complete manually-written Persian pages and protects them (`existing_complete`) from accidental overwrite.
- **Strict Code & Markup Locking (`code_protector.py`)**: Locks `<ref>`, `<syntaxhighlight>`, `<source>`, `<pre>`, `<nowiki>`, `<code>`, `<templatedata>`, template parameter keys, magic words (`__TOC__`, etc.), URLs, and interwiki targets prior to LLM translation and verifies exact restoration.
- **Fandom UI Glossary (`fandom_ui_glossary.json`)**: Extracted from live `meta=allmessages` + curated Fandom/MediaWiki Persian UI terminology.
- **Media & License Sync (`media_sync.py`)**: Discovers active license template from `MediaWiki:Licenses` on `community.fandom.com/fa/api.php` (`{{کک-یاد-سه}}`), uploads missing files with empty edit comments (`""`), and links back to the English source file.
- **GitHub Actions (`.github/workflows/cc_sync.yml`)**: Scheduled twice daily (`37 9 * * *`, `11 15 * * *` UTC) with `workflow_dispatch` (`limit`, `dry_run`), safe edit delays, clean 429 quota exit, and automated `cc_pipeline_state.db` persistence.

## Local Usage

```bash
pip install -r requirements.txt

# Refresh glossary from live Community Central APIs
python -m wiki_pipeline.glossary_builder

# Refresh SQLite page queue and audit existing FA pages
python -m wiki_pipeline.discovery

# Dry-run on a single Help page (no wiki edits)
python -m wiki_pipeline --page "Help:Infoboxes" --dry-run

# Run prioritized batch
python -m wiki_pipeline.batch --limit 30
```
