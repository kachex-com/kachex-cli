"""kachex document upload CLI and client library."""

from .client import (
    DirectIdentifierError,
    kachexAuthenticationError,
    kachexClient,
    kachexError,
)
from .metadata import DocumentMetadata, DocumentRecord
from .settings import kachexSettings, SettingsError
from .sync import SyncConflictError, SyncResult, sync_documents
from .website import WebsiteIndexError, WebsiteIndexResult, index_website

__all__ = [
    "DocumentMetadata",
    "DocumentRecord",
    "DirectIdentifierError",
    "kachexClient",
    "kachexAuthenticationError",
    "kachexError",
    "kachexSettings",
    "SettingsError",
    "SyncConflictError",
    "SyncResult",
    "WebsiteIndexError",
    "WebsiteIndexResult",
    "index_website",
    "sync_documents",
]
