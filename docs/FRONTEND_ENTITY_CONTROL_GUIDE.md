# Frontend Entity Control Guide

## Overview

The frontend can **control which PII entities** are redacted by passing a `piiEntities` array in the `/prompt` request. This allows granular control over redaction behavior.

**Default**: All 24+ entities are enabled and redacted across text, images, and PDFs.

---

## Quick Start

### Default Behavior (Redact Everything)

```typescript
// No piiEntities parameter = ALL entities redacted
const payload = {
  userId: "user_123",
  chatId: "chat_456",
  modelId: "gpt-4-vision",
  message: {
    content: "Analyze this document",
    // ... other fields
  },
  images: [{ url: "data:image/png;base64,..." }]
  // All 24+ PII types automatically redacted
};
```

### Custom Entity Selection

```typescript
// Only redact specific entities
const payload = {
  userId: "user_123",
  chatId: "chat_456",
  modelId: "gpt-4-vision",
  message: {
    content: "Analyze this document",
    // ... other fields
  },
  images: [{ url: "data:image/png;base64,..." }],
  
  // Specify which entities to redact
  piiEntities: [
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "PERSON",
    "CREDIT_CARD",
    "US_SSN"
  ]
  // Only these 5 types will be redacted
  // Everything else (addresses, dates, etc.) will be visible
};
```

---

## Complete Entity List (24+ Types)

### Unified List (All Formats)

All three redaction types (text, image, PDF) now use the **same comprehensive entity list** by default:

```typescript
// All available PII entity types
const ALL_ENTITIES = [
  // Financial
  "CREDIT_CARD",           // Credit card numbers
  "CREDIT_CARD_LAST4",     // Last 4 digits (custom)
  "CRYPTO",                // Cryptocurrency wallets
  "IBAN_CODE",             // International bank accounts
  "US_BANK_NUMBER",        // US bank accounts
  
  // Personal Identifiers
  "EMAIL_ADDRESS",         // Email addresses
  "PHONE_NUMBER",          // Phone numbers (all formats)
  "PERSON",                // Personal names
  "US_SSN",                // Social Security Numbers
  "US_EIN",                // Employer ID Numbers (custom)
  "US_PASSPORT",           // US passports
  "US_DRIVER_LICENSE",     // Driver licenses
  "US_ITIN",               // Taxpayer IDs
  "MEDICAL_LICENSE",       // Medical licenses
  
  // Location & Time
  "LOCATION",              // Cities, states, countries
  "ADDRESS",               // Street addresses (custom)
  "DATE_TIME",             // Dates and times
  "DATE",                  // Date patterns (custom)
  
  // UK Identifiers
  "UK_NHS",                // UK health numbers
  "UK_NINO",               // UK insurance numbers
  
  // Other
  "IP_ADDRESS",            // IP addresses
  "URL",                   // Website URLs
  "NRP",                   // Nationality/religion/politics
  "RECEIPT_NUMBER"         // Invoice numbers (custom)
];
```

**Total**: 24 entity types (all enabled by default)

---

## Frontend API Usage

### Request Parameter

```typescript
interface PromptRequest {
  userId: string;
  chatId: string;
  modelId: string;
  message: Message;
  images?: ImageInput[];
  attachments?: PDFAttachment[];
  
  // Optional: Control which PII entities to redact
  piiEntities?: string[];  // Array of entity type strings
  
  // Optional: Skip redaction entirely (not recommended)
  skipPiiRedaction?: boolean | {
    text?: boolean;
    image?: boolean;
    pdf?: boolean;
  };
}
```

---

## Usage Examples

### Example 1: Redact Only Critical PII

Keep dates, locations, and receipt numbers visible:

```typescript
const payload = {
  userId: "user_123",
  chatId: "chat_456",
  modelId: "gpt-4-vision",
  message: {
    id: "msg_789",
    content: "What's the total amount on this invoice?",
    role: "user",
    createdAt: Date.now()
  },
  attachments: [{
    type: "application/pdf",
    base64: pdfBase64,
    name: "invoice.pdf"
  }],
  
  // Only redact truly sensitive PII
  piiEntities: [
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "PERSON",
    "CREDIT_CARD",
    "US_SSN",
    "ADDRESS"  // Street addresses
  ]
  // Dates, invoice numbers, locations will be visible
};
```

### Example 2: Redact Financial Info Only

Useful for business document analysis where names are acceptable:

```typescript
const payload = {
  // ... other fields
  piiEntities: [
    "CREDIT_CARD",
    "CREDIT_CARD_LAST4",
    "US_BANK_NUMBER",
    "IBAN_CODE",
    "US_SSN",
    "CRYPTO"
  ]
  // Names, emails, addresses will be visible
};
```

