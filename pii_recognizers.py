from __future__ import annotations

"""
Custom PII Recognizers for Aggressive Detection
Provides pattern-based and context-aware recognizers to catch PII that NLP models miss.
"""
from presidio_analyzer import Pattern, PatternRecognizer
from presidio_analyzer.recognizer_registry import RecognizerRegistry
from typing import List


def create_phone_recognizer() -> PatternRecognizer:
    """
    Enhanced phone number recognizer with comprehensive pattern coverage.
    Catches all common US/international phone formats.
    """
    patterns = [
        # International format: +1 123-456-7890, +1-123-456-7890
        Pattern("PHONE_INTL_DASH", r'\+\d{1,3}[\s\-]?\d{3}[\s\-]\d{3}[\s\-]\d{4}', 0.9),
        # International with parens: +1 (123) 456-7890
        Pattern("PHONE_INTL_PARENS", r'\+\d{1,3}[\s\-]?\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{4}', 0.9),
        # Parentheses format: (123) 456-7890
        Pattern("PHONE_PARENS", r'\(\d{3}\)[\s\-]?\d{3}[\s\-]?\d{4}', 0.9),
        # Dots format: 123.456.7890
        Pattern("PHONE_DOTS", r'\d{3}\.\d{3}\.\d{4}', 0.9),
        # Simple dash: 123-456-7890
        Pattern("PHONE_DASH", r'\d{3}\-\d{3}\-\d{4}', 0.9),
        # Space separated: 123 456 7890
        Pattern("PHONE_SPACE", r'\d{3}\s\d{3}\s\d{4}', 0.85),
        # Continuous: 1234567890 (10 digits)
        Pattern("PHONE_CONTINUOUS", r'\b\d{10}\b', 0.7),
    ]
    
    return PatternRecognizer(
        supported_entity="PHONE_NUMBER",
        name="enhanced_phone_recognizer",
        patterns=patterns,
        context=["phone", "tel", "call", "mobile", "cell"]
    )


def create_address_recognizer() -> PatternRecognizer:
    """
    Address recognizer for US street addresses.
    Catches street numbers + street names + common suffixes.
    """
    patterns = [
        # Full street address: 123 Main Street, 801 West End Avenue
        Pattern(
            "STREET_FULL",
            r'\d{1,6}\s+(?:[A-Z][a-z]+\s+){1,5}(?:Street|Avenue|Boulevard|Road|Lane|Drive|Way|Court|Place|Circle|Parkway|Terrace)',
            0.85
        ),
        # Abbreviated: 123 Main St, 456 Oak Ave
        Pattern(
            "STREET_ABBR",
            r'\d{1,6}\s+(?:[A-Z][a-z]+\s+){1,5}(?:St|Ave|Blvd|Rd|Ln|Dr|Ct|Pl|Cir|Pkwy|Ter)\.?',
            0.85
        ),
        # PO Box
        Pattern("PO_BOX", r'P\.?O\.?\s*Box\s+\d+', 0.9),
        # ZIP codes (5 or 9 digit)
        Pattern("ZIP_CODE", r'\b\d{5}(?:\-\d{4})?\b', 0.7),
        # City, State ZIP format
        Pattern("CITY_STATE_ZIP", r'[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?,\s*[A-Z]{2}\s+\d{5}', 0.85),
    ]
    
    return PatternRecognizer(
        supported_entity="ADDRESS",
        name="enhanced_address_recognizer",
        patterns=patterns,
        context=["address", "street", "city", "located", "from", "to", "ship", "bill"]
    )


def create_card_last4_recognizer() -> PatternRecognizer:
    """
    Recognizer for credit card last 4 digits in common formats.
    Catches patterns like "Mastercard - 4242", "Visa ****1234", etc.
    """
    patterns = [
        # Card type followed by last 4: Mastercard - 4242
        Pattern(
            "CARD_TYPE_LAST4",
            r'(?:Mastercard|Visa|American\s*Express|Amex|Discover|Card)[\s\-]+\d{4}',
            0.9
        ),
        # Masked format: **** **** **** 1234
        Pattern("CARD_MASKED", r'\*{4}\s?\*{4}\s?\*{4}\s?\d{4}', 0.95),
        # x's format: xxxx xxxx xxxx 1234
        Pattern("CARD_X_FORMAT", r'x{4}\s?x{4}\s?x{4}\s?\d{4}', 0.95),
        # Ending in: ending in 1234
        Pattern("CARD_ENDING", r'(?:ending\s+in|last\s+\d+\s+digits?)\s*:?\s*\d{4}', 0.85),
    ]
    
    return PatternRecognizer(
        supported_entity="CREDIT_CARD_LAST4",
        name="card_last4_recognizer",
        patterns=patterns,
        context=["payment", "card", "credit", "debit", "charged", "paid"]
    )


def create_receipt_number_recognizer() -> PatternRecognizer:
    """
    Recognizer for receipt/invoice/confirmation numbers.
    These often contain sensitive tracking information.
    """
    patterns = [
        # Invoice format: 1234A567-0025
        Pattern("INVOICE_ALPHA_NUM", r'\d{4}[A-Z]\d{3}\-\d{4}', 0.8),
        # Receipt number: 1234-5678
        Pattern("RECEIPT_DASH", r'(?:receipt|confirmation|invoice|order)[\s#:]*\d{4}\-\d{4}', 0.85),
        # Simple numeric: 12345678 near "receipt"/"invoice"
        Pattern("RECEIPT_SIMPLE", r'(?:receipt|confirmation|invoice|order)[\s#:]*\d{6,12}', 0.75),
        # Alphanumeric codes: ABC123DEF456
        Pattern("ALPHA_NUM_CODE", r'\b[A-Z0-9]{8,16}\b', 0.6),
    ]
    
    return PatternRecognizer(
        supported_entity="RECEIPT_NUMBER",
        name="receipt_number_recognizer",
        patterns=patterns,
        context=["receipt", "invoice", "confirmation", "order", "number", "transaction"]
    )


