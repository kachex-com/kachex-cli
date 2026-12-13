from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from kachex_sdk.client import SnippetContentLimitError
from kachex_sdk.metadata import DocumentMetadata
from kachex_sdk.sync import SyncConflictError, sync_documents

WORKSPACE_ID = "00000000-0000-4000-8000-000000000007"
DOCUMENT_IDS = (
    "00000000-0000-4000-8000-000000000001",
    "00000000-0000-4000-8000-000000000002",
)
REMOTE_ID = "00000000-0000-4000-8000-000000000042"


class FakeClient:
    def __init__(self) -> None:
        self.uploads: list[tuple[Path, str]] = []
        self.updates: list[tuple[Path, str]] = []
        self.deletes: list[str] = []
        self.contents: dict[str, str] = {}
        self.names: dict[str, str] = {}

    def upload_text_document(self, path: Path, workspace_id: str) -> str:
        self.uploads.append((path, workspace_id))
        document_id = DOCUMENT_IDS[len(self.uploads) - 1]
        self.names[document_id] = path.name
        self.contents[document_id] = self._document_text(path)
        return document_id

    def update_text_document(self, path: Path, document_id: str) -> None:
        self.updates.append((path, document_id))
        self.contents[document_id] = self._document_text(path)

    @staticmethod
    def _document_text(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return "converted office content"

    def get_document_content(self, document_id: str, workspace_id: str) -> str | None:
        return self.contents.get(document_id)

    def list_documents(self, workspace_id: str) -> list[dict[str, object]]:
        return [
            {"id": document_id, "name": self.names[document_id], "content": content}
            for document_id, content in self.contents.items()
        ]

    def delete_document(self, document_id: str) -> None:
        self.deletes.append(document_id)
        self.contents.pop(document_id, None)
        self.names.pop(document_id, None)


class SyncDocumentsTests(TestCase):
    def test_sync_lists_all_oversized_files_before_uploading_any(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "first.md"
            second = root / "second.md"
            first.write_text("x" * 290_001, encoding="utf-8")
            second.write_text("y" * 300_001, encoding="utf-8")
            metadata = DocumentMetadata(root / "metadata.json")
            client = FakeClient()

            with self.assertRaises(SnippetContentLimitError) as error:
                sync_documents(client, metadata, root, WORKSPACE_ID, ("md",))

            self.assertIn(str(first), str(error.exception))
            self.assertIn(str(second), str(error.exception))
            self.assertEqual(client.uploads, [])

    def test_sync_uploads_updates_and_deletes_documents(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            document = root / "notes.md"
            document.write_text("first", encoding="utf-8")
            metadata = DocumentMetadata(root / "metadata.json")
            client = FakeClient()

            self.assertEqual(sync_documents(client, metadata, root, WORKSPACE_ID, ("md",)).uploaded, 1)
            document.write_text("second", encoding="utf-8")
            self.assertEqual(sync_documents(client, metadata, root, WORKSPACE_ID, ("md",)).updated, 1)
            document.unlink()
            self.assertEqual(sync_documents(client, metadata, root, WORKSPACE_ID, ("md",)).deleted, 1)

            self.assertEqual(client.uploads, [(document, WORKSPACE_ID)])
            self.assertEqual(client.updates, [(document, DOCUMENT_IDS[0])])
            self.assertEqual(client.deletes, [DOCUMENT_IDS[0]])

    def test_sync_pulls_remote_markdown_and_writes_office_sidecar(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            document = root / "report.docx"
            document.write_bytes(b"original office document")
            metadata = DocumentMetadata(root / "metadata.json")
            client = FakeClient()

            sync_documents(client, metadata, root, WORKSPACE_ID, ("docx",))
            client.contents[DOCUMENT_IDS[0]] = "# Remote edit"
            result = sync_documents(client, metadata, root, WORKSPACE_ID, ("docx",))

            sidecar = root / ".kachex-remote" / "report.docx.md"
            self.assertEqual(result.pulled, 1)
            self.assertEqual(sidecar.read_text(encoding="utf-8"), "# Remote edit")
            self.assertEqual(document.read_bytes(), b"original office document")

    def test_sync_rejects_local_and_remote_conflict(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            document = root / "notes.md"
            document.write_text("initial", encoding="utf-8")
            metadata = DocumentMetadata(root / "metadata.json")
            client = FakeClient()

            sync_documents(client, metadata, root, WORKSPACE_ID, ("md",))
            document.write_text("local edit", encoding="utf-8")
            client.contents[DOCUMENT_IDS[0]] = "remote edit"

            with self.assertRaisesRegex(SyncConflictError, "changed locally and remotely"):
                sync_documents(client, metadata, root, WORKSPACE_ID, ("md",))

    def test_sync_pulls_remote_markdown_into_tracked_file(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            document = root / "notes.md"
            document.write_text("initial", encoding="utf-8")
            metadata = DocumentMetadata(root / "metadata.json")
            client = FakeClient()

            sync_documents(client, metadata, root, WORKSPACE_ID, ("md",))
            client.contents[DOCUMENT_IDS[0]] = "remote edit"
            result = sync_documents(client, metadata, root, WORKSPACE_ID, ("md",))

            self.assertEqual(result.pulled, 1)
            self.assertEqual(document.read_text(encoding="utf-8"), "remote edit")

    def test_sync_imports_new_remote_snippet(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            metadata = DocumentMetadata(root / "metadata.json")
            client = FakeClient()
            client.contents[REMOTE_ID] = "# Remote only"
            client.names[REMOTE_ID] = "remote-note"

            result = sync_documents(client, metadata, root, WORKSPACE_ID, ("md",))

            imported = root / "remote-note.md"
            record = metadata.get(imported)
            self.assertEqual(result.pulled, 1)
            self.assertEqual(imported.read_text(encoding="utf-8"), "# Remote only")
            self.assertIsNotNone(record)
            self.assertEqual(record.id if record else None, REMOTE_ID)

    def test_sync_recreates_remote_deleted_snippet_from_local_file(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            document = root / "notes.md"
            document.write_text("local content", encoding="utf-8")
            metadata = DocumentMetadata(root / "metadata.json")
            client = FakeClient()
            sync_documents(client, metadata, root, WORKSPACE_ID, ("md",))
            client.contents.pop(DOCUMENT_IDS[0])
            client.names.pop(DOCUMENT_IDS[0])

            result = sync_documents(client, metadata, root, WORKSPACE_ID, ("md",))

            record = metadata.get(document)
            self.assertEqual(result.uploaded, 1)
            self.assertEqual(record.id if record else None, DOCUMENT_IDS[1])
            self.assertEqual(client.contents[DOCUMENT_IDS[1]], "local content")
