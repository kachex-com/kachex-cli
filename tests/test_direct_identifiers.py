from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from kachex_sdk import DirectIdentifierError, kachexClient
from kachex_sdk.direct_identifiers import find_direct_identifier


class DirectIdentifierTests(TestCase):
    def test_regex_matches_supported_identifier_categories(self) -> None:
        cases = {
            "SSN: 123-45-6789": "social_security_number",
            "National Insurance number: AB 12 34 56 C": "social_security_number",
            "Passport number: X12345678": "passport_number",
            "National ID card: AB1234567": "national_id_number",
            "Driver license no: D1234567": "driver_license_number",
            "Tax ID: 12-3456789": "tax_id_number",
            "Steuer-ID: 12 345 678 901": "tax_id_number",
            "Steueridentifikationsnummer 12345678901": "tax_id_number",
            "Medicare member ID: MBR1234567": "health_insurance_id",
            "KVNR: A123456789": "health_insurance_id",
            "Krankenversichertennummer ist A123456789": "health_insurance_id",
            "My diagnosis is F32.1.": "health_data",
            "I was diagnosed with F32.1.": "health_data",
            "Ich wurde mit M54.5 diagnostiziert.": "health_data",
            "Patient: Anna Müller\nICD-10 code: M54.5": "health_data",
            "IBAN: GB29 NWBK 6016 1331 9268 19": "bank_account_number",
            "GB29 NWBK 6016 1331 9268 19": "bank_account_number",
            "DE89370400440532013000": "bank_account_number",
            "Credit card number: 4111111111111111": "payment_card_number",
            "4111111111111111": "payment_card_number",
            "CVV: 123": "payment_card_security_code",
            "CVC2 is 1234": "payment_card_security_code",
            "Card security code: 987": "payment_card_security_code",
            "Expiry date: 12/29": "payment_card_expiry",
            "Card expires: 08/2028": "payment_card_expiry",
            "Name on card: Jane Doe": "payment_cardholder_name",
        }
        for text, category in cases.items():
            with self.subTest(category=category):
                self.assertEqual(find_direct_identifier(text), category)

        self.assertIsNone(find_direct_identifier("Order tracking number 123456789"))
        self.assertIsNone(find_direct_identifier("Passport required for travel"))
        self.assertIsNone(find_direct_identifier("Unlabeled number 000-00-0000"))
        self.assertIsNone(find_direct_identifier("A plain 3-digit value is 123"))
        self.assertIsNone(find_direct_identifier("Ordinary name: Jane Doe"))
        self.assertIsNone(find_direct_identifier("Release date: 12/29"))
        self.assertIsNone(find_direct_identifier("Build reference A123456789"))
        self.assertIsNone(find_direct_identifier("KVNR: A12345678"))
        self.assertIsNone(find_direct_identifier("Order number 12 345 678 901"))
        self.assertIsNone(find_direct_identifier("Steuer-ID: 12 345 678 90"))
        self.assertIsNone(find_direct_identifier("ICD-10 code F32.1 is used in a textbook example."))
        self.assertIsNone(find_direct_identifier("Patient education discusses ICD-10 code F32.1."))
        self.assertIsNone(find_direct_identifier("My order number is F32.1"))
        self.assertIsNone(find_direct_identifier("My article discusses ICD-10 code F32.1."))
        self.assertIsNone(find_direct_identifier("My diagnosis is U12.3"))
        self.assertIsNone(find_direct_identifier("87bf26c1-cd03-4a84-b68e-40657400f633"))
        self.assertIsNone(find_direct_identifier("Snippet ID: 87bf26c1-cd03-4a84-b68e-40657400f633"))

    def test_upload_blocks_sensitive_content_before_http_request(self) -> None:
        with TemporaryDirectory() as directory:
            document = Path(directory) / "notes.md"
            document.write_text("Passport number: X12345678", encoding="utf-8")
            client = kachexClient("https://kachex.example")
            client._request = Mock()

            with self.assertRaises(DirectIdentifierError) as raised:
                client.upload_text_document(document, workspace_id="00000000-0000-4000-8000-000000000007")

        self.assertEqual(raised.exception.category, "passport_number")
        self.assertNotIn("X12345678", str(raised.exception))
        client._request.assert_not_called()

    def test_upload_checks_other_transmitted_text_fields(self) -> None:
        with TemporaryDirectory() as directory:
            document = Path(directory) / "notes.md"
            document.write_text("Ordinary notes", encoding="utf-8")
            client = kachexClient("https://kachex.example")
            client._request = Mock()

            with self.assertRaisesRegex(DirectIdentifierError, "social_security_number"):
                client.upload_text_document(
                    document,
                    workspace_id="00000000-0000-4000-8000-000000000007",
                    description="SSN: 123-45-6789",
                )

        client._request.assert_not_called()

    def test_update_blocks_sensitive_content_before_http_request(self) -> None:
        with TemporaryDirectory() as directory:
            document = Path(directory) / "notes.md"
            document.write_text("Tax ID: 12-3456789", encoding="utf-8")
            client = kachexClient("https://kachex.example")
            client._request = Mock()

            with self.assertRaisesRegex(DirectIdentifierError, "tax_id_number"):
                client.update_text_document(
                    document,
                    document_id="00000000-0000-4000-8000-000000000042",
                )

        client._request.assert_not_called()