### Example 3: Maximum Privacy (All Entities)

Default behavior - redact everything:

```typescript
const payload = {
  // ... other fields
  piiEntities: [
    "EMAIL_ADDRESS", "PHONE_NUMBER", "PERSON", "CREDIT_CARD",
    "US_SSN", "US_EIN", "IBAN_CODE", "IP_ADDRESS", "LOCATION",
    "MEDICAL_LICENSE", "US_BANK_NUMBER", "US_DRIVER_LICENSE",
    "US_ITIN", "US_PASSPORT", "UK_NHS", "UK_NINO", "NRP",
    "DATE_TIME", "URL", "CRYPTO", "ADDRESS", "CREDIT_CARD_LAST4",
    "RECEIPT_NUMBER", "DATE"
  ]
  // Or simply omit piiEntities - same result!
};
```

### Example 4: Redact Contacts Only

For marketing documents where you want to see business info:

```typescript
const payload = {
  // ... other fields
  piiEntities: [
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "PERSON",
    "ADDRESS"
  ]
  // Financial info, IDs, dates visible
};
```

### Example 5: Different Entities for Different Requests

```typescript
// Receipt analysis - keep dates and amounts
const receiptPayload = {
  // ... other fields
  piiEntities: ["EMAIL_ADDRESS", "PHONE_NUMBER", "PERSON", "ADDRESS", "CREDIT_CARD"]
};

// Medical document - redact everything
const medicalPayload = {
  // ... other fields
  piiEntities: null  // or omit entirely - uses all 24+ entities
};

// Business card - keep company info
const businessCardPayload = {
  // ... other fields
  piiEntities: ["EMAIL_ADDRESS", "PHONE_NUMBER", "PERSON"]
  // Company name, address, website visible
};
```

---

## Complete Usage Matrix

| Use Case | Entities to Include | Entities to Exclude |
|----------|-------------------|-------------------|
| **Receipt/Invoice** | EMAIL, PHONE, PERSON, ADDRESS, CREDIT_CARD | DATE_TIME, LOCATION, RECEIPT_NUMBER |
| **Medical Document** | ALL (default) | None |
| **Business Card** | EMAIL, PHONE, PERSON | ADDRESS, LOCATION, URL |
| **Financial Statement** | CREDIT_CARD, BANK_NUMBER, SSN, EIN | PERSON, EMAIL |
| **Government Form** | ALL (default) | None |
| **Marketing Material** | EMAIL, PHONE, PERSON, ADDRESS | LOCATION, URL, DATE_TIME |

---

## Entity Descriptions

### Financial Entities

| Entity | What It Detects | Example |
|--------|----------------|---------|
| `CREDIT_CARD` | Full card numbers (12-19 digits) | 4532-1234-5678-9010 |
| `CREDIT_CARD_LAST4` | Last 4 + card type | Mastercard - 4242 |
| `CRYPTO` | Bitcoin addresses | 1A1zP1eP5QGefi2DMPTfTL |
| `IBAN_CODE` | International bank accounts | GB82 WEST 1234 5698 |
| `US_BANK_NUMBER` | US bank accounts (8-17 digits) | 123456789012 |

### Personal Identifiers

| Entity | What It Detects | Example |
|--------|----------------|---------|
| `EMAIL_ADDRESS` | Email addresses | john@example.com |
| `PHONE_NUMBER` | Phone numbers (all formats) | +1-555-123-4567, (555) 123-4567 |
| `PERSON` | Personal names | John Doe, Jane Smith |
| `US_SSN` | Social Security Numbers | 123-45-6789 |
| `US_EIN` | Employer ID Numbers | 87-4436547 |
| `US_PASSPORT` | US passport numbers | 123456789 |
| `US_DRIVER_LICENSE` | Driver licenses | State-specific formats |
| `US_ITIN` | Taxpayer IDs | 9XX-XX-XXXX |
| `MEDICAL_LICENSE` | Medical licenses | MD-123456 |

### Location & Time

| Entity | What It Detects | Example |
|--------|----------------|---------|
| `LOCATION` | Cities, states, countries | New York, California, USA |
| `ADDRESS` | Street addresses | 123 Main Street, PO Box 456 |
| `DATE_TIME` | Dates and times | 2025-11-04, November 4 |
| `DATE` | Date patterns | 11/04/2025, Nov 4 |

### UK Identifiers

