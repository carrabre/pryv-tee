# Frontend PII Redaction Integration Guide

## Overview

The server provides **flexible PII redaction control** for all content sent through the `/prompt` endpoint. You can:
- ✅ **Toggle redaction on/off** for text, PDFs, and images independently
- ✅ **Choose specific PII types** to redact (emails, SSNs, phones, etc.)
- ✅ **Use defaults** - automatic redaction of all PII types (24 entity types)

**Default Behavior**: If no parameters are provided, all PII is automatically redacted from text, images, and PDFs.

---

## PII Redaction Control

### Control Parameters

Two optional parameters give you fine-grained control over PII redaction:

#### 1. `skipPiiRedaction` - Toggle Redaction On/Off

Control whether to redact text, PDFs, and/or images:

```typescript
// Boolean format - skip ALL redaction
{
  skipPiiRedaction: true  // Skip text, PDF, and image redaction
}

// Object format - granular control
{
  skipPiiRedaction: {
    text: false,   // Redact text (default)
    pdf: true,     // Skip PDF redaction
    image: false   // Redact images (default)
  }
}
```

#### 2. `piiEntities` - Choose Specific PII Types

Specify exactly which PII entity types to redact:

```typescript
{
  piiEntities: ["EMAIL_ADDRESS", "PHONE_NUMBER", "US_SSN"]
  // Only these types will be redacted; others will pass through
}
```

**Default PII Entity Types** (24 enabled by default):

### Financial & Transaction (7)
- `CREDIT_CARD` - Credit card numbers
- `CREDIT_CARD_LAST4` - Masked/last-4 card patterns
- `US_BANK_NUMBER` - US bank account numbers
- `IBAN_CODE` - International bank account numbers
- `CRYPTO` - Cryptocurrency wallet addresses
- `RECEIPT_NUMBER` - Receipt/invoice/confirmation numbers
- `US_EIN` - US employer identification numbers

### Personal Identifiers (9)
- `EMAIL_ADDRESS` - Email addresses
- `PHONE_NUMBER` - Phone numbers (all formats)
- `US_SSN` - Social Security Numbers
- `US_ITIN` - Individual Taxpayer IDs
- `US_PASSPORT` - Passport numbers
- `US_DRIVER_LICENSE` - Driver licenses
- `UK_NHS` - UK NHS numbers
- `UK_NINO` - UK National Insurance
- `MEDICAL_LICENSE` - Medical licenses

### People, Location, Time (8)
- `PERSON` - Names
- `ADDRESS` - Street addresses / PO boxes
- `LOCATION` - Geographic locations
- `IP_ADDRESS` - IP addresses
- `URL` - Web URLs
- `DATE_TIME` - Date/time mentions
- `DATE` - Date-only mentions
- `NRP` - Nationality/religion/politics

**Additional Available Entities** (optional):

You can also request these via `piiEntities` even though they're not in the default list:

- **Common**: `PERSON`, `DATE_TIME`, `URL` (already included by default)
- **Spain**: `ES_NIF`, `ES_NIE`
- **Italy**: `IT_FISCAL_CODE`, `IT_DRIVER_LICENSE`, `IT_VAT_CODE`, `IT_PASSPORT`, `IT_IDENTITY_CARD`
- **Poland**: `PL_PESEL`
- **Singapore**: `SG_NRIC_FIN`, `SG_UEN`
- **Australia**: `AU_ABN`, `AU_ACN`, `AU_TFN`, `AU_MEDICARE`
- **India**: `IN_PAN`, `IN_AADHAAR`, `IN_VEHICLE_REGISTRATION`, `IN_VOTER`, `IN_PASSPORT`
- **Finland**: `FI_PERSONAL_IDENTITY_CODE`

**Total Available**: 39+ entity types you can use in `piiEntities` parameter.

See [FRONTEND_API_GUIDE.md](./api/FRONTEND_API_GUIDE.md) for complete details.

---

## PII Preview + Approval Workflow (recommended)

If the user needs to **verify exactly what is redacted before any upstream model call**, use the preview flow:

1. `POST /pii/preview` → server returns what will be sent upstream + a short-lived `draftId`
2. Frontend shows the preview and lets the user adjust `skipPiiRedaction`, `piiEntities`, and `piiConfig`
3. `POST /pii/approve` → server returns `approvalToken`
4. `POST /prompt` with `piiDraftId` + `piiApprovalToken` → server sends **exactly** the previewed payload

