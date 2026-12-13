"""Regex checks for direct identifiers before outbound CLI requests."""

from __future__ import annotations

import re


IDENTIFIER_RULES: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = (
    (
        "social_security_number",
        (
            re.compile(r"(?<!\d)(?!000|666|9\d{2})\d{3}[- ](?!00)\d{2}[- ](?!0000)\d{4}(?!\d)"),
            re.compile(r"\b(?:ssn|social[ -]+security(?:[ -]+(?:number|no\.?))?)\b(?:\s*(?:is|:|#|no\.?)\s*)?(?<!\d)\d{3}[- ]?\d{2}[- ]?\d{4}(?!\d)", re.IGNORECASE),
            re.compile(r"\b(?:(?:national|social)\s+insurance(?:\s+(?:number|no\.?))?|ni\s+number|nino|sin\s+number)\b\s*(?:is\s*)?[:#]?\s*(?:[A-Z]{2}\s?\d{2}\s?\d{2}\s?\d{2}\s?[A-D]|\d{3}[- ]?\d{3}[- ]?\d{3})\b", re.IGNORECASE),
        ),
    ),
    (
        "passport_number",
        (
            re.compile(r"\b(?:(?:passport|travel document)\s+(?:number|no\.?|is)|passport\s*[:#])\s*(?:is\s*)?[:#]?\s*(?=[A-Z0-9]{6,12}\b)(?=[A-Z0-9]*\d)[A-Z0-9]{6,12}\b", re.IGNORECASE),
        ),
    ),
    (
        "national_id_number",
        (
            re.compile(r"\b(?:(?:national|government)\s+(?:identity|identification)\s+(?:card|number|id)|(?:identity|identification|id)\s+card(?:\s+(?:number|no\.?)|\s*[:#])?|national\s+id(?:\s+(?:number|no\.?)|\s*[:#])?|identity\s+number|identification\s+number|aadhaar(?:\s+(?:number|no\.?)|\s*[:#])?)\b\s*(?:is\s*)?[:#]?\s*(?=[A-Z0-9-]{6,20}\b)(?=[A-Z0-9-]*\d)[A-Z0-9-]{6,20}\b", re.IGNORECASE),
        ),
    ),
    (
        "driver_license_number",
        (
            re.compile(r"\b(?:driver'?s?\s+(?:license|licence)|driving\s+licen[cs]e)(?:\s+(?:number|no\.?)|\s*[:#])\s*(?:is\s*)?[:#]?\s*(?=[A-Z0-9-]{6,20}\b)(?=[A-Z0-9-]*\d)[A-Z0-9-]{6,20}\b", re.IGNORECASE),
        ),
    ),
    (
        "tax_id_number",
        (
            re.compile(r"\b(?:tax(?:payer)?\s+(?:identification|id|number)|tax id|tin|ein|itin|employer identification number|individual taxpayer identification number)(?:\s+(?:number|no\.?)|\s*[:#])?\s*(?:is\s*)?[:#]?\s*(?=[A-Z0-9-]{6,20}\b)(?=[A-Z0-9-]*\d)[A-Z0-9-]{6,20}\b", re.IGNORECASE),
            re.compile(r"\b(?:steuer[- ]?id|steueridentifikationsnummer|steuerliche\s+identifikationsnummer)\b(?:\s*(?:nummer|nr\b\.?)\s*)?(?:ist|lautet)?\s*[:#]?\s*\d{2}\s?\d{3}\s?\d{3}\s?\d{3}\b", re.IGNORECASE),
        ),
    ),
    (
        "health_insurance_id",
        (
            re.compile(r"\b(?:health\s+insurance(?:\s+(?:number|id))?|insurance\s+member\s+id|member\s+(?:id|number)|medicare\s+(?:number|id)|medical\s+record\s+number|mrn)(?:\s+(?:number|no\.?)|\s*[:#])?\s*(?:is\s*)?[:#]?\s*(?=[A-Z0-9-]{6,20}\b)(?=[A-Z0-9-]*\d)[A-Z0-9-]{6,20}\b", re.IGNORECASE),
            re.compile(r"\b(?:kvnr|krankenversichertennummer|krankenversicherungsnummer|versichertennummer|versicherten[- ]?nr)\b\.?\s*(?:ist|lautet)?\s*[:#]?\s*\b[A-Z]\d{9}\b", re.IGNORECASE),
        ),
    ),
    (
        "health_data",
        (
            re.compile(r"(?:\b(?:my|mein(?:e|en|em|er)?)\s+(?:medical\s+|medizinische\s+)?(?:diagnos(?:e|is)|ICD[- ]?10(?:[- ]?CM)?(?:[- ]?(?:code|kode))?)\b[\s\S]{0,40}\b[A-TV-Z]\d{2}(?:\.\d{1,2})?\b|\b[A-TV-Z]\d{2}(?:\.\d{1,2})?\b[\s\S]{0,40}\b(?:my|mein(?:e|en|em|er)?)\s+(?:medical\s+|medizinische\s+)?(?:diagnos(?:e|is)|ICD[- ]?10(?:[- ]?CM)?(?:[- ]?(?:code|kode))?)\b)", re.IGNORECASE),
            re.compile(r"\b(?:i have|ich habe)\s+(?:(?:a|eine|einen)\s+)?diagnos(?:e|is)\b[\s\S]{0,40}\b[A-TV-Z]\d{2}(?:\.\d{1,2})?\b", re.IGNORECASE),
            re.compile(r"(?:\bi was diagnosed(?:\s+with)?\s+\b[A-TV-Z]\d{2}(?:\.\d{1,2})?\b|\bich wurde(?:\s+mit)?\s+\b[A-TV-Z]\d{2}(?:\.\d{1,2})?\b[\s\S]{0,40}\bdiagnostiziert\b)", re.IGNORECASE),
            re.compile(r"\bpatient(?:in)?\s*[:#]\s*[A-ZÄÖÜ][A-Za-zÄÖÜäöüß'’\-]+\s+[A-ZÄÖÜ][A-Za-zÄÖÜäöüß'’\-]+[\s\S]{0,80}\b(?:diagnos(?:e|is|ed|tiziert)|ICD[- ]?10(?:[- ]?CM)?(?:[- ]?(?:code|kode))?)\b[\s\S]{0,40}\b[A-TV-Z]\d{2}(?:\.\d{1,2})?\b", re.IGNORECASE),
        ),
    ),
    (
        "bank_account_number",
        (
            re.compile(r"\b(?:bank\s+account(?:\s+(?:number|no\.?)|\s*[:#])?|account\s+number)\s*(?:is\s*)?[:#]?\s*(?=[A-Z0-9-]{6,20}\b)(?=[A-Z0-9-]*\d)[A-Z0-9-]{6,20}\b", re.IGNORECASE),
            re.compile(r"\bIBAN\s*(?:is\s*)?[:#]?\s*[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]){11,30}\b", re.IGNORECASE),
            re.compile(r"(?<![A-Z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30}(?![A-Z0-9])", re.IGNORECASE),
        ),
    ),
    (
        "payment_card_number",
        (
            re.compile(r"\b(?:credit|debit|payment)\s+card(?:\s+(?:number|no\.?))?\s*(?:is\s*)?[:#]?\s*(?:4(?:[ -]?\d){12}(?:(?:[ -]?\d){3}){0,2}|5[1-5](?:[ -]?\d){14}|3[47](?:[ -]?\d){13}|6(?:011|5\d{2})(?:[ -]?\d){12})\b", re.IGNORECASE),
            re.compile(r"(?<!\d)(?:4(?:[ -]?\d){12}(?:(?:[ -]?\d){3}){0,2}|5[1-5](?:[ -]?\d){14}|3[47](?:[ -]?\d){13}|6(?:011|5\d{2})(?:[ -]?\d){12})(?!\d)"),
        ),
    ),
    (
        "payment_card_security_code",
        (
            re.compile(r"\b(?:cvv2?|cvc2?|cid|card\s+security\s+code|card\s+verification\s+(?:code|value)|security\s+code)(?:\s+(?:number|no\.?))?\s*(?:is\s*)?[:#]?\s*\d{3,4}\b", re.IGNORECASE),
        ),
    ),
    (
        "payment_card_expiry",
        (
            re.compile(r"\b(?:card\s+)?(?:expir(?:y|ation)|expires?|valid\s+thru|valid\s+through)(?:\s+date)?\s*(?:is\s*)?[:#]?\s*(?:0?[1-9]|1[0-2])\s*[/.-]\s*(?:\d{2}|\d{4})\b", re.IGNORECASE),
        ),
    ),
    (
        "payment_cardholder_name",
        (
            re.compile(r"\b(?:name\s+on\s+(?:the\s+)?card|cardholder(?:\s+name)?|card\s+holder(?:\s+name)?)(?:\s+is)?\s*[:#]?\s*[A-Z][A-Z'’\-]*(?:\.[A-Z])?(?:\s+[A-Z][A-Z'’\-]*(?:\.[A-Z])?){0,3}\b", re.IGNORECASE),
        ),
    ),
)


def find_direct_identifier(text: str) -> str | None:
    """Return identifier category for first regex match, without returning value."""
    for category, patterns in IDENTIFIER_RULES:
        if any(pattern.search(text) for pattern in patterns):
            return category
    return None