| Entity | What It Detects | Example |
|--------|----------------|---------|
| `UK_NHS` | NHS numbers | XXX XXX XXXX |
| `UK_NINO` | National Insurance | AB 12 34 56 C |

### Other

| Entity | What It Detects | Example |
|--------|----------------|---------|
| `IP_ADDRESS` | IPv4/IPv6 addresses | 192.168.1.1, ::1 |
| `URL` | Website URLs | https://example.com |
| `NRP` | Nationality/religion/politics | Jewish, Republican |
| `RECEIPT_NUMBER` | Invoice/order numbers | INV-12345, Order #ABC123 |

---

## Common Presets

### Preset 1: Critical PII Only

```typescript
const criticalPII = [
  "EMAIL_ADDRESS",
  "PHONE_NUMBER",
  "PERSON",
  "CREDIT_CARD",
  "US_SSN",
  "US_PASSPORT",
  "US_DRIVER_LICENSE"
];
```

### Preset 2: Financial PII Only

```typescript
const financialPII = [
  "CREDIT_CARD",
  "CREDIT_CARD_LAST4",
  "US_BANK_NUMBER",
  "IBAN_CODE",
  "US_SSN",
  "US_EIN",
  "CRYPTO"
];
```

### Preset 3: Contact Info Only

```typescript
const contactPII = [
  "EMAIL_ADDRESS",
  "PHONE_NUMBER",
  "PERSON",
  "ADDRESS",
  "LOCATION"
];
```

### Preset 4: Everything (Maximum Privacy)

```typescript
// Simply omit piiEntities or set to null
const payload = {
  // ... other fields
  piiEntities: null  // Uses all 24+ entities
};
```

---

## React Component Example

### Configurable Redaction Component

```tsx
import React, { useState } from 'react';

interface EntityToggle {
  id: string;
  label: string;
  enabled: boolean;
}

export function ConfigurableRedactionUpload() {
  const [file, setFile] = useState<File | null>(null);
  const [entities, setEntities] = useState<EntityToggle[]>([
    { id: 'EMAIL_ADDRESS', label: 'Email Addresses', enabled: true },
    { id: 'PHONE_NUMBER', label: 'Phone Numbers', enabled: true },
    { id: 'PERSON', label: 'Names', enabled: true },
    { id: 'ADDRESS', label: 'Street Addresses', enabled: true },
    { id: 'CREDIT_CARD', label: 'Credit Cards', enabled: true },
    { id: 'US_SSN', label: 'Social Security Numbers', enabled: true },
    { id: 'US_EIN', label: 'Tax IDs / EINs', enabled: true },
    { id: 'LOCATION', label: 'Cities/States', enabled: false },
    { id: 'DATE_TIME', label: 'Dates', enabled: false },
    { id: 'RECEIPT_NUMBER', label: 'Invoice Numbers', enabled: false },
    { id: 'IP_ADDRESS', label: 'IP Addresses', enabled: false },
    { id: 'URL', label: 'URLs', enabled: false }
  ]);

  const toggleEntity = (id: string) => {
    setEntities(prev => prev.map(e =>
      e.id === id ? { ...e, enabled: !e.enabled } : e
    ));
  };

  const sendWithCustomRedaction = async () => {
    if (!file) return;

    // Convert file to base64
    const base64 = await fileToBase64(file);

    // Get enabled entities
    const enabledEntities = entities
      .filter(e => e.enabled)
      .map(e => e.id);

    const payload = {
      userId: "user_123",
      chatId: "chat_456",
      modelId: "gpt-4-vision",
      message: {
        id: `msg_${Date.now()}`,
        content: "Analyze this document",
        role: "user",
        createdAt: Date.now()
      },
      attachments: [{
        type: "application/pdf",
        base64: base64,
        name: file.name
      }],
      
      // Pass custom entity list to server
      piiEntities: enabledEntities.length > 0 ? enabledEntities : null
    };

    const response = await fetch('/prompt', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });

    // Handle response...
  };

  return (
    <div>
      <h2>Upload with Custom Redaction</h2>
      
      <input
        type="file"
        accept="image/*,application/pdf"
        onChange={(e) => setFile(e.target.files?.[0] || null)}
      />

      <h3>PII Redaction Settings</h3>
      <p>Select which types of information to redact:</p>
      
      <div className="entity-toggles">
        {entities.map(entity => (
          <label key={entity.id} style={{ display: 'block', margin: '5px 0' }}>
            <input
              type="checkbox"
              checked={entity.enabled}
              onChange={() => toggleEntity(entity.id)}
            />
            {' '}{entity.label}
          </label>
        ))}
      </div>

      <button onClick={sendWithCustomRedaction} disabled={!file}>
        Send with Custom Redaction
      </button>

      <div style={{ marginTop: 20, fontSize: 12, color: '#666' }}>
        Will redact: {entities.filter(e => e.enabled).map(e => e.label).join(', ')}
      </div>
    </div>
  );
}

async function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = () => {
      const base64 = (reader.result as string).split(',')[1];
      resolve(base64);
    };
    reader.readAsDataURL(file);
  });
}
```