### Quick example (TypeScript)

```typescript
// 1) Preview
const preview = await fetch("/pii/preview", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({
    userId,
    chatId,
    modelId,
    message,
    piiEntities: ["EMAIL_ADDRESS", "PHONE_NUMBER"],
    piiConfig: {
      jsonMode: { enabled: true, scoreThreshold: 0.45 },
      image: { scoreThreshold: 0.55 },
      pdf: { scoreThreshold: 0.5, maxPages: 10 },
      preview: { includeRedactedMedia: false },
    },
  }),
}).then(r => r.json());

// 2) Approve
const approve = await fetch("/pii/approve", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ draftId: preview.draftId, clientDigest: preview.draftDigest }),
}).then(r => r.json());

// 3) Send (stream) using the approved draft
const streamResp = await fetch("/prompt", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({
    userId,
    chatId,
    modelId,
    message,
    piiDraftId: approve.draftId,
    piiApprovalToken: approve.approvalToken,
  }),
});
```

### Presidio strictness knobs (scoreThreshold)

These affect what Presidio considers “good enough” to redact:

- **JSON-mode text**: `piiConfig.jsonMode.scoreThreshold`
- **Images**: `piiConfig.image.scoreThreshold`
- **PDFs**: `piiConfig.pdf.scoreThreshold`

### Face redaction knobs (images)

You can control face blurring per request under `piiConfig.image.faces`:

- `piiConfig.image.faces.blur` (default `true`): toggle face blurring inside image redaction
- `piiConfig.image.faces.detectionStrength` (0–1): high-level detection sensitivity (higher = finds more faces, more false positives)
- `piiConfig.image.faces.blurStrength` (0–1): high-level blur intensity (higher = stronger anonymization)
- If either strength knob is provided, the backend **ignores** low-level tuning knobs (`scaleFactor`, `minNeighbors`, `minFaceSizePx`, `upsample`, `model`, etc.).
- `piiConfig.image.faces.method` (default `"auto"`): `"auto" | "face_recognition" | "opencv"`
  - `"auto"` prefers `face_recognition` if installed, otherwise falls back to OpenCV Haar cascades
- `piiConfig.image.faces.facePaddingPx` (default `0`): expand detected face boxes before blurring (best “coverage” knob)
- `piiConfig.image.faces.minFaceSizePx` (default `40`): ignore very small detections
- `piiConfig.image.faces.upsample` / `piiConfig.image.faces.model` (`"hog"|"cnn"`): `face_recognition` detection knobs
- `piiConfig.image.faces.scaleFactor` / `piiConfig.image.faces.minNeighbors`: OpenCV Haar detection knobs

Example (frontend TypeScript):

```typescript
await fetch("/pii/preview", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({
    userId,
    chatId,
    modelId: "gpt-5.2",
    message: { id: crypto.randomUUID(), content: "What’s in this image?", role: "user", createdAt: Date.now() },
    images: [{ url: imageDataUrl, detail: "low" }],
    skipPiiRedaction: { text: true, pdf: true, image: false },
    piiConfig: {
      preview: { includeRedactedMedia: false },
      image: {
        scoreThreshold: 0.35, // OCR/PII strictness (Presidio)
        faces: {
          method: "auto",
          detectionStrength: 0.85,
          blurStrength: 0.9,
          // optional extra coverage:
          facePaddingPx: 20,
        },
      },
    },
  }),
});
```

---

## Quick Start

### Example 1: Default Automatic Redaction

By default, all PII is automatically redacted from text, images, and PDFs:

```typescript
const response = await fetch('https://your-server.com/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    userId: "user_123",
    chatId: "chat_456",
    modelId: "gpt-4-vision",
    message: {
      id: "msg_789",
      content: "What do you see in this image?",
      role: "user",
      createdAt: Date.now()
    },
    images: [{
      url: "data:image/png;base64,iVBORw0KGgo...",
      detail: "auto"
    }]
    // No skipPiiRedaction or piiEntities = default behavior
    // Server automatically redacts all 16 default PII types
  })
});
```

### Example 2: Skip All Redaction

