# Text PII Redaction with Microsoft Presidio

## Overview

This system uses [Microsoft Presidio](https://microsoft.github.io/presidio/) to automatically detect and redact Personally Identifiable Information (PII) from text before sending prompts to AI models. This ensures sensitive information never leaves your infrastructure unprotected.

## 🔒 What Gets Redacted

### Financial Information
- **Email addresses**: `user@example.com` → `<EMAIL_ADDRESS_1>`
- **Credit cards**: `4532-1234-5678-9010` → `<CREDIT_CARD_1>`
- **IBAN codes**: `GB82 WEST 1234 5698 7654 32` → `<IBAN_CODE_1>`
- **US bank accounts**: `123456789012` → `<US_BANK_NUMBER_1>`

### Personal Identifiers
- **Phone numbers**: `(555) 123-4567` → `<PHONE_NUMBER_1>`
- **US Social Security Numbers**: `123-45-6789` → `<US_SSN_1>`
- **US ITIN**: `9XX-XX-XXXX` → `<US_ITIN_1>`
- **US Passports**: `123456789` → `<US_PASSPORT_1>`

### Government IDs
- **US Driver Licenses**: State-specific formats → `<US_DRIVER_LICENSE_1>`
- **Medical Licenses**: `MD-123456` → `<MEDICAL_LICENSE_1>`
- **UK NHS Numbers**: `XXX XXX XXXX` → `<UK_NHS_1>`
- **UK National Insurance**: `AB 12 34 56 C` → `<UK_NINO_1>`

### Other Sensitive Data
- **IP Addresses**: `192.168.1.100` → `<IP_ADDRESS_1>`
- **Locations**: `New York` → `<LOCATION_1>`
- **Nationality/Religion/Politics**: Group identifiers → `<NRP_1>`

**Total: 14+ entity types detected by default**

## 🎯 How It Works

### 1. Detection Phase

```python
from ai_functions import anonymize_prompt

text = "Contact John at john@example.com or call (555) 123-4567"

result = anonymize_prompt(text)
# result = {
#     "clean_prompt": "Contact John at <EMAIL_ADDRESS_1> or call <PHONE_NUMBER_1>",
#     "pii_parameters": {
#         "<EMAIL_ADDRESS_1>": "john@example.com",
#         "<PHONE_NUMBER_1>": "(555) 123-4567"
#     }
# }
```

**Process:**
1. Text is analyzed by Presidio's `AnalyzerEngine`
2. PII entities are detected using NLP + regex patterns
3. Each unique PII value gets a placeholder (e.g., `<EMAIL_ADDRESS_1>`)
4. Same values get same placeholder for consistency
5. Original values are stored for potential de-anonymization

### 2. Anonymization Strategy

**Placeholder Format**: `<ENTITY_TYPE_COUNT>`

**Examples:**
- First email: `<EMAIL_ADDRESS_1>`
- Second email: `<EMAIL_ADDRESS_2>`
- Same email again: `<EMAIL_ADDRESS_1>` (reused)

**Benefits:**
- AI models can still understand context
- Relationships between PII are preserved
- Original data never sent to third-party AI

### 3. Integration Points

The system automatically redacts text at these points:

```python
# In app.py - /prompt endpoint
result = anonymize_prompt(user_prompt)
clean_prompt = result["clean_prompt"]  # Sent to AI
pii_parameters = result["pii_parameters"]  # Stored for reversal

# AI response can be de-anonymized if needed
ai_response = "Contact us at <EMAIL_ADDRESS_1>"
original = multireplace(ai_response, pii_parameters)
# Result: "Contact us at john@example.com"
```

## ⚙️ Configuration

### Environment Variables

```bash
# Enable debug logging
export FLASK_DEBUG="1"

# Custom entity list (comma-separated, overrides defaults)
export PII_ENTITIES="EMAIL_ADDRESS,PHONE_NUMBER,CREDIT_CARD,US_SSN"

# Detection sensitivity (0.0 to 1.0)
# Lower = more sensitive (more detections, potential false positives)
# Higher = less sensitive (fewer false positives, may miss some PII)
export PII_SCORE_THRESHOLD="0.35"  # default
```

### Default Entity Configuration

Located in `ai_functions.py` (lines 52-108):

```python
entities=[
    "CREDIT_CARD",
    "CRYPTO",
    "EMAIL_ADDRESS",
    "IBAN_CODE",
    "IP_ADDRESS",
    "NRP",
    "LOCATION",
    "PHONE_NUMBER",
    "MEDICAL_LICENSE",
    "US_BANK_NUMBER",
    "US_DRIVER_LICENSE",
    "US_ITIN",
    "US_PASSPORT",
    "US_SSN",
    "UK_NHS",
    "UK_NINO",
]
```

### Adding Custom Entities

To add more entity types:

```bash
# Add PERSON and DATE_TIME to defaults
export PII_ENTITIES="EMAIL_ADDRESS,PHONE_NUMBER,CREDIT_CARD,US_SSN,PERSON,DATE_TIME"
```

**Available additional entities:**
- `PERSON` - Full names
- `DATE_TIME` - Dates and times
- `URL` - Web addresses
- `AU_ABN`, `AU_ACN`, `AU_TFN`, `AU_MEDICARE` - Australian
- `IN_PAN`, `IN_AADHAAR` - Indian
- `SG_NRIC_FIN`, `SG_UEN` - Singapore
- `ES_NIF`, `ES_NIE` - Spanish
- `IT_FISCAL_CODE`, `IT_DRIVER_LICENSE` - Italian

See [Presidio documentation](https://microsoft.github.io/presidio/supported_entities/) for full list.

## 📋 Examples

### Example 1: Basic Email and Phone

**Input:**
```
Please contact me at john.doe@company.com or call (555) 867-5309
```

**Output:**
```
Please contact me at <EMAIL_ADDRESS_1> or call <PHONE_NUMBER_1>
```

**Mapping:**
```python
{
    "<EMAIL_ADDRESS_1>": "john.doe@company.com",
    "<PHONE_NUMBER_1>": "(555) 867-5309"
}
```

---

### Example 2: Multiple Same Values

**Input:**
```
Email john@example.com for details. Backup contact: john@example.com
```

**Output:**
```
Email <EMAIL_ADDRESS_1> for details. Backup contact: <EMAIL_ADDRESS_1>
```

**Note:** Same email gets same placeholder (consistency)

---

### Example 3: Financial Data

**Input:**
```
Pay with card 4532-1234-5678-9010 or wire to account GB82 WEST 1234 5698 7654 32
```

**Output:**
```
Pay with card <CREDIT_CARD_1> or wire to account <IBAN_CODE_1>
```

---

### Example 4: Government IDs

**Input:**
```
My SSN is 123-45-6789 and driver license is DL-987654321
```

**Output:**
```
My SSN is <US_SSN_1> and driver license is <US_DRIVER_LICENSE_1>
```

---

### Example 5: Complex Mixed PII

**Input:**
```
Patient John Smith (SSN: 123-45-6789) can be reached at john@email.com
or (555) 123-4567. Billing account: 987654321012. Located in New York.
```

**Output (without PERSON enabled):**
```
Patient John Smith (SSN: <US_SSN_1>) can be reached at <EMAIL_ADDRESS_1>
or <PHONE_NUMBER_1>. Billing account: <US_BANK_NUMBER_1>. Located in <LOCATION_1>.
```

**Output (with PERSON enabled):**
```
Patient <PERSON_1> (SSN: <US_SSN_1>) can be reached at <EMAIL_ADDRESS_1>
or <PHONE_NUMBER_1>. Billing account: <US_BANK_NUMBER_1>. Located in <LOCATION_1>.
```

## 🔧 Advanced Usage

### Programmatic Access

```python
from ai_functions import anonymize_prompt
from utils import multireplace

# Anonymize
text = "Email me at secret@company.com"
result = anonymize_prompt(text)

clean_text = result["clean_prompt"]
# "Email me at <EMAIL_ADDRESS_1>"

mapping = result["pii_parameters"]
# {"<EMAIL_ADDRESS_1>": "secret@company.com"}

# Later, de-anonymize if needed
ai_response = "I sent a message to <EMAIL_ADDRESS_1>"
restored = multireplace(ai_response, mapping)
# "I sent a message to secret@company.com"
```

### Custom Score Threshold

```python
from presidio_analyzer import AnalyzerEngine

analyzer = AnalyzerEngine()
results = analyzer.analyze(
    text="Contact: john@example.com",
    entities=["EMAIL_ADDRESS"],
    score_threshold=0.8,  # Higher = stricter
    language="en"
)
```

### JSON String Anonymization

For anonymizing PII in JSON/structured data:

```python
from utils import anonymize_json_strings

data = {
    "user": {
        "email": "john@example.com",
        "phone": "(555) 123-4567",
        "metadata": {
            "ssn": "123-45-6789"
        }
    }
}

# Recursively anonymize all string values
clean_data = anonymize_json_strings(data)
# {
#     "user": {
#         "email": "[EMAIL]",
#         "phone": "****-4567",  # Masked
#         "metadata": {
#             "ssn": "[PII]"
#         }
#     }
# }
```

## 🐛 Debugging

### Enable Debug Logging

```bash
export FLASK_DEBUG="1"
python run_local.py
```

**Debug output includes:**
- Detection counts per entity type
- Processing time
- Placeholder mappings
- Confidence scores

**Example output:**
```
[DEBUG] privacy_step {
    "step": "anonymize_prompt_complete",
    "elapsed_ms": 234,
    "detected": {
        "EMAIL_ADDRESS": 2,
        "PHONE_NUMBER": 1,
        "US_SSN": 1
    },
    "placeholders_created": 4
}
```

### Testing Detection

```python
from presidio_analyzer import AnalyzerEngine

analyzer = AnalyzerEngine()
text = "My email is test@example.com"

results = analyzer.analyze(text=text, language="en")

for result in results:
    print(f"Found {result.entity_type} at position {result.start}-{result.end}")
    print(f"Confidence: {result.score}")
    print(f"Text: {text[result.start:result.end]}")
```

### Common Issues

**Issue: PII not detected**
- ✅ Check entity is in enabled list
- ✅ Lower `PII_SCORE_THRESHOLD`
- ✅ Verify text format matches expected patterns
- ✅ Check language is set to "en"

**Issue: False positives**
- ✅ Raise `PII_SCORE_THRESHOLD`
- ✅ Remove overly broad entities (e.g., `DATE_TIME`)
- ✅ Use custom recognizers for specific patterns

**Issue: Performance slow**
- ✅ Reduce number of enabled entities
- ✅ Increase score threshold
- ✅ Cache AnalyzerEngine instance (already done in code)

## 📊 Performance

**Typical performance:**
- Short text (< 100 words): ~50-100ms
- Medium text (100-500 words): ~100-300ms
- Long text (500+ words): ~300-1000ms

**Optimizations applied:**
- ✅ Singleton `AnalyzerEngine` instance (reused across requests)
- ✅ SpaCy NLP model cached in memory
- ✅ Regex patterns compiled once
- ✅ Entity type filtering (only check enabled types)

## 🔒 Security Considerations

### What's Protected
- ✅ PII never sent to third-party AI models
- ✅ Placeholders preserve context without exposing data
- ✅ Mappings stored securely server-side
- ✅ De-anonymization only when explicitly needed

### What's NOT Protected
- ❌ PII in images (see `IMAGE_PII_REDACTION_README.md`)
- ❌ PII in file attachments (PDFs handled separately)
- ❌ Encrypted or encoded PII (must be plain text)

### Best Practices
1. **Always use HTTPS** - Protect data in transit
2. **Audit logs** - Monitor what PII is being detected
3. **Regular reviews** - Verify entity list matches your needs
4. **Test with real data** - Validate detection accuracy
5. **Limit de-anonymization** - Only when absolutely necessary

## 📚 Additional Resources

### Presidio Documentation
- [Official Documentation](https://microsoft.github.io/presidio/)
- [Supported Entities](https://microsoft.github.io/presidio/supported_entities/)
- [Custom Recognizers](https://microsoft.github.io/presidio/analyzer/adding_recognizers/)
- [Anonymizers](https://microsoft.github.io/presidio/anonymizer/)

### Related Files
- `ai_functions.py` - Core anonymization logic (lines 38-158)
- `utils.py` - Helper functions for JSON anonymization (lines 255-388)
- `IMAGE_PII_REDACTION_README.md` - Image PII redaction guide

### SpaCy NLP Model
- Current model: `en_core_web_lg`
- Install: `python -m spacy download en_core_web_lg`
- [SpaCy Models](https://spacy.io/models/en)

## 🆘 Support

### Common Questions

**Q: Can I disable text PII redaction?**
A: Not recommended, but you can set an empty entity list:
```bash
export PII_ENTITIES=""
```

**Q: How do I add a custom entity pattern?**
A: Create a custom recognizer in Presidio - see [Custom Recognizers Guide](https://microsoft.github.io/presidio/analyzer/adding_recognizers/)

**Q: Does this work for languages other than English?**
A: Presidio supports multiple languages, but this implementation currently uses English (`en`). See [Presidio multi-language support](https://microsoft.github.io/presidio/analyzer/languages/).

**Q: What happens if de-anonymization fails?**
A: Placeholders remain in text (e.g., `<EMAIL_ADDRESS_1>`). Original values may be lost if mapping not stored.

**Q: Can I see what was redacted?**
A: Yes, with `FLASK_DEBUG=1` - check logs for detected entities and their counts.

---

## 🎯 Quick Reference

| Entity Type | Example | Placeholder |
|------------|---------|-------------|
| EMAIL_ADDRESS | john@example.com | `<EMAIL_ADDRESS_1>` |
| PHONE_NUMBER | (555) 123-4567 | `<PHONE_NUMBER_1>` |
| CREDIT_CARD | 4532-1234-5678-9010 | `<CREDIT_CARD_1>` |
| US_SSN | 123-45-6789 | `<US_SSN_1>` |
| IP_ADDRESS | 192.168.1.100 | `<IP_ADDRESS_1>` |
| LOCATION | New York | `<LOCATION_1>` |
| IBAN_CODE | GB82 WEST 1234 | `<IBAN_CODE_1>` |
| US_PASSPORT | 123456789 | `<US_PASSPORT_1>` |

---

**Last Updated**: Based on implementation in `ai_functions.py` (lines 38-158)  
**Version**: Presidio Analyzer 2.2.359, Presidio Anonymizer 2.2.359

