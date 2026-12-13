# kachex CLI

Synchronizes text documents with kachex snippets. Login credentials read from standard input. Metadata persists source paths, kachex IDs, and SHA-256 checksums. Changed files update snippets; removed files delete tracked snippets.

## Install

From external project root:

```sh
# First clone kachex CLI repository into ./kachex-cli.
python3 -m venv .venv
source .venv/bin/activate; pip install ./kachex-cli
```

## External Project

External project needs kachex package, document directory, and `kachex.settings.json` at project root:

```text
external-project/
  kachex-cli/
  docs/
    handbook.md
    policy.pdf
    handbook.docx
    budget.xlsx
    roadmap.pptx
    metrics.csv
  kachex.settings.json
```

Initialize settings before authentication or document commands:

```sh
kachex init
```

`init` generates `external-project/kachex.settings.json`. Edit it for kachex server and project settings:

```json
{
  "server_url": "https://api.kachex.com",
  "workspace_name": "default",
  "document_root": "docs",
  "document_endings": ["md", "txt", "pdf", "docx", "xlsx", "pptx", "csv"],
  "metadata_file": "kachex.metadata.json",
  "request_timeout_seconds": 30,
  "ignored_directories": [".git", ".venv", "node_modules"]
}
```

`document_endings` selects suffixes without leading dot. PDF files use `pypdf` to extract text; scanned PDFs need OCR before sync. Word (`docx`), Excel (`xlsx`), and PowerPoint (`pptx`) files use MarkItDown and upload as Markdown; CSV files become Markdown tables. Source-file SHA-256 checksums detect changes, including binary documents. `metadata_file` appears after first sync; keep it versioned with project. Authenticated session cookies use `$XDG_STATE_HOME/kachex/sessions/`, or `~/.local/state/kachex/sessions/`, and `%LOCALAPPDATA%\\kachex\\sessions` on Windows. POSIX files use mode `0600`; Windows uses account ACLs. Each kachex server gets separate file.

## Authenticate

### API keys (CLI and CI)

Open website **Account → API keys**. Choose name, expiration (7, 14, 30,
90, 180, 365 days, or never), workspace scope, snippet write access, and optional
chat access. Chat access is separate from snippet write access and uses the same
workspace scope. Chats are stored in your account and use your plan's chat quota.
Copy generated key immediately: secret appears once, only email-bound SHA-256
hash is stored. Revoke keys from same account section.

CLI reads credentials from environment, without loading or saving cookies:

```sh
export KACHEX_EMAIL='you@example.com'
export KACHEX_API_KEY='kx_...'
kachex sync
```

Store `KACHEX_API_KEY` in CI secret manager and set `KACHEX_EMAIL` in CI
environment. Credentials stay out of project settings and metadata.

Python usage:

```python
import os
from kachex_sdk import kachexClient

client = kachexClient(
    "https://your-kachex-api.example",
    email=os.environ["KACHEX_EMAIL"],
    api_key=os.environ["KACHEX_API_KEY"],
)
client.require_authentication()
workspace_id = client.get_workspace_id("product")
documents = client.list_documents(workspace_id)
```

HTTP requests send `X-API-Email` and `X-API-Key`; both are required. Invalid,
expired, or revoked keys return 401. Keys cannot manage accounts, keys, or
admin endpoints. Selected-workspace keys permit reads or reads/writes within
current ownership/team permissions. `all` and `all_shared` scopes are always
read-only, include future accessible workspaces, and support aggregate reads
through `client.get_workspace_id("ALL")` or `"ALL_SHARED"`. Sync/upload/delete
require selected-workspace read/write keys. Chat access uses a separate API-key
permission and remains limited to its workspace scope. See the standalone
`kachex-sdk` project for Python chat usage. API key requests reject redirects
to avoid forwarding credentials; configure final API URL.

### Browser session

`auth` authorizes through website session:

```sh
kachex --settings kachex.settings.json auth
```

`--website-url` defaults to `https://kachex.com`; pass it for self-hosted or local
websites, e.g. `--website-url http://localhost:4200`.

Website performs login, Turnstile, and MFA. CLI receives a one-time handoff code,
exchanges it for normal `kachex_token` cookie, and never receives browser cookie
contents. Set `KACHEX_WEBSITE_URL` to avoid passing `--website-url`.

Stored auth cookies do not trigger Turnstile: authenticated commands call
`/api/v1/workspace`, not `/api/auth/login`. Expired or rejected cookies require
`kachex auth` again. CLI authorization cookies last 90 days by default; server
operators can override this with `JWT_CLI_EXPIRATION_MS`.

## Sync Directory

Run `sync` from pre-commit or on-push workflow. It uploads new documents, patches local changes, pulls remote changes, and deletes snippets for tracked documents removed below `document_root`. Remote edits update tracked `.md` and `.txt` files directly. For PDF and Office sources, sync writes remote Markdown under `document_root/.kachex-remote/` and leaves original file intact. Sync reports an error when local and remote content both changed since last sync; resolve conflict, then retry. Remote-change detection starts for existing metadata after first sync with updated CLI.