To disable redaction entirely (send raw data):

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    userId: "user_123",
    chatId: "chat_456",
    modelId: "gpt-5.2",
    message: {
      id: "msg_789",
      content: "My email is john@example.com",
      role: "user",
      createdAt: Date.now()
    },
    skipPiiRedaction: true  // Skip ALL redaction (text, PDFs, images)
    // Email will NOT be redacted
  })
});
```

### Example 3: Granular Control - Skip Only PDF Redaction

Keep text and image redaction, but send PDFs unredacted:

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    userId: "user_123",
    chatId: "chat_456",
    modelId: "claude-sonnet-4-5",
    message: {
      id: "msg_789",
      content: "Analyze this financial document",
      role: "user",
      createdAt: Date.now()
    },
    pdfs: [{ base64: pdfBase64, fileName: "report.pdf" }],
    skipPiiRedaction: {
      text: false,   // Still redact text PII
      pdf: true,     // Skip PDF redaction
      image: false   // Still redact image PII
    }
  })
});
```

### Example 4: Redact Only Specific PII Types

Only redact SSN and credit cards, allow emails and phone numbers:

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    userId: "user_123",
    chatId: "chat_456",
    modelId: "gpt-5.2",
    message: {
      id: "msg_789",
      content: "Contact: john@example.com, Phone: 555-1234, SSN: 123-45-6789",
      role: "user",
      createdAt: Date.now()
    },
    piiEntities: ["US_SSN", "CREDIT_CARD"]
    // Only SSN and credit cards will be redacted
    // Email and phone will pass through unredacted
  })
});
```

### Example 5: Using Optional/International Entities

Request entity types not in the default list (e.g., for international users):

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    userId: "user_123",
    chatId: "chat_456",
    modelId: "gpt-5.2",
    message: {
      id: "msg_789",
      content: "Italian user data: Fiscal Code: ABC123..., Aadhaar: 1234...",
      role: "user",
      createdAt: Date.now()
    },
    piiEntities: [
      "IT_FISCAL_CODE",      // Italian entity (not in default)
      "IN_AADHAAR",          // Indian entity (not in default)
      "PERSON",              // Person names (not in default)
      "EMAIL_ADDRESS"        // Standard entity
    ]
    // Only these 4 types will be redacted
  })
});
```

### Example 6: Combined Control