---

## Use Cases

### Scenario 1: Receipt Analysis

**Goal**: See invoice numbers and dates, but hide personal info

```typescript
const payload = {
  // ... other fields
  piiEntities: [
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "PERSON",
    "ADDRESS",
    "CREDIT_CARD",
    "US_SSN"
  ]
  // DATE_TIME, RECEIPT_NUMBER, LOCATION excluded = visible to AI
};

// AI can see: Invoice #12345, $100, November 4, 2025, New York
// AI cannot see: John Doe, john@example.com, 555-1234, 123 Main St
```

### Scenario 2: Business Card Scanning

**Goal**: Hide contact info but show company/title

```typescript
const payload = {
  // ... other fields
  piiEntities: [
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "PERSON",
    "ADDRESS"
  ]
  // LOCATION, URL excluded = company location/website visible
};

// AI can see: Acme Corp, New York, acme.com
// AI cannot see: John Doe, john@acme.com, 555-1234, 123 Office Blvd
```

### Scenario 3: Medical Form

**Goal**: Maximum privacy, redact everything

```typescript
const payload = {
  // ... other fields
  piiEntities: null  // or omit entirely
  // Uses all 24+ entities - maximum protection
};

// AI sees minimal information, all PII heavily redacted
```

### Scenario 4: Data Analysis Dashboard

**Goal**: See locations and dates for analytics, hide individuals

```typescript
const payload = {
  // ... other fields
  piiEntities: [
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "PERSON",
    "CREDIT_CARD",
    "US_SSN",
    "US_PASSPORT",
    "US_DRIVER_LICENSE",
    "MEDICAL_LICENSE",
    "ADDRESS"  // Street addresses
  ]
  // LOCATION, DATE_TIME excluded = city names and dates visible for analytics
};

// AI can analyze: "New York had 50 transactions on November 4"
// AI cannot see: Individual names, emails, phone numbers
```

---

## UI Presets for Users

### Recommended Preset Buttons

```tsx
const PRESETS = {
  maximum: {
    name: "Maximum Privacy",
    description: "Redact all PII types (most secure)",
    entities: null  // Uses all
  },
  critical: {
    name: "Critical PII Only",
    description: "Names, emails, phones, addresses, financial",
    entities: [
      "EMAIL_ADDRESS", "PHONE_NUMBER", "PERSON", "ADDRESS",
      "CREDIT_CARD", "US_SSN", "US_BANK_NUMBER", "US_PASSPORT"
    ]
  },
  financial: {
    name: "Financial Only",
    description: "Credit cards, bank accounts, SSN",
    entities: [
      "CREDIT_CARD", "CREDIT_CARD_LAST4", "US_BANK_NUMBER",
      "IBAN_CODE", "US_SSN", "CRYPTO"
    ]
  },
  contact: {
    name: "Contact Info Only",
    description: "Emails, phones, names, addresses",
    entities: [
      "EMAIL_ADDRESS", "PHONE_NUMBER", "PERSON", "ADDRESS"
    ]
  },
  minimal: {
    name: "Minimal (Compliance)",
    description: "Only legally required (SSN, cards, medical)",
    entities: [
      "US_SSN", "CREDIT_CARD", "MEDICAL_LICENSE",
      "US_PASSPORT", "US_DRIVER_LICENSE"
    ]
  }
};

function PresetButtons({ onSelect }: { onSelect: (entities: string[] | null) => void }) {
  return (
    <div>
      <h3>Redaction Presets</h3>
      {Object.entries(PRESETS).map(([key, preset]) => (
        <button
          key={key}
          onClick={() => onSelect(preset.entities)}
          style={{ margin: 5, padding: 10 }}
        >
          <strong>{preset.name}</strong>
          <div style={{ fontSize: 11 }}>{preset.description}</div>
        </button>
      ))}
    </div>
  );
}
```

---

## Important Notes

### 1. All Formats Use Same Entities

**Before**: Text, Image, and PDF had different entity lists  
**Now**: All three use the same unified comprehensive list

