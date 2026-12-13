"""Command-line document upload, deletion, and teardown."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .client import kachexClient, kachexError
from .metadata import DocumentMetadata, MetadataError
from .settings import kachexSettings, SettingsError
from .sync import SyncConflictError, sync_documents
from .website import WebsiteIndexError, index_website


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Index websites and manage kachex text documents"
    )
    parser.add_argument("--settings", default="kachex.settings.json", help="kachex settings JSON")
    parser.add_argument("--url", help="Override settings server URL")
    parser.add_argument(
        "--metadata",
        help="Override settings metadata path",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init", help="Create default kachex settings JSON")
    auth = commands.add_parser("auth", help="Authorize through website session")
    auth.add_argument(
        "--website-url",
        help="Website URL for browser authorization",
    )
    upload = commands.add_parser("upload", help="Upload one UTF-8 text document")
    upload.add_argument("document", type=Path)
    upload.add_argument("--workspace-name", help="Override settings workspace name")
    upload.add_argument("--description")

    delete = commands.add_parser("delete", help="Delete tracked document")
    delete.add_argument("document", type=Path)

    commands.add_parser(
        "teardown", help="Delete snippets tracked for configured workspace"
    )

    sync = commands.add_parser("sync", help="Synchronize configured text document directory")
    sync.add_argument("root", nargs="?", type=Path, help="Override settings document root")
    sync.add_argument("--workspace-name", help="Override settings workspace name")

    website = commands.add_parser(
        "index-website", help="Create Markdown files from a website"
    )
    website.add_argument("url", help="Starting website URL")
    website.add_argument(
        "--output", type=Path, default=Path("website"), help="Markdown output directory"
    )
    website.add_argument(
        "--max-pages", type=int, default=1000, help="Maximum pages to fetch"
    )
    website.add_argument(
        "--timeout", type=float, default=30, help="HTTP timeout in seconds"
    )
    website.add_argument(
        "--render-javascript",
        action="store_true",
        help="Render pages with Chromium to discover client-side links",
    )
    website.add_argument(
        "--no-sitemap",
        action="store_true",
        help="Do not read robots.txt and sitemap.xml to discover pages",
    )
    website.add_argument(
        "--allow-host",
        action="append",
        default=[],
        metavar="HOST",
        help=(
            "With --render-javascript, also let pages load resources from HOST "
            "(exact host or *.domain); repeatable"
        ),
    )
    website.add_argument(
        "--allow-all-hosts",
        action="store_true",
        help=(
            "With --render-javascript, let pages load resources from any public host; "
            "private, loopback, and link-local addresses stay blocked"
        ),
    )

    args = parser.parse_args()
    try:
        if args.command == "init":
            settings_path = Path(args.settings)
            if settings_path.exists():
                raise SettingsError(f"kachex settings already exist: {settings_path}")
            kachexSettings.defaults().save(settings_path)
            print(f"Initialized {settings_path}")
            return

        if args.command == "index-website":
            result = index_website(
                args.url,
                args.output,
                timeout=args.timeout,
                max_pages=args.max_pages,
                render_javascript=args.render_javascript,
                use_sitemap=not args.no_sitemap,
                allowed_hosts=args.allow_host,
                allow_all_hosts=args.allow_all_hosts,
            )
            for url, message in result.errors:
                print(f"warning: could not index {url}: {message}", file=sys.stderr)
            print(
                f"indexed={result.indexed} skipped={result.skipped} "
                f"failed={len(result.errors)} visited={result.visited} "
                f"truncated={str(result.truncated).lower()} "
                f"duplicates_removed={result.duplicates_removed} "
                f"sitemap_urls={result.sitemap_urls}"
            )
            return

        settings = kachexSettings.load(args.settings)
        client = kachexClient(
            args.url or settings.server_url,
            settings.request_timeout_seconds,
            **({"email": os.environ.get("KACHEX_EMAIL"), "api_key": os.environ.get("KACHEX_API_KEY")}
               if args.command != "auth"
               and (os.environ.get("KACHEX_EMAIL") or os.environ.get("KACHEX_API_KEY")) else {}),
        )
        if args.command == "auth":
            website_url = args.website_url or os.environ.get(
                "KACHEX_WEBSITE_URL", "https://kachex.com"
            )
            client.login_from_browser(website_url)
            print("Authenticated")
            return

        metadata = DocumentMetadata.load(args.metadata or settings.metadata_file)
        client.require_authentication()

        if args.command == "upload":
            workspace_id = client.get_workspace_id(
                args.workspace_name or settings.workspace_name
            )
            existing = metadata.get(args.document)
            if existing is None:
                document_id = client.upload_text_document(
                    args.document,
                    workspace_id,
                    args.description,
                )
                metadata.record(
                    args.document,
                    document_id,
                    workspace_id,
                )
            elif metadata.changed(args.document):
                client.update_text_document(args.document, existing.id)
                metadata.record(args.document, existing.id, existing.workspace_id)
                document_id = existing.id
            else:
                document_id = existing.id
            metadata.save()
            print(document_id)
            return

        if args.command == "sync":
            workspace_id = client.get_workspace_id(
                args.workspace_name or settings.workspace_name
            )
            result = sync_documents(
                client,
                metadata,
                args.root or settings.document_root,
                workspace_id,
                settings.document_endings,
                settings.ignored_directories,
            )
            print(
                f"uploaded={result.uploaded} updated={result.updated} deleted={result.deleted} pulled={result.pulled}"
            )
            return

        if args.command == "teardown":
            workspace_id = client.get_workspace_id(settings.workspace_name)
            deleted = 0
            for source, record in list(metadata.documents.items()):
                if record.workspace_id != workspace_id:
                    continue
                client.delete_document(record.id)
                metadata.remove(source)
                metadata.save()
                deleted += 1
            print(f"deleted={deleted}")
            return

        record = metadata.get(args.document)
        if record is None:
            raise MetadataError(f"Document not tracked: {args.document}")
        client.delete_document(record.id)
        metadata.remove(args.document)
        metadata.save()
    except (
        kachexError,
        MetadataError,
        SettingsError,
        SyncConflictError,
        WebsiteIndexError,
    ) as error:
        parser.exit(1, f"error: {error}\n")


if __name__ == "__main__":
    main()