Use both parameters for maximum flexibility:

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    userId: "user_123",
    chatId: "chat_456",
    modelId: "claude-sonnet-4-5",
    message: {
      id: "msg_789",
      content: "Review this receipt: john@example.com, Total: $50",
      role: "user",
      createdAt: Date.now()
    },
    images: [{ url: "data:image/png;base64,...", detail: "high" }],
    pdfs: [{ base64: pdfBase64 }],
    skipPiiRedaction: {
      text: false,   // Apply text redaction
      pdf: true,     // Skip PDF redaction (keep original)
      image: false   // Apply image redaction
    },
    piiEntities: ["EMAIL_ADDRESS", "PHONE_NUMBER"]
    // Only emails and phones redacted from text and images
    // PDFs pass through unchanged
  })
});
```

---

## Supported Image Formats

### Data URLs (Recommended)

**Format**: `data:image/{type};base64,{base64_string}`

**Supported Types**:
- `image/png`
- `image/jpeg` / `image/jpg`
- `image/webp`

```typescript
// Example: Convert File to Data URL
function fileToDataURL(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

// Usage
const imageFile = document.querySelector('input[type="file"]').files[0];
const dataURL = await fileToDataURL(imageFile);

// Send to API
const payload = {
  // ... other fields
  images: [{
    url: dataURL,  // Server will redact automatically
    detail: "auto"
  }]
};
```

### HTTPS URLs

**Format**: `https://example.com/image.png`

The server will:
1. Fetch the image
2. Redact PII
3. Convert to data URL
4. Send to AI provider

```typescript
const payload = {
  // ... other fields
  images: [{
    url: "https://example.com/receipt.jpg",  // Server fetches and redacts
    detail: "high"
  }]
};
```

---

## Request Payload Structure

### Complete Example

```typescript
interface PromptRequest {
  userId: string;
  chatId: string;
  modelId: string;
  message: {
    id: string;
    content: string;
    role: "user" | "assistant" | "system";
    createdAt: number;  // Millisecond timestamp
  };
  images?: Array<{
    url: string;        // data: URL or https:// URL
    detail?: "auto" | "low" | "high";
  }>;
  pdfs?: Array<{
    base64: string;     // PDF as base64 (without data: prefix)
    fileName?: string;
  }>;
  // PII Redaction Control (optional)
  skipPiiRedaction?: boolean | {
    text?: boolean;     // Skip text redaction
    pdf?: boolean;      // Skip PDF redaction
    image?: boolean;    // Skip image redaction
  };
  piiEntities?: string[];  // Specific PII types to redact (e.g., ["EMAIL_ADDRESS", "US_SSN"])
}

// Full example
const request: PromptRequest = {
  userId: "user_abc123",
  chatId: "chat_xyz789",
  modelId: "gpt-4-vision-preview",
  message: {
    id: "msg_" + Date.now(),
    content: "Analyze this receipt and tell me the total amount",
    role: "user",
    createdAt: Date.now()
  },
  images: [
    {
      url: "data:image/png;base64,iVBORw0KGgoAAAANS...",
      detail: "high"  // For detailed analysis
    }
  ]
};

const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(request)
});
```

---

## PDF Support

### Sending PDFs

PDFs are automatically redacted before being sent to AI providers.

```typescript
// Convert PDF File to base64
async function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const base64 = (reader.result as string).split(',')[1];  // Remove data: prefix
      resolve(base64);
    };
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

// Send PDF
const pdfFile = document.querySelector('input[type="file"]').files[0];
const base64Pdf = await fileToBase64(pdfFile);

const payload = {
  userId: "user_123",
  chatId: "chat_456",
  modelId: "gpt-4-vision",
  message: {
    id: "msg_789",
    content: "Summarize this document",
    role: "user",
    createdAt: Date.now()
  },
  attachments: [
    {
      type: "application/pdf",
      base64: base64Pdf,  // No data: prefix
      name: "receipt.pdf"
    }
  ]
};
```

**Server Processing**:
1. Decodes base64 PDF
2. Extracts text with bounding boxes
3. Detects PII (emails, phones, names, addresses, EINs, etc.)
4. Applies redaction annotations
5. Scrubs metadata
6. Converts to images (for vision models)
7. Sends to AI provider

---

## Image Detail Levels

Control the resolution/detail level sent to AI:

```typescript
interface ImageInput {
  url: string;
  detail?: "auto" | "low" | "high";
}
```

| Level | Use Case | Token Cost | Quality |
|-------|----------|------------|---------|
| `"low"` | Simple recognition, OCR | Low | Basic |
| `"auto"` | Balanced (default) | Medium | Good |
| `"high"` | Detailed analysis, fine text | High | Best |

```typescript
// Example: High detail for receipt analysis
images: [{
  url: dataURL,
  detail: "high"  // Better for reading small text after redaction
}]
```

---

## Multiple Images

Send multiple images in a single request:

```typescript
const payload = {
  // ... other fields
  images: [
    {
      url: "data:image/png;base64,iVBORw...",  // Image 1
      detail: "high"
    },
    {
      url: "data:image/jpeg;base64,/9j/4AAQ...",  // Image 2
      detail: "auto"
    },
    {
      url: "https://example.com/photo.jpg",  // Image 3 (fetched)
      detail: "low"
    }
  ]
};
```

**Each image is independently redacted** before being sent to the AI.

---

## Error Handling

### Redaction Failures

If redaction fails, the request is **rejected** with an error:

```typescript
try {
  const response = await fetch('/prompt', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  });

  if (!response.ok) {
    const error = await response.json();
    console.error('Request failed:', error);
    // error.code might be "IMAGE_REDACTION_FAILED" or "PDF_REDACTION_FAILED"
  }
} catch (error) {
  console.error('Network error:', error);
}
```

### Error Codes

| Code | Meaning | Action |
|------|---------|--------|
| `IMAGE_REDACTION_FAILED` | Image redaction failed | Check image format, try again |
| `PDF_REDACTION_FAILED` | PDF redaction failed | Check PDF format, try again |
| `400` | Invalid request format | Verify payload structure |
| `500` | Server error | Contact support |

---

## Streaming Responses

The `/prompt` endpoint returns a **streaming response** (Server-Sent Events):

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(payload)
});

// Read streaming response
const reader = response.body!.getReader();
const decoder = new TextDecoder();

