"""Persistent source document to kachex ID metadata."""

from __future__ import annotations

import json
from hashlib import sha256
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import UUID


class MetadataError(RuntimeError):
    """Local document metadata is invalid."""


@dataclass(frozen=True)
class DocumentRecord:
    """kachex document identity for one local text document."""

    id: str
    workspace_id: str
    name: str
    checksum: str
    remote_checksum: str | None = None


class DocumentMetadata:
    """JSON-backed mapping from resolved source path to kachex snippet ID."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.documents: dict[str, DocumentRecord] = {}

    @classmethod
    def load(cls, path: str | Path) -> "DocumentMetadata":
        """Load metadata, or return empty metadata when file does not exist."""
        metadata = cls(path)
        if not metadata.path.exists():
            return metadata

        try:
            raw = json.loads(metadata.path.read_text(encoding="utf-8"))
            documents = raw["documents"]
            metadata.documents = {
                source: DocumentRecord(
                    id=str(UUID(str(record["id"]))),
                    workspace_id=str(UUID(str(record["workspace_id"]))),
                    name=str(record["name"]),
                    checksum=str(record["checksum"]),
                    remote_checksum=(
                        str(record["remote_checksum"])
                        if record.get("remote_checksum") is not None
                        else None
                    ),
                )
                for source, record in documents.items()
            }
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise MetadataError(f"Invalid metadata file {metadata.path}: {error}") from error
        return metadata

    def record(
        self,
        source: str | Path,
        document_id: str,
        workspace_id: str,
        remote_checksum: str | None = None,
    ) -> None:
        """Associate source document with created kachex snippet."""
        document = Path(source).resolve()
        self.documents[str(document)] = DocumentRecord(
            document_id,
            workspace_id,
            document.name,
            self.checksum(document),
            remote_checksum,
        )

    def get(self, source: str | Path) -> DocumentRecord | None:
        """Return kachex identity for source document."""
        return self.documents.get(str(Path(source).resolve()))

    def remove(self, source: str | Path) -> DocumentRecord:
        """Remove and return kachex identity for source document."""
        key = str(Path(source).resolve())
        try:
            return self.documents.pop(key)
        except KeyError as error:
            raise MetadataError(f"Document not tracked: {source}") from error

    def changed(self, source: str | Path) -> bool:
        """Return whether current source content differs from recorded content."""
        record = self.get(source)
        if record is None:
            raise MetadataError(f"Document not tracked: {source}")
        return record.checksum != self.checksum(source)

    @staticmethod
    def checksum(source: str | Path) -> str:
        """Return SHA-256 for source bytes without decoding document content."""
        document = Path(source)
        try:
            return sha256(document.read_bytes()).hexdigest()
        except OSError as error:
            raise MetadataError(f"Cannot read document {document}: {error}") from error

    def save(self) -> None:
        """Atomically save current mappings."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "documents": {source: asdict(record) for source, record in self.documents.items()},
        }
        temporary_path = self.path.with_suffix(self.path.suffix + ".tmp")
        try:
            temporary_path.write_text(
                json.dumps(payload, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            temporary_path.replace(self.path)
        except OSError as error:
            raise MetadataError(f"Cannot save metadata file {self.path}: {error}") from error
