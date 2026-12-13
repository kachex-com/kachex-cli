from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from kachex_sdk.metadata import DocumentMetadata

WORKSPACE_ID = "00000000-0000-4000-8000-000000000007"
SNIPPET_ID = "00000000-0000-4000-8000-000000000042"


class DocumentMetadataTests(TestCase):
    def test_save_load_and_remove_document(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            document = root / "notes.txt"
            document.write_text("notes", encoding="utf-8")
            metadata_path = root / "metadata.json"

            metadata = DocumentMetadata(metadata_path)
            metadata.record(document, document_id=SNIPPET_ID, workspace_id=WORKSPACE_ID)
            metadata.save()

            loaded = DocumentMetadata.load(metadata_path)
            record = loaded.get(document)
            self.assertIsNotNone(record)
            self.assertEqual(record.id, SNIPPET_ID)
            self.assertEqual(record.workspace_id, WORKSPACE_ID)
            self.assertEqual(record.name, "notes.txt")
            self.assertEqual(len(record.checksum), 64)
            self.assertFalse(loaded.changed(document))

            document.write_text("changed notes", encoding="utf-8")
            self.assertTrue(loaded.changed(document))

            loaded.remove(document)
            loaded.save()
            self.assertIsNone(DocumentMetadata.load(metadata_path).get(document))