while (true) {
  const { done, value } = await reader.read();
  if (done) break;
  
  const chunk = decoder.decode(value);
  const lines = chunk.split('\n');
  
  for (const line of lines) {
    if (line.startsWith('data: ')) {
      const data = line.slice(6);
      if (data === '[DONE]') {
        console.log('Stream complete');
      } else {
        const json = JSON.parse(data);
        console.log('Token:', json.content);
        // Update UI with streaming content
      }
    }
  }
}
```

---

## React Example

### Complete Component

```tsx
import React, { useState } from 'react';

interface Message {
  id: string;
  content: string;
  role: 'user' | 'assistant';
  createdAt: number;
}

export function ChatWithImages() {
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState('');
  const [image, setImage] = useState<string | null>(null);
  const [redactPii, setRedactPii] = useState(true);  // Toggle for PII redaction
  const [selectedEntities, setSelectedEntities] = useState<string[]>([]);  // Specific entities to redact

  const handleImageUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;

    // Convert to data URL
    const reader = new FileReader();
    reader.onload = () => setImage(reader.result as string);
    reader.readAsDataURL(file);
  };

  const sendMessage = async () => {
    if (!input && !image) return;

    const userMessage: Message = {
      id: `msg_${Date.now()}`,
      content: input,
      role: 'user',
      createdAt: Date.now()
    };

    setMessages(prev => [...prev, userMessage]);

    const payload = {
      userId: 'user_123',
      chatId: 'chat_456',
      modelId: 'gpt-4-vision-preview',
      message: userMessage,
      ...(image && {
        images: [{
          url: image,
          detail: 'auto'
        }]
      }),
      // Optional: Control PII redaction
      ...(!redactPii && { skipPiiRedaction: true }),
      // Optional: Redact only specific PII types
      ...(selectedEntities.length > 0 && { piiEntities: selectedEntities })
    };

    try {
      const response = await fetch('/prompt', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });

      if (!response.ok) {
        throw new Error('Request failed');
      }

      // Handle streaming response
      const reader = response.body!.getReader();
      const decoder = new TextDecoder();
      let assistantContent = '';

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        const chunk = decoder.decode(value);
        const lines = chunk.split('\n');

        for (const line of lines) {
          if (line.startsWith('data: ') && line !== 'data: [DONE]') {
            const data = JSON.parse(line.slice(6));
            assistantContent += data.content || '';
            
            // Update UI with streaming content
            setMessages(prev => {
              const last = prev[prev.length - 1];
              if (last?.role === 'assistant') {
                return [...prev.slice(0, -1), { ...last, content: assistantContent }];
              } else {
                return [...prev, {
                  id: `msg_${Date.now()}`,
                  content: assistantContent,
                  role: 'assistant',
                  createdAt: Date.now()
                }];
              }
            });
          }
        }
      }
    } catch (error) {
      console.error('Error:', error);
      alert('Failed to send message');
    }

    // Clear inputs
    setInput('');
    setImage(null);
  };

  return (
    <div>
      {/* Messages */}
      <div className="messages">
        {messages.map(msg => (
          <div key={msg.id} className={`message ${msg.role}`}>
            {msg.content}
          </div>
        ))}
      </div>

      {/* PII Redaction Controls */}
      <div className="privacy-controls">
        <label>
          <input
            type="checkbox"
            checked={redactPii}
            onChange={e => setRedactPii(e.target.checked)}
          />
          Enable PII Redaction
        </label>
        
        {redactPii && (
          <div>
            <label>Redact specific types (optional):</label>
            <select
              multiple
              value={selectedEntities}
              onChange={e => setSelectedEntities(
                Array.from(e.target.selectedOptions, o => o.value)
              )}
            >
              <option value="EMAIL_ADDRESS">Email Addresses</option>
              <option value="PHONE_NUMBER">Phone Numbers</option>
              <option value="US_SSN">Social Security Numbers</option>
              <option value="CREDIT_CARD">Credit Cards</option>
              <option value="LOCATION">Locations</option>
              {/* Add more entity types as needed */}
            </select>
            <small>Leave empty to redact all PII types</small>
          </div>
        )}
      </div>

      {/* Input */}
      <div className="input-area">
        <input
          type="file"
          accept="image/*,application/pdf"
          onChange={handleImageUpload}
        />
        {image && <img src={image} alt="Preview" style={{ maxWidth: 100 }} />}
        <input
          value={input}
          onChange={e => setInput(e.target.value)}
          placeholder="Type a message..."
        />
        <button onClick={sendMessage}>Send</button>
      </div>
    </div>
  );
}
```

---

## What Gets Redacted

### Images

**PII Types Automatically Detected**:
- ✅ Email addresses
- ✅ Phone numbers (all formats)
- ✅ Names (especially near "Bill to:", "From:", etc.)
- ✅ Street addresses (with city, state, ZIP)
- ✅ Credit card numbers (full or last 4 digits)
- ✅ Social Security Numbers
- ✅ Tax IDs / EINs
- ✅ Receipt/invoice numbers
- ✅ Dates (in certain contexts)
- ✅ **Faces** (detected and blurred)

**Redaction Method**:
- Text PII: Black rectangles (irreversible)
- Faces: 45x45 Gaussian blur

### PDFs

**Same PII types** as images, plus:
- ✅ Metadata scrubbing (author, title, etc.)
- ✅ Embedded files removed
- ✅ JavaScript removed
- ✅ Form field values cleared

---

## Privacy & Security

### Client-Side Considerations

**User Control & Privacy**:

1. ✅ **Flexible Control** - Toggle redaction on/off per request
2. ✅ **Granular Selection** - Choose specific PII types to protect
3. ✅ **Default Protection** - All PII redacted if no parameters provided
4. ✅ **Images not stored** - Processed in-memory only
5. ✅ **Transparent** - You control exactly what gets redacted

**Best Practices**:
- ✅ **Use defaults for sensitive data** - Omit parameters to redact all PII
- ✅ **Be selective when needed** - Use `piiEntities` to keep necessary info (e.g., keep locations in mapping apps)
- ✅ **Document your choices** - Make it clear to users when PII protection is disabled
- ⚠️ **User consent** - If skipping redaction, ensure users understand their data exposure

### Data Flow

```
User's Device
    ↓ (upload with optional skipPiiRedaction/piiEntities params)
