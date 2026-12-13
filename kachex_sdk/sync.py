"""Synchronize local text documents with kachex snippets."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from .client import (
    MAX_SNIPPET_CONTENT_LENGTH,
    SnippetContentLimitError,
    kachexClient,
    kachexError,
    snippet_character_length,
)
from .metadata import DocumentMetadata, MetadataError

@dataclass(frozen=True)
class SyncResult:
    """Counts for one local-to-kachex synchronization."""

    uploaded: int = 0
    updated: int = 0
    deleted: int = 0
    pulled: int = 0


class SyncConflictError(RuntimeError):
    """Local and remote document both changed since last synchronization."""


def sync_documents(
    client: kachexClient,
    metadata: DocumentMetadata,
    root: str | Path,
    workspace_id: str,
    document_endings: tuple[str, ...],
    ignored_directories: tuple[str, ...] = (),
) -> SyncResult:
    """Upload new, update changed, and delete removed documents below root."""
    root_path = Path(root).resolve()
    if not root_path.is_dir():
        raise MetadataError(f"Document root is not a directory: {root}")

    documents = _matching_documents(root_path, document_endings, ignored_directories)
    oversized_files = []
    for document in documents:
        try:
            content = client._document_text(document)
        except kachexError:
            continue
        content_length = snippet_character_length(content)
        if content_length > MAX_SNIPPET_CONTENT_LENGTH:
            oversized_files.append((document, content_length))
    if oversized_files:
        raise SnippetContentLimitError(oversized_files)

    uploaded = updated = deleted = pulled = 0
    for document in documents:
        record = metadata.get(document)
        if record is None:
            document_id = client.upload_text_document(document, workspace_id)
            remote_content = client.get_document_content(document_id, workspace_id)
            metadata.record(
                document,
                document_id,
                workspace_id,
                _content_checksum(remote_content),
            )
            metadata.save()
            uploaded += 1
            continue

        local_changed = metadata.changed(document)
        remote_content = client.get_document_content(record.id, record.workspace_id)
        if remote_content is None:
            replacement_id = client.upload_text_document(document, record.workspace_id)
            replacement_content = client.get_document_content(
                replacement_id, record.workspace_id
            )
            if replacement_content is None:
                raise MetadataError(
                    f"Uploaded snippet not found in workspace {record.workspace_id}: {replacement_id}"
                )
            metadata.record(
                document,
                replacement_id,
                record.workspace_id,
                _content_checksum(replacement_content),
            )
            metadata.save()
            uploaded += 1
            continue
        remote_checksum = _content_checksum(remote_content)
        if record.remote_checksum is None:
            # Older metadata lacks a remote baseline; initialize it without pulling.
            if local_changed:
                client.update_text_document(document, record.id)
                remote_content = client.get_document_content(record.id, record.workspace_id)
                remote_checksum = _content_checksum(remote_content)
                updated += 1
            metadata.record(document, record.id, record.workspace_id, remote_checksum)
            metadata.save()
            continue

        remote_changed = remote_checksum != record.remote_checksum
        if local_changed and remote_changed:
            raise SyncConflictError(
                f"Document changed locally and remotely: {document}; resolve conflict and retry"
            )
        if local_changed:
            client.update_text_document(document, record.id)
            remote_content = client.get_document_content(record.id, record.workspace_id)
            metadata.record(
                document,
                record.id,
                record.workspace_id,
                _content_checksum(remote_content),
            )
            metadata.save()
            updated += 1
        elif remote_changed:
            destination = _remote_destination(root_path, document)
            try:
                if document.suffix.lower() in {".md", ".txt"}:
                    document.write_text(remote_content, encoding="utf-8")
                else:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_text(remote_content, encoding="utf-8")
            except OSError as error:
                raise MetadataError(
                    f"Cannot write pulled document {destination}: {error}"
                ) from error
            metadata.record(document, record.id, record.workspace_id, remote_checksum)
            metadata.save()
            pulled += 1

    existing = {str(document.resolve()) for document in documents}
    removed = [
        source
        for source in metadata.documents
        if Path(source).is_relative_to(root_path) and source not in existing
    ]
    for source in removed:
        client.delete_document(metadata.documents[source].id)
        metadata.remove(source)
        metadata.save()
        deleted += 1

    known_ids = {record.id for record in metadata.documents.values()}
    for snippet in client.list_documents(workspace_id):
        try:
            from uuid import UUID

            document_id = str(UUID(str(snippet["id"])))
            name = str(snippet["name"])
            content = snippet["content"]
        except (KeyError, TypeError, ValueError) as error:
            raise MetadataError(f"Invalid remote snippet: {snippet!r}") from error
        if document_id in known_ids:
            continue
        if not isinstance(content, str) or not name:
            raise MetadataError(f"Invalid remote snippet: {snippet!r}")
        document = _new_remote_path(root_path, name)
        document.parent.mkdir(parents=True, exist_ok=True)
        try:
            document.write_text(content, encoding="utf-8")
        except OSError as error:
            raise MetadataError(f"Cannot write pulled document {document}: {error}") from error
        metadata.record(document, document_id, workspace_id, _content_checksum(content))
        metadata.save()
        known_ids.add(document_id)
        pulled += 1
    return SyncResult(uploaded, updated, deleted, pulled)


def _content_checksum(content: str) -> str:
    return sha256(content.encode("utf-8")).hexdigest()


def _remote_destination(root: Path, document: Path) -> Path:
    if document.suffix.lower() in {".md", ".txt"}:
        return document
    relative = document.relative_to(root)
    return root / ".kachex-remote" / relative.parent / f"{document.name}.md"


def _new_remote_path(root: Path, name: str) -> Path:
    basename = name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not basename or basename in {".", ".."}:
        basename = "snippet"
    if Path(basename).suffix.lower() not in {".md", ".txt"}:
        basename += ".md"
    candidate = root / basename
    if not candidate.exists():
        return candidate

    suffix = Path(basename).suffix
    stem = basename[: -len(suffix)]
    index = 2
    while True:
        candidate = root / f"{stem}-{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def _matching_documents(
    root: Path,
    document_endings: tuple[str, ...],
    ignored_directories: tuple[str, ...],
) -> list[Path]:
    endings = {ending.lower().lstrip(".") for ending in document_endings}
    ignored = set(ignored_directories) | {".kachex-remote"}
    return sorted(
        document
        for document in root.rglob("*")
        if document.is_file()
        and document.suffix.lower().lstrip(".") in endings
        and not any(part in ignored for part in document.relative_to(root).parts[:-1])
    )