This means:
- ✅ Consistent behavior across formats
- ✅ Frontend has full control with one parameter
- ✅ Same `piiEntities` array works for text, images, AND PDFs

### 2. Default is Maximum Protection

If `piiEntities` is omitted or `null`:
- ✅ ALL 24+ entity types are redacted
- ✅ Maximum privacy by default
- ✅ Opt-in to show less sensitive data

### 3. Case-Insensitive

Entity names are case-insensitive:

```typescript
// These are equivalent:
piiEntities: ["EMAIL_ADDRESS", "PHONE_NUMBER"]
piiEntities: ["email_address", "phone_number"]
piiEntities: ["Email_Address", "Phone_Number"]
```

### 4. Invalid Entities Ignored

If you pass an unknown entity type:

```typescript
piiEntities: ["EMAIL_ADDRESS", "INVALID_TYPE", "PHONE_NUMBER"]
// "INVALID_TYPE" is ignored, others work normally
```

### 5. Empty Array = No Redaction

```typescript
piiEntities: []  // Redacts nothing (not recommended!)
// Better to use skipPiiRedaction: true if you want this
```

---

## Testing Entity Control

### Verify Custom Entities Work

```typescript
// Test 1: Send with only EMAIL redaction
const test1 = {
  // ... other fields
  piiEntities: ["EMAIL_ADDRESS"]
};

// Expected: AI should NOT see emails
// Expected: AI SHOULD see phones, names, addresses (not redacted)

// Test 2: Send with only PHONE redaction  
const test2 = {
  // ... other fields
  piiEntities: ["PHONE_NUMBER"]
};

// Expected: AI should NOT see phones
// Expected: AI SHOULD see emails, names, addresses (not redacted)

// Test 3: Send with default (all)
const test3 = {
  // ... other fields
  piiEntities: null  // or omit
};

// Expected: AI should NOT see ANY PII
// Expected: AI should see amounts, generic labels only
```

---

## Best Practices

### 1. Start with Maximum Privacy

```typescript
// Default: redact everything
piiEntities: null

// Then selectively enable if needed
```

### 2. Document Your Choices

```typescript
const payload = {
  // ... other fields
  piiEntities: [
    "EMAIL_ADDRESS",  // Hide contact
    "PHONE_NUMBER",   // Hide contact
    "PERSON"          // Hide names
    // Allowing: LOCATION (for analytics), DATE_TIME (for timeline)
  ]
};
```

### 3. Test Your Configuration

Always test with known PII to verify redaction works as expected.

### 4. Consider User Preferences

```typescript
// Let users choose their privacy level
const userPrivacyLevel = getUserPreference(); // "maximum", "balanced", "minimal"

const payload = {
  // ... other fields
  piiEntities: PRESETS[userPrivacyLevel].entities
};
```

---

## Backward Compatibility

### Old Behavior (Still Works)

```typescript
// Omit piiEntities entirely - uses defaults
const payload = {
  userId: "user_123",
  chatId: "chat_456",
  modelId: "gpt-4-vision",
  message: { /* ... */ },
  images: [{ url: "..." }]
  // No piiEntities = all entities redacted (same as before)
};
```

### New Behavior (Enhanced Control)

```typescript
// Specify exactly which entities
const payload = {
  // ... same as above
  piiEntities: ["EMAIL_ADDRESS", "PHONE_NUMBER"]
  // Only these two types redacted
};
```

---

## Summary

### What Changed

✅ **Unified entity lists** - Text, Image, PDF now use same 24+ entities  
✅ **All enabled by default** - Maximum privacy out of the box  
✅ **Frontend control** - Pass `piiEntities` array to customize  
✅ **Consistent behavior** - Same parameter works for all formats  

### How to Use

```typescript
// Maximum privacy (default)
piiEntities: null

// Selective redaction
piiEntities: ["EMAIL_ADDRESS", "PHONE_NUMBER", "PERSON"]

// No redaction (not recommended)
piiEntities: []
```

### Testing

See [FRONTEND_PII_TESTING_GUIDE.md](./FRONTEND_PII_TESTING_GUIDE.md) for complete testing instructions.

---

## Related Documentation

- [Frontend Integration Guide](./FRONTEND_PII_REDACTION_INTEGRATION.md)
- [Server-Side Implementation](./SERVER_SIDE_PII_REDACTION.md)
- [Complete Entity Reference](./PII_ENTITIES_REFERENCE.md)
- [Frontend Testing Guide](./FRONTEND_PII_TESTING_GUIDE.md)

---

**The frontend now has full control over PII redaction with a simple `piiEntities` array parameter!**