Your Server
    ↓ (conditional redaction based on request params)
AI Provider (OpenAI/Anthropic/Google)
    ↓ (AI response)
Your Server
    ↓ (stream back)
User's Device
```

**Privacy Control**:
- **Default**: All PII redacted before sending to AI providers
- **With skipPiiRedaction**: You control which content types get redacted
- **With piiEntities**: You control which specific PII types get redacted
- **User responsibility**: If you skip redaction, ensure users understand data handling

---

## Testing

### Test 1: Verify Default Redaction Works

Send a test with PII to ensure default redaction is active:

```typescript
const testPayload = {
  userId: "test_user",
  chatId: "test_chat",
  modelId: "gpt-5.2",
  message: {
    id: "test_msg",
    content: "My email is john@example.com and SSN is 123-45-6789",
    role: "user",
    createdAt: Date.now()
  }
  // No skipPiiRedaction or piiEntities = default redaction
};

const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(testPayload)
});

// Expected: AI should see placeholders like <EMAIL_ADDRESS_1> and <US_SSN_1>
// AI should NOT see actual email or SSN
```

### Test 2: Verify skipPiiRedaction Works

Test that redaction can be disabled:

```typescript
const testPayload = {
  userId: "test_user",
  chatId: "test_chat",
  modelId: "gpt-5.2",
  message: {
    id: "test_msg",
    content: "My email is john@example.com",
    role: "user",
    createdAt: Date.now()
  },
  skipPiiRedaction: true  // Disable all redaction
};

const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(testPayload)
});

// Expected: AI should see the actual email "john@example.com"
```

### Test 3: Verify Granular Entity Control

Test that `piiEntities` parameter works correctly:

```typescript
const testPayload = {
  userId: "test_user",
  chatId: "test_chat",
  modelId: "gpt-5.2",
  message: {
    id: "test_msg",
    content: "Contact: john@example.com, Phone: 555-1234, SSN: 123-45-6789",
    role: "user",
    createdAt: Date.now()
  },
  piiEntities: ["US_SSN"]  // Only redact SSN
};

const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(testPayload)
});