Before upload or update, CLI checks extracted document text, snippet name, and upload description for the same direct-identifier patterns used by LiteLLM. Matches raise `DirectIdentifierError` before HTTP request; error includes category but never matched value.

`sync`, `upload`, and `delete` never prompt for credentials. They require API key environment variables or valid saved session; for sessions run `kachex auth` first:

```sh
kachex --settings kachex.settings.json sync
```

Workspace selection uses exact `workspace_name`, not workspace UUID. Keep metadata file versioned. Local hooks and CI must use same metadata to update or delete correct remote IDs. `sync docs --workspace-name product` overrides configured root and workspace for one run.

`.pre-commit-config.yaml` example:

```yaml
repos:
  - repo: local
    hooks:
      - id: sync-kachex-documents
        name: sync kachex documents
        language: system
        pass_filenames: false
        entry: kachex --settings kachex.settings.json sync
```

## Index A Website

Create Markdown files from pages reachable from a starting URL:

```sh
kachex index-website https://docs.example.com/ --output docs/reference
```

The crawler follows HTTP and HTTPS links on the starting page's origin and ignores
fragments and external sites. It also reads `Sitemap:` entries from `robots.txt`
(or `/sitemap.xml`) and adds listed pages below the starting URL's directory; pass
`--no-sitemap` to disable this. The command does not need kachex settings or
authentication. It writes the site's root page as `index.md` and maps other URL
paths to Markdown files below the output directory. Pages with different query
strings get distinct filenames.

Each file starts with YAML frontmatter (`title`, `description`, `source_url`, and
`canonical_url` when it differs). Links between crawled pages point to the local
Markdown files, so the output can be browsed in an editor.

The crawler keeps only the main content of each page (`<main>`, a single
`<article>`, or the body without layout). It writes site layout once instead of
on every page:

- `_layout/header.md`: page headers
- `_layout/navigation.md`: menus and sidebars, merged across pages
- `_layout/footer.md`: page footers
- `_layout/common.md`: paragraphs repeated on at least 60% of pages (5+ pages)

Tables, nested and task lists, code block languages, definition lists, and
callouts (as `> [!NOTE]`-style alerts) are converted to Markdown. Heading
permalinks, skip links, cookie banners, and buttons are dropped.

Besides HTML, the crawler saves linked Markdown and plain-text files as they are
and converts PDF, Word, PowerPoint, and Excel files. If a page advertises its own
Markdown with `<link rel="alternate" type="text/markdown">`, that Markdown replaces
the converted HTML. Responses above 25 MB are skipped.

After indexing, the command removes generated Markdown files with identical
content, also when pages differ only in links to duplicate pages. It keeps the
non-query filename when duplicate URLs include one.

For sites that build links in JavaScript, install browser support and enable
rendering:

```sh
pip install './kachex-cli[browser]'
playwright install chromium
kachex index-website https://docs.example.com/ --output docs/reference --render-javascript
```

Browser mode executes JavaScript from the target site. It allows requests with
the same scheme to the starting host and its subdomains, on any port. A `www.`
starting host also covers its parent domain, so `https://www.example.com/` allows
`example.com` and `api.example.com`. It blocks requests to other hosts or schemes
unless you allow them:

- `--allow-host HOST` allows an exact host (`api.example.net`) or subdomain
  pattern (`*.example.net`). Repeat it for several hosts.
- `--allow-all-hosts` allows HTTP and HTTPS requests to any host that resolves
  only to public addresses. Loopback, private, link-local (including cloud
  metadata), and other non-public addresses stay blocked unless they belong to
  the starting site or an `--allow-host` entry.

It waits up to three seconds, or the
configured timeout if shorter, for active requests. It then allows 500 ms for
delayed requests. If requests remain active, CLI captures the current page. Use
it only with trusted sites.

The default limit is 1,000 fetched URLs. Set `--max-pages` to change the limit and
`--timeout` to change the HTTP timeout in seconds. The command reports skipped
responses, failed URLs, and whether it reached the page limit.

## Upload, Delete, Or Teardown

```sh
kachex --settings kachex.settings.json upload README.md

kachex --settings kachex.settings.json delete README.md

# Delete snippets tracked for configured workspace. Each successful deletion is
# removed from metadata immediately, so rerunning after a failure deletes remaining snippets.
kachex --settings kachex.settings.json teardown
```

## Python

```python
from kachex_sdk import DocumentMetadata, kachexClient

client = kachexClient("https://api.kachex.com")
client.login_from_browser("https://kachex.com")
metadata = DocumentMetadata.load("kachex.metadata.json")
workspace_id = client.get_workspace_id("default")
document_id = client.upload_text_document("README.md", workspace_id=workspace_id)
metadata.record("README.md", document_id, workspace_id=workspace_id)
metadata.save()
```

Authenticated MFA management is also available through `setup_mfa()`,
`enable_mfa()`, `regenerate_mfa_recovery_codes()`, and `disable_mfa()`.