def create_name_context_recognizer() -> PatternRecognizer:
    """
    Context-aware name recognizer that looks for capitalized names
    near common context keywords like "Bill to:", "From:", "Name:".
    """
    patterns = [
        # Name after "Bill to:", "To:", "From:", "Name:", "Attention:"
        Pattern(
            "NAME_AFTER_LABEL",
            r'(?:Bill\s+to|To|From|Name|Attention|Contact|Customer|Client)\s*:?\s*([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,3})',
            0.8
        ),
    ]
    
    return PatternRecognizer(
        supported_entity="PERSON",
        name="context_name_recognizer",
        patterns=patterns,
        context=["bill", "to", "from", "name", "customer", "client", "attention", "contact"]
    )


def create_date_recognizer() -> PatternRecognizer:
    """
    Date recognizer for dates that may be considered sensitive.
    Useful for birth dates, transaction dates, etc.
    """
    patterns = [
        # MM/DD/YYYY
        Pattern("DATE_SLASH", r'\b\d{1,2}/\d{1,2}/\d{4}\b', 0.7),
        # Month DD, YYYY (November 4, 2025)
        Pattern("DATE_WRITTEN", r'\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4}\b', 0.75),
        # YYYY-MM-DD
        Pattern("DATE_ISO", r'\b\d{4}\-\d{2}\-\d{2}\b', 0.7),
    ]
    
    return PatternRecognizer(
        supported_entity="DATE",
        name="date_recognizer",
        patterns=patterns,
        context=["birth", "dob", "date", "born", "expires", "expiration"]
    )


def create_ein_recognizer() -> PatternRecognizer:
    """
    Employer Identification Number (EIN/Tax ID) recognizer.
    Format: XX-XXXXXXX (e.g., 87-4436547)
    """
    patterns = [
        # EIN format with context: US EIN 87-4436547
        Pattern("EIN_WITH_LABEL", r'(?:US\s+)?EIN[\s:]+\d{2}\-\d{7}', 0.95),
        # EIN format standalone: 87-4436547
        Pattern("EIN_STANDALONE", r'\b\d{2}\-\d{7}\b', 0.8),
        # Tax ID variations
        Pattern("TAX_ID", r'(?:Tax\s+ID|TIN)[\s:]+\d{2}\-\d{7}', 0.95),
    ]
    
    return PatternRecognizer(
        supported_entity="US_EIN",
        name="ein_recognizer",
        patterns=patterns,
        context=["ein", "tax", "employer", "identification", "federal"]
    )


def create_ssn_recognizer() -> PatternRecognizer:
    """
    Recognizer for SSN-style values, including common dummy/test values.
    Presidio's built-in US_SSN recognizer intentionally invalidates several
    placeholder values such as 123-45-6789. For privacy protection, we still
    want those obvious SSN-like strings redacted when they appear in prompts.
    """
    patterns = [
        Pattern("SSN_DASHED", r"\b\d{3}[- ]\d{2}[- ]\d{4}\b", 0.9),
        Pattern("SSN_DOTTED", r"\b\d{3}\.\d{2}\.\d{4}\b", 0.9),
        Pattern("SSN_CONTIGUOUS", r"\b\d{9}\b", 0.5),
    ]

    return PatternRecognizer(
        supported_entity="US_SSN",
        name="fallback_ssn_recognizer",
        patterns=patterns,
        context=["ssn", "social", "security"],
    )


def get_custom_recognizers() -> List[PatternRecognizer]:
    """
    Returns all custom recognizers for aggressive PII detection.
    Add these to Presidio's AnalyzerEngine registry for enhanced detection.
    """
    return [
        create_phone_recognizer(),
        create_address_recognizer(),
        create_card_last4_recognizer(),
        create_receipt_number_recognizer(),
        create_name_context_recognizer(),
        create_date_recognizer(),
        create_ein_recognizer(),
        create_ssn_recognizer(),
    ]


def add_custom_recognizers_to_analyzer(analyzer) -> None:
    """
    Add all custom recognizers to an existing AnalyzerEngine.
    Modifies the analyzer in-place.
    """
    custom_recognizers = get_custom_recognizers()
    for recognizer in custom_recognizers:
        analyzer.registry.add_recognizer(recognizer)


def get_aggressive_entities() -> List[str]:
    """
    Returns comprehensive entity list for aggressive PII detection.
    Includes all standard Presidio entities plus custom ones.
    """
    return [
        # Standard Presidio entities
        "EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "US_SSN",
        "IBAN_CODE", "IP_ADDRESS", "MEDICAL_LICENSE",
        "US_BANK_NUMBER", "US_DRIVER_LICENSE", "US_ITIN", "US_PASSPORT",
        "UK_NHS", "UK_NINO", "NRP", "PERSON", "URL",
        "CRYPTO", "DATE_TIME",  # Added for consistency with text redaction
        # Custom entities from our recognizers
        "ADDRESS", "CREDIT_CARD_LAST4", "US_EIN",
        "LOCATION", "RECEIPT_NUMBER", "DATE"  # Re-added per request
    ]