// Expected: 
// - AI should see actual email: "john@example.com"
// - AI should see actual phone: "555-1234"
// - AI should see placeholder: "<US_SSN_1>" instead of "123-45-6789"
```

---

## Advanced: Image Preprocessing

### Resize Large Images

Large images increase processing time and token costs:

```typescript
async function resizeImage(dataURL: string, maxWidth: number = 2048): Promise<string> {
  return new Promise((resolve) => {
    const img = new Image();
    img.onload = () => {
      const canvas = document.createElement('canvas');
      let { width, height } = img;

      if (width > maxWidth) {
        height = (height * maxWidth) / width;
        width = maxWidth;
      }

      canvas.width = width;
      canvas.height = height;

      const ctx = canvas.getContext('2d')!;
      ctx.drawImage(img, 0, 0, width, height);

      resolve(canvas.toDataURL('image/jpeg', 0.9));
    };
    img.src = dataURL;
  });
}

// Usage
const originalDataURL = await fileToDataURL(file);
const resizedDataURL = await resizeImage(originalDataURL);

// Send resized image (faster redaction, lower costs)
const payload = {
  // ...
  images: [{ url: resizedDataURL, detail: 'auto' }]
};
```

---

## Troubleshooting

### Common Issues

**Q: AI still sees PII even with default settings**  
A: Check if you accidentally passed `skipPiiRedaction: true`. Default behavior (no parameters) should redact all PII.

**Q: Redaction is too aggressive - removing data I need**  
A: Use the `piiEntities` parameter to redact only specific types:
```typescript
{
  piiEntities: ["US_SSN", "CREDIT_CARD"]  // Only redact sensitive financial info
  // Emails, phones, locations will pass through
}
```

**Q: How do I keep locations but redact everything else?**  
A: Specify all entity types except `LOCATION`:
```typescript
{
  piiEntities: [
    "CREDIT_CARD", "CRYPTO", "EMAIL_ADDRESS", "IBAN_CODE", "US_BANK_NUMBER",
    "PHONE_NUMBER", "US_SSN", "US_ITIN", "US_PASSPORT", "US_DRIVER_LICENSE",
    "MEDICAL_LICENSE", "UK_NHS", "UK_NINO", "IP_ADDRESS", "NRP"
  ]
  // LOCATION not included, so locations will pass through
}
```

**Q: Can I disable redaction for specific content types?**  
A: Yes! Use `skipPiiRedaction` with object format:
```typescript
{
  skipPiiRedaction: {
    text: false,   // Keep text redaction
    pdf: true,     // Skip PDF redaction
    image: false   // Keep image redaction
  }
}
```

**Q: Image upload fails**  
A: Ensure image is:
- Valid base64 data URL
- Supported format (PNG, JPEG, WebP)
- Under size limit (if any)

**Q: Slow response with images**  
A: Redaction adds 2-8 seconds processing time. Options:
- Skip redaction with `skipPiiRedaction: { image: true }`
- Resize large images before upload
- Use `detail: "low"` for simple tasks
- Show loading indicator to user

---

## Related Documentation

- [Server-Side Implementation](./SERVER_SIDE_PII_REDACTION.md)
- [API Guide](./api/FRONTEND_API_GUIDE.md)
- [Gemini Integration](./GEMINI_FRONTEND_GUIDE.md)

---

## Summary

**For Frontend Developers**:

1. ✅ **Default behavior**: Send content normally - all PII automatically redacted
2. ✅ **Fine-tune control**: Use `skipPiiRedaction` to toggle redaction on/off
3. ✅ **Ultra-granular**: Use `piiEntities` to choose specific PII types to protect
4. ✅ **Flexible**: Combine both parameters for maximum control
5. ✅ **User-friendly**: Handle errors gracefully and inform users of privacy settings

**Key Takeaways**:

- **Default = Maximum Protection**: If you don't specify parameters, all 16 default PII types are redacted from text, images, and PDFs (39+ types available on request)
- **You Control Privacy**: Two simple parameters give you complete control over what gets redacted
- **Transparent**: No hidden behavior - you choose exactly what privacy protection to apply

**Quick Reference**:

```typescript
// Maximum privacy (default)
{ /* no parameters */ }

// Skip all redaction
{ skipPiiRedaction: true }

// Granular control
{ 
  skipPiiRedaction: { text: false, pdf: true, image: false },
  piiEntities: ["EMAIL_ADDRESS", "US_SSN"]
}
```

For complete API documentation, see [FRONTEND_API_GUIDE.md](./api/FRONTEND_API_GUIDE.md).

