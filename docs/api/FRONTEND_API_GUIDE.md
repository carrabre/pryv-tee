# Frontend API Guide

> **Audience**: Frontend developers integrating with the Pryv TEE server  
> **Last Updated**: 2026-03-03

This guide explains how to pass images, PDFs, and trigger web search for each AI model through the `/prompt` API endpoint.

---

## 📋 Table of Contents

1. [Quick Reference](#quick-reference)
2. [PII Redaction Control](#pii-redaction-control)
3. [Granular PII Entity Control](#granular-pii-entity-control)
4. [PII Preview + Approval Workflow](#pii-preview--approval-workflow)
4. [Images API](#images-api)
5. [PDFs API](#pdfs-api)
6. [Web Search API](#web-search-api)
7. [Complete Examples](#complete-examples)
8. [Error Handling](#error-handling)

---

## Quick Reference

### Model Capabilities Matrix

| Model ID | Provider | Images | PDFs | Web Search | Notes |
|----------|----------|--------|------|------------|-------|
| `gpt-5.5` | OpenAI | ✅ | ✅ | ✅ | Default OpenAI chat model; optional `reasoning.effort` supports `none`, `low`, `medium`, `high`, `xhigh` |
| `gpt-5.4` | OpenAI | ✅ | ✅ | ✅ | OpenAI chat model; optional `reasoning.effort` supports `none`, `low`, `medium`, `high`, `xhigh` |
| `grok-4-1-fast-reasoning` | xAI | ✅ | ✅ | ✅ | PDFs converted to JPEG pages server-side (first 8 pages) |
| `claude-sonnet-4-6` | Anthropic | ✅ | ✅ | ✅ | Native PDF support (best for PDFs) |
| `claude-opus-4-7` | Anthropic | ✅ | ✅ | ✅ | Latest premium reasoning + native PDF support |
| `gemini-3.1-pro-preview` | Google | ✅ | ✅ | ✅ | Supports URL grounding + enhanced reasoning |

### Base API Endpoint

```
POST /prompt
Content-Type: application/json (or multipart/form-data for video uploads)
```

All requests use **camelCase** in JSON. The server automatically normalizes to snake_case internally.

When `modelId` is `gpt-5.5` or `gpt-5.4`, you can optionally send a top-level `reasoning`
object to control the model's thinking effort:

```typescript
{
  reasoning: {
    effort: "none" | "low" | "medium" | "high" | "xhigh"
  }
}
```

If you omit `reasoning`, GPT models default to `none`. Legacy `modelId: "gpt-5.4-pro"`
requests are still accepted and normalized server-side to `gpt-5.4` with
`reasoning: { effort: "high" }`.

For video uploads, send a multipart form:
- `payload`: JSON string (same as standard `/prompt` body)
- `file` or `video`: video file

To accept asynchronously, set header `Prefer: respond-async` and poll:
- `GET /jobs?requestId=<requestId>&userId=<userId>`
- `GET /jobs/<jobId>?userId=<userId>`

---

## PII Redaction Control

The API provides fine-grained control over PII (Personally Identifiable Information) redaction through the `skipPiiRedaction` parameter.

### Parameter Format

```typescript
interface PromptRequest {
  // ... other fields ...
  skipPiiRedaction?: boolean | {
    text?: boolean;
    pdf?: boolean;
    image?: boolean;
  };
}
```

### Behavior

**Default Behavior (when parameter is not provided):**
- Text: PII is redacted using Microsoft Presidio
- PDFs: PII is redacted using Microsoft Presidio
- Images: PII is redacted using Presidio Image Redactor

### Optional Model-Backed Text Redaction

The default text redaction path remains Presidio. Frontends can opt into the model-backed text engine with an environment flag that adds `piiConfig.text.engine = "model"` to requests:

```typescript
const piiTextEngine =
  process.env.NEXT_PUBLIC_PII_TEXT_REDACTION_ENGINE ??
  process.env.EXPO_PUBLIC_PII_TEXT_REDACTION_ENGINE;

const piiConfig =
  piiTextEngine === "model"
    ? { text: { engine: "model", scoreThreshold: 0.5 } }
    : undefined;

await fetch("/prompt", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({
    message,
    modelId,
    userId,
    chatId,
    ...(piiConfig ? { piiConfig } : {})
  })
});
```

The backend also supports `PII_TEXT_REDACTION_ENGINE=model` for server-wide opt-in. The model engine uses the same placeholder map response shape, so client reinsertion via `piiParameters` does not change.

Default the frontend flag to `presidio` or leave it unset. Roll back by setting `NEXT_PUBLIC_PII_TEXT_REDACTION_ENGINE=presidio` and redeploying the frontend; no request-shape change is needed for the existing Presidio flow.

**Boolean Format:**
```typescript
{
  skipPiiRedaction: true  // Skip ALL PII redaction (text, PDFs, images)
}
```

**Object Format (Granular Control):**
```typescript
{
  skipPiiRedaction: {
    text: true,    // Skip text PII redaction
    pdf: false,    // Apply PDF PII redaction (default)
    image: false   // Apply image PII redaction (default)
  }
}
```

### Examples

**Skip all PII redaction:**
```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "Process this sensitive data: john@example.com",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "gpt-5.5",
    userId: userHash,
    chatId: chatId,
    skipPiiRedaction: true  // Email will NOT be redacted
  })
});
```

You can send the same request using either `gemini-3.1-pro-preview`.

**Skip only PDF redaction:**
```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "Analyze this document",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "claude-sonnet-4-6",
    userId: userHash,
    chatId: chatId,
    pdfs: [{ base64: pdfBase64 }],
    skipPiiRedaction: {
      text: false,   // Redact text PII
      pdf: true,     // Skip PDF PII redaction
      image: false   // Redact image PII
    }
  })
});
```

**Process raw data with no redaction:**
```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "Contact details: 555-1234, SSN: 123-45-6789",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "gpt-5.5",
    userId: userHash,
    chatId: chatId,
    skipPiiRedaction: {
      text: true  // Phone and SSN will NOT be redacted
    }
  })
});
```

### Security Considerations

- **User Control**: Users have full control over their data privacy settings
- **No Restrictions**: There are no authentication/authorization restrictions on this flag
- **Opt-in Privacy**: Users can choose to enable or disable PII redaction per request
- **Granular**: Fine-grained control allows users to redact only specific types of content

---

## Granular PII Entity Control

The API allows you to specify exactly which types of PII to redact using the `piiEntities` parameter.

### Parameter Format

```typescript
interface PromptRequest {
  // ... other fields ...
  piiEntities?: string[];  // Array of PII entity type names
}
```

### Available PII Entity Types

**Default Entities** (24 types detected when `piiEntities` is not specified):

#### Financial & Transaction (7)
- `CREDIT_CARD` - Credit card numbers
- `CREDIT_CARD_LAST4` - Masked/last-4 card patterns
- `US_BANK_NUMBER` - US bank account numbers
- `IBAN_CODE` - International Bank Account Numbers
- `CRYPTO` - Cryptocurrency wallet addresses
- `RECEIPT_NUMBER` - Receipt/invoice/confirmation numbers
- `US_EIN` - US employer identification numbers

#### Personal Identifiers (9)
- `EMAIL_ADDRESS` - Email addresses
- `PHONE_NUMBER` - Telephone numbers
- `US_SSN` - US Social Security Numbers
- `US_ITIN` - US Individual Taxpayer Identification Numbers
- `US_PASSPORT` - US Passport numbers
- `US_DRIVER_LICENSE` - US Driver License numbers
- `UK_NHS` - UK NHS numbers
- `UK_NINO` - UK National Insurance numbers
- `MEDICAL_LICENSE` - Medical license numbers

#### People, Location, Time (8)
- `PERSON` - Names
- `ADDRESS` - Street addresses / PO boxes
- `LOCATION` - Cities, countries, regions
- `IP_ADDRESS` - IPv4/IPv6 addresses
- `URL` - Web URLs
- `DATE_TIME` - Date/time mentions
- `DATE` - Date-only mentions
- `NRP` - Nationality, religious, or political group identifiers

**Additional Available Entities** (optional - not in default, but can be requested):

You can request these via the `piiEntities` parameter:

- **Common**: `PERSON` (names), `DATE_TIME` (dates/times), `URL` (web URLs)
- **Spain**: `ES_NIF` (Tax ID), `ES_NIE` (Foreigners ID)
- **Italy**: `IT_FISCAL_CODE`, `IT_DRIVER_LICENSE`, `IT_VAT_CODE`, `IT_PASSPORT`, `IT_IDENTITY_CARD`
- **Poland**: `PL_PESEL` (Personal ID)
- **Singapore**: `SG_NRIC_FIN` (National Registration ID), `SG_UEN` (Unique Entity Number)
- **Australia**: `AU_ABN` (Business Number), `AU_ACN` (Company Number), `AU_TFN` (Tax File), `AU_MEDICARE`
- **India**: `IN_PAN` (Permanent Account), `IN_AADHAAR` (Unique ID), `IN_VEHICLE_REGISTRATION`, `IN_VOTER`, `IN_PASSPORT`
- **Finland**: `FI_PERSONAL_IDENTITY_CODE` (Henkilötunnus)

**Total**: 39+ entity types available via `piiEntities` parameter

---

## PII Preview + Approval Workflow

If you want the user to **review and tune redaction before any upstream provider call**, use:

- `POST /pii/preview` → returns a `draftId` + `draftDigest` and a **preview** of what will be sent upstream
- `POST /pii/approve` → returns an `approvalToken`
- `POST /prompt` → include `piiDraftId` + `piiApprovalToken` to send **exactly the previewed payload**

### Request shape (preview)

`/pii/preview` accepts the same fields as `/prompt` (camelCase), plus optional `piiConfig`.

```typescript
type FaceConfig = {
  // Toggle face blurring within image redaction
  blur?: boolean; // default: true

  // High-level tuning knobs (0..1).
  // If either is provided, low-level knobs (below) are ignored by the backend.
  detectionStrength?: number; // 0.0 (weak) .. 1.0 (strong)
  blurStrength?: number; // 0.0 (mild blur) .. 1.0 (strong blur)

  // Detection method:
  // - "auto": prefer face_recognition if available, else OpenCV Haar
  // - "face_recognition": require face_recognition (otherwise no face blur)
  // - "opencv": require opencv-python (otherwise no face blur)
  method?: "auto" | "opencv" | "face_recognition"; // default: "auto"

  // Coverage (expands the detected face box before blurring)
  facePaddingPx?: number; // default: 0

  // Shared
  minFaceSizePx?: number; // default: 40

  // face_recognition knobs (stronger detection = higher upsample and/or model="cnn")
  upsample?: number; // default: 0
  model?: "hog" | "cnn"; // default: "hog"

  // OpenCV Haar knobs (stronger detection often = lower minNeighbors / smaller scaleFactor)
  scaleFactor?: number; // default: 1.1
  minNeighbors?: number; // default: 5
  confidenceThreshold?: number; // optional; only used when supported by OpenCV build
};

type PiiConfig = {
  // Strictness / thresholds
  text?: { engine?: "presidio" | "model"; scoreThreshold?: number };
  jsonMode?: { enabled?: boolean; scoreThreshold?: number };
  image?: { scoreThreshold?: number; faces?: FaceConfig };
  pdf?: { scoreThreshold?: number; maxPages?: number };
  preview?: { includeRedactedMedia?: boolean };
};

type PreviewRequest = {
  userId: string;
  chatId: string;
  modelId: string;
  message: { id: string; content: string; role: "user" | "assistant"; createdAt: number };

  skipPiiRedaction?: boolean | { text?: boolean; pdf?: boolean; image?: boolean };
  piiEntities?: string[];
  piiConfig?: PiiConfig;
};
```

### Response shape (preview)

```typescript
type PreviewResponse = {
  draftId: string;
  expiresAt: number;
  draftDigest: string;
  preview: {
    provider: string | null;
    modelId: string;
    cleanPrompt: string;
    contentForModel: string | any[];
    normalizedTools: { type: string }[] | null;

    // DEV-only (present only when server runs in debug mode)
    debug?: {
      images?: Array<{ kind: "data" | "https"; meta: any }>;
    };
  };
  piiParameters: Record<string, string>; // placeholder -> original text
};
```

### Approve

```typescript
// POST /pii/approve
type ApproveRequest = { draftId: string; clientDigest?: string };
type ApproveResponse = { draftId: string; expiresAt: number; approvalToken: string };
```

### Send (stream) using an approved draft

```typescript
// POST /prompt
type PromptRequest = PreviewRequest & {
  piiDraftId: string;
  piiApprovalToken: string;
};
```

### Presidio strictness knobs (scoreThreshold)

- **JSON-mode text**: `piiConfig.jsonMode.scoreThreshold`
- **Image redaction**: `piiConfig.image.scoreThreshold`
- **PDF redaction**: `piiConfig.pdf.scoreThreshold`

Higher values (e.g., `0.6`) are **stricter** (fewer detections); lower values (e.g., `0.3`) are **more aggressive** (more detections + more false positives).

### Operational note (important)

Drafts are stored **in-memory per server process**. If you run multiple instances behind a load balancer, you must ensure `/pii/preview` → `/pii/approve` → `/prompt` hit the **same instance** (sticky sessions) or you may see `DRAFT_NOT_FOUND`.

### Examples

**Redact only financial information:**
```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "My credit card is 4532-1234-5678-9010 and email is john@example.com",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "gpt-5.5",
    userId: userHash,
    chatId: chatId,
    piiEntities: ["CREDIT_CARD", "US_BANK_NUMBER", "IBAN_CODE"]
    // Email will NOT be redacted, only credit card
  })
});
```

**Redact only SSN and phone numbers:**
```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "Call me at 555-1234 or my SSN is 123-45-6789",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "claude-sonnet-4-6",
    userId: userHash,
    chatId: chatId,
    piiEntities: ["US_SSN", "PHONE_NUMBER"]
    // Only SSN and phone will be redacted
  })
});
```

**Combined with skipPiiRedaction:**
```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "Contact: john@example.com, SSN: 123-45-6789",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "gpt-5.5",
    userId: userHash,
    chatId: chatId,
    pdfs: [{ base64: pdfBase64 }],
    skipPiiRedaction: {
      text: false,   // Apply text redaction
      pdf: true,     // Skip PDF redaction
      image: false   // Apply image redaction
    },
    piiEntities: ["US_SSN"]  // Only redact SSN from text and images
  })
});
```

### Behavior

- **If `piiEntities` is provided**: Only the specified entity types will be detected and redacted
- **If `piiEntities` is not provided**: All 24 default entity types will be detected and redacted
- **Works with all redaction types**: Text, PDFs, and images all respect the `piiEntities` parameter
- **Case insensitive**: Entity names are automatically normalized to uppercase
- **Any Presidio entity works**: You can request any of the 39+ supported entity types, including optional ones not in the default list

### Entity Detection Notes

- Entity detection uses Microsoft Presidio's NLP and regex-based recognizers
- Detection confidence scores are used to filter false positives
- Some entities (like `LOCATION`) may cause over-redaction in certain contexts
- Use `piiEntities` to fine-tune detection for your specific use case

---

## Images API

### Supported Models

✅ **All models support images**: OpenAI, xAI, Anthropic, and Google Gemini

### Request Format

```typescript
interface ImageRequest {
  message: {
    id: string;
    content: string;
    role: "user";
    createdAt: number;
  };
  modelId: string;
  userId: string;
  chatId: string;
  images?: Array<{
    url: string;        // data: or https: URLs
    detail?: "low" | "high" | "auto";  // Default: "auto"
  }>;
  context?: string;     // Optional chat history
  noSave?: boolean;     // Optional: don't persist to IPFS
  skipPiiRedaction?: boolean | {  // Optional: control PII redaction
    text?: boolean;
    pdf?: boolean;
    image?: boolean;
  };
}
```

### Image Constraints

| Constraint | Limit | Notes |
|------------|-------|-------|
| **Max images per request** | 5 | Server enforces this limit |
| **URL schemes** | `data:` or `https:` | No `http:`, `file:`, or `blob:` URLs |
| **Data URI size** | ~1.5 MiB decoded | Per image |
| **HTTPS URL length** | 8,192 characters | Per URL |
| **Overall request size** | < 2 MiB | Total payload including all data |

### Detail Levels

- `"auto"` (default) - Model chooses based on image complexity
- `"low"` - Faster, cheaper, less detailed analysis (~512px)
- `"high"` - Slower, more expensive, detailed analysis (~2048px)

### Example: Single Image

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "What's in this image?",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "gpt-5.5",
    userId: userHash,
    chatId: chatId,
    images: [
      {
        url: "data:image/jpeg;base64,/9j/4AAQSkZJRg...",
        detail: "auto"
      }
    ]
  })
});
```

### Example: Multiple Images

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "Compare these screenshots and tell me what changed",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "claude-sonnet-4-6",
    userId: userHash,
    chatId: chatId,
    images: [
      { url: "data:image/png;base64,iVBORw0KGgo...", detail: "high" },
      { url: "data:image/png;base64,iVBORw0KGgo...", detail: "high" }
    ]
  })
});
```

### Example: HTTPS Image URLs

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "Describe this product",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "gemini-3.1-pro-preview",
    userId: userHash,
    chatId: chatId,
    images: [
      {
        url: "https://example.com/product-image.jpg",
        detail: "auto"
      }
    ]
  })
});
```

### Processing Details by Provider

| Provider | URL Handling |
|----------|-------------|
| **OpenAI** | HTTPS URLs converted to base64 data URLs server-side |
| **xAI** | Accepts both data URLs and HTTPS URLs |
| **Anthropic** | Extracts base64 from data URLs or fetches from HTTPS |
| **Google** | Converts to `inline_data` format with base64 |

---

## PDFs API

### Supported Models

| Model | Support | Method | Best For |
|-------|---------|--------|----------|
| `gpt-5.5` | ✅ **Native** | Inline base64 | Full PDF analysis (default OpenAI option) |
| `gpt-5.4` | ✅ **Native** | Inline base64 | Full PDF analysis |
| `claude-sonnet-4-6` | ✅ **Native** | Inline base64 | Recommended for PDFs |
| `claude-opus-4-7` | ✅ **Native** | Inline base64 | Latest premium Claude PDF analysis |
| `gemini-3.1-pro-preview` | ✅ **Native** | Inline base64 | Enhanced PDF reasoning (15MB limit) |
| `grok-4-1-fast-reasoning` | ✅ Converted | Pages → JPEG images | Quick previews (8 pages) |

### Request Format

```typescript
interface PDFRequest {
  message: {
    id: string;
    content: string;
    role: "user";
    createdAt: number;
  };
  modelId: "gpt-5.5" | "gpt-5.4" | "claude-sonnet-4-6" | "claude-opus-4-7" | "gemini-3.1-pro-preview" | "grok-4-1-fast-reasoning";
  reasoning?: {
    effort: "none" | "low" | "medium" | "high" | "xhigh";
  };
  userId: string;
  chatId: string;
  pdfs?: Array<{
    base64: string;      // PDF file as base64 string
    fileName?: string;   // Optional filename for reference
  }>;
  skipPiiRedaction?: boolean | {  // Optional: control PII redaction
    text?: boolean;
    pdf?: boolean;
    image?: boolean;
  };
}
```

### PDF Constraints

| Constraint | Limit | Applies To |
|------------|-------|------------|
| **Max PDFs per request** | 3 | All providers |
| **Max file size** | 32 MiB | Anthropic only |
| **Max file size** | 15 MiB | Google Gemini only |
| **Max pages per file** | 100 | Anthropic only |
| **Combined size** | 35 MiB | All PDFs together |
| **Pages converted** | 8 pages @ 144 DPI | xAI only |

### Important Notes

⚠️ **PII Redaction**: By default, the server automatically redacts personally identifiable information (PII) from PDFs using Presidio before sending to AI models. You can control this behavior using the `skipPiiRedaction` parameter (see [PII Redaction Control](#pii-redaction-control)).

📄 **xAI PDF Handling**: When sending PDFs to Grok models, the server converts the first 8 pages to JPEG images. This means:
- Only the first 8 pages are analyzed
- Text layer is rasterized (may affect OCR quality)
- Recommended for quick previews, not detailed analysis

🔷 **Google Gemini PDF Handling**: Gemini models support native PDF understanding via base64 inline_data format:
- 15 MiB per file limit (due to 20 MiB total request size limit)
- Full document processing with text extraction
- Works with `gemini-3.1-pro-preview`

🤖 **OpenAI PDF Handling**: GPT-5 models support native PDF understanding via inline base64 format:
- Full document processing with text and image extraction
- PDFs are converted to OpenAI's file format on the server
- Works with `gpt-5.5` and `gpt-5.4`
- Use `reasoning.effort: "high"` when you want the old GPT-5.4 Pro-style deeper thinking

✅ **Claude Recommendation**: For full PDF analysis with native document understanding, use `claude-sonnet-4-6`, Gemini models, or GPT-5 models.

### Example: Single PDF with Claude

```typescript
// Read PDF file as base64
const pdfBase64 = await fileToBase64(pdfFile);

const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "Summarize this document and extract key findings",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "claude-sonnet-4-6",
    userId: userHash,
    chatId: chatId,
    pdfs: [
      {
        base64: pdfBase64,
        fileName: "quarterly-report.pdf"
      }
    ]
  })
});

// Helper function
async function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = reader.result as string;
      // Extract base64 part (after "data:application/pdf;base64,")
      const base64 = dataUrl.split(',')[1];
      resolve(base64);
    };
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}
```

### Example: Multiple PDFs

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "Compare these contracts and identify differences",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "claude-sonnet-4-6",
    userId: userHash,
    chatId: chatId,
    pdfs: [
      { base64: contract1Base64, fileName: "contract-v1.pdf" },
      { base64: contract2Base64, fileName: "contract-v2.pdf" }
    ]
  })
});
```

### Example: PDF with Grok (Image Conversion)

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "What's shown in the first few pages of this PDF?",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "grok-4-1-fast-reasoning",
    userId: userHash,
    chatId: chatId,
    pdfs: [
      {
        base64: pdfBase64,
        fileName: "presentation.pdf"
      }
    ]
  })
});
// Note: Only first 8 pages converted to images
```

---

## Web Search API

### Supported Models

| Model | Web Search | Implementation |
|-------|------------|----------------|
| `gpt-5.5` | ✅ | OpenAI Responses API tools |
| `gpt-5.4` | ✅ | OpenAI Responses API tools |
| `grok-4-1-fast-reasoning` | ✅ | `web_search` + `x_search` (Twitter/X) |
| `claude-sonnet-4-6` | ✅ | Native `web_search_20250305` (max 5 uses) |
| `gemini-3.1-pro-preview` | ✅ | Google Search grounding + optional URL context plus Gemini 3.1 features |

### Request Format

```typescript
interface WebSearchRequest {
  message: {
    id: string;
    content: string;
    role: "user";
    createdAt: number;
  };
  modelId: string;
  userId: string;
  chatId: string;
  tools?: Array<"web_search" | { type: "web_search" }>;  // Either format works
  urls?: string[];  // Gemini only: specific URLs to ground on
  skipPiiRedaction?: boolean | {  // Optional: control PII redaction
    text?: boolean;
    pdf?: boolean;
    image?: boolean;
  };
}
```

### Basic Web Search

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "What are the latest developments in quantum computing?",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "claude-sonnet-4-6",
    userId: userHash,
    chatId: chatId,
    tools: ["web_search"]  // Enable web search
  })
});
```

### Web Search with Alternative Format

```typescript
// Both formats are equivalent:
tools: ["web_search"]
// or
tools: [{ type: "web_search" }]
```

### Provider-Specific Behavior

#### OpenAI (gpt-5.5)

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "What's the current price of Bitcoin?",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "gpt-5.5",
    userId: userHash,
    chatId: chatId,
    tools: ["web_search"]
  })
});
```

**How it works:**
- Uses OpenAI's Responses API tools
- Server passes tools directly to OpenAI
- Model autonomously decides when to search

---

#### xAI Grok (grok-4-1-fast-reasoning)

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "What are the latest posts from @elonmusk about xAI?",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "grok-4-1-fast-reasoning",
    userId: userHash,
    chatId: chatId,
    tools: ["web_search"]
  })
});
```

**How it works:**
- Server enables both `web_search` AND `x_search` tools
- `web_search`: Searches the general web
- `x_search`: Searches X/Twitter (keyword search, semantic search, user search, thread retrieval)
- Model autonomously chooses which tool(s) to use

⚠️ **Note**: Grok reasoning model `grok-4-1-fast-reasoning` supports server-side web/X search tools.

---

#### Anthropic Claude (claude-sonnet-4-6)

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "What are the latest AI safety research papers?",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "claude-sonnet-4-6",
    userId: userHash,
    chatId: chatId,
    tools: ["web_search"]
  })
});
```

**How it works:**
- Uses Anthropic's native `web_search_20250305` tool
- No additional API keys required
- Limited to 5 search uses per request
- Seamlessly integrated into response

---

#### Google Gemini (gemini-3.1-pro-preview)

**Basic Web Search:**

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "What's the latest news about SpaceX launches?",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "gemini-3.1-pro-preview",
    userId: userHash,
    chatId: chatId,
    tools: ["web_search"]
  })
});
```

Use `gemini-3.1-pro-preview`; the request shape stays the same.

**URL Grounding (Gemini-specific feature):**

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "Analyze the main points from these articles",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "gemini-3.1-pro-preview",
    userId: userHash,
    chatId: chatId,
    urls: [
      "https://example.com/article1",
      "https://example.com/article2"
    ],
    tools: ["web_search"]  // Optional: can use both URL grounding + web search
  })
});
```

**How it works:**
- `tools: ["web_search"]` → Enables `google_search` grounding
- `urls: [...]` → Enables `urlContext` tool (Gemini reads from specific URLs)
- Both can be used together or independently
- Grounding metadata available via `/prompt-metadata?requestId=...` endpoint
- Gemini 3 Pro (preview) adds features such as `thinking_level`, `media_resolution`, and structured output tooling.

**Accessing Grounding Metadata:**

```typescript
// After receiving the streaming response with requestId
const metadataResponse = await fetch(
  `/prompt-metadata?requestId=${requestId}`,
  { method: 'GET' }
);
const metadata = await metadataResponse.json();

// metadata may contain:
// - groundingMetadata: { webSearchQueries: [...], ... }
// - urlContextMetadata: { ... }
// - usageMetadata: { promptTokenCount, candidatesTokenCount, totalTokenCount }
```

---

## Complete Examples

### Example 1: Image Analysis with Web Search

```typescript
// Ask GPT-5.5 to analyze an image and search for context
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "What building is this? Search for its history.",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "gpt-5.5",
    userId: userHash,
    chatId: chatId,
    images: [
      { url: "data:image/jpeg;base64,...", detail: "high" }
    ],
    tools: ["web_search"]
  })
});
```

### Example 2: PDF Analysis with Claude

```typescript
// Analyze a PDF document with Claude
const pdfBase64 = await fileToBase64(pdfFile);

const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "Review this contract and highlight any unusual clauses",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "claude-sonnet-4-6",
    userId: userHash,
    chatId: chatId,
    pdfs: [
      { base64: pdfBase64, fileName: "contract.pdf" }
    ]
  })
});
```

### Example 3: Multi-Image Comparison with Grok

```typescript
// Compare multiple images with Grok-4.1 and web search
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "Compare these product designs and search for similar products",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "grok-4-1-fast-reasoning",
    userId: userHash,
    chatId: chatId,
    images: [
      { url: "data:image/png;base64,...", detail: "auto" },
      { url: "data:image/png;base64,...", detail: "auto" }
    ],
    tools: ["web_search"]
  })
});
```

### Example 4: Gemini with URL Grounding

```typescript
// Use Gemini with specific URLs and web search
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "Summarize the key points from these research papers and find related work",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "gemini-3.1-pro-preview",
    userId: userHash,
    chatId: chatId,
    urls: [
      "https://arxiv.org/abs/2301.00001",
      "https://arxiv.org/abs/2302.00002"
    ],
    tools: ["web_search"]
  })
});
```

You can also replace `modelId` with `gemini-3.1-pro-preview`; the streaming metadata stays the same.

### Example 5: Handling Streaming Response

```typescript
async function streamPrompt(requestBody: any) {
  const response = await fetch('/prompt', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(requestBody)
  });

  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error || 'Request failed');
  }

  const reader = response.body?.getReader();
  const decoder = new TextDecoder();
  
  let piiParameters = {};
  let assistantMessageId = '';
  let jobId = '';
  let requestId = '';
  let fullText = '';
  
    while (true) {
      const { done, value } = await reader!.read();
      if (done) break;
      
      const chunk = decoder.decode(value);
    const lines = chunk.split('\n').filter(line => line.trim());
    
    for (const line of lines) {
      try {
        const data = JSON.parse(line);
        
        // First line: metadata
        if (data.piiParameters) {
          piiParameters = data.piiParameters;
          assistantMessageId = data.assistantMessageId;
          jobId = data.jobId;
          requestId = data.requestId;
          console.log('Stream started:', { assistantMessageId, jobId, requestId });
        }
        
        // Text chunks
        if (data.w) {
          const words = data.w.join(' ');
          fullText += words;
          console.log('Received:', words);
        }
        
        // Still working notification
        if (data.status === 'stillWorking') {
          console.log(`Still working... TTFT: ${data.ttftMs}ms`);
        }
        
        // Completion
        if (data.complete) {
          console.log('Stream complete');
          if (data.limitReached) {
            console.warn('Budget limit reached');
          }
          console.log('Full message:', fullText);
          
          // For Gemini: fetch grounding metadata
          if (requestId && requestBody.modelId.startsWith('gemini')) {
            const metadataRes = await fetch(`/prompt-metadata?requestId=${requestId}`);
            const metadata = await metadataRes.json();
            console.log('Grounding metadata:', metadata);
          }
        }
        
        // Error
        if (data.error) {
          console.error('Stream error:', data.error);
          throw new Error(data.error.message);
        }
      } catch (e) {
        console.error('Failed to parse NDJSON line:', e);
      }
    }
  }
  
  return fullText;
}
```

### Stopping early

As soon as the backend sends the final `{ complete: true }` indicator (with optional `limitReached`), cancel the reader, immediately mark the request as done in your UI state, then return so the frontend reflects the finished status without waiting for any remaining bytes to drain. A tiny helper looks like:

```ts
if (data.complete) {
  reader?.cancel();
  setIsStreaming(false); // flip whatever flag drives your “streaming” spinner
  markRequestDone();     // update the UI results/limit badge right away
  return fullText;
}
```

That keeps the UI responsive and lets the caller show the stop/limit badge as soon as the server reports it.

---

## Error Handling

### Common Error Codes

| Error Code | HTTP Status | Reason | Solution |
|------------|-------------|--------|----------|
| `MODEL_NOT_VISION_CAPABLE` | 400 | Model doesn't support images | Use gpt-5.5, gpt-5.4, claude-sonnet-4-6, grok-4-1-fast-reasoning, or gemini-* |
| `MODEL_NOT_PDF_CAPABLE` | 400 | Model doesn't support PDFs | Use gpt-5.5, gpt-5.4, claude-sonnet-4-6, claude-opus-4-7, grok-4-1-fast-reasoning, or gemini-3.1-pro-preview |
| `TOO_MANY_IMAGES` | 400 | More than 5 images | Reduce to 5 or fewer images |
| `TOO_MANY_PDFS` | 400 | More than 3 PDFs | Reduce to 3 or fewer PDFs |
| `IMAGE_URL_INVALID_SCHEME` | 400 | URL not `data:` or `https:` | Use only data URLs or HTTPS URLs |
| `IMAGE_URL_TOO_LONG` | 400 | HTTPS URL > 8192 chars | Use shorter URL or convert to data URL |
| `UNSUPPORTED_IMAGE_TYPE` | 400 | Image can't be decoded for redaction (for example HEIC, SVG, or a data URL that isn't base64) | Send PNG, JPEG, WebP, or GIF |
| `IMAGE_DATA_URL_TOO_LARGE` | 400 | Data URL > ~1.5 MiB decoded | Compress image or reduce resolution |
| `INVALID_PDF_ITEM` | 400 | PDF item malformed | Ensure `{base64: string}` format |
| `PDF_TOO_LARGE` | 413 | PDF > 32 MiB (Anthropic) | Reduce file size or split document |
| `PDF_TOO_MANY_PAGES` | 413 | PDF > 100 pages (Anthropic) | Split into multiple PDFs |
| `PDFS_TOO_LARGE` | 413 | Combined PDFs > 35 MiB | Reduce total payload size |
| `PDFS_NOT_ARRAY` | 400 | `pdfs` field not an array | Use `pdfs: [...]` format |
| `PDF_REDACTION_FAILED` | 500 | PII redaction failed | Contact support; PDF cannot be processed |
| `PDF_METADATA_SCRUB_FAILED` | 400 | PDF redaction was skipped, but the PDF needs a password to open or is malformed, so its metadata cannot be removed | Remove the password or re-export the PDF |

### Error Response Format

```typescript
interface ErrorResponse {
  error: string;
  code?: string;
  extra?: Record<string, any>;
}
```

### Example Error Handling

```typescript
async function safePromptRequest(requestBody: any) {
  try {
    const response = await fetch('/prompt', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(requestBody)
    });
    
    if (!response.ok) {
      const errorData = await response.json();
      
      switch (errorData.code) {
        case 'MODEL_NOT_VISION_CAPABLE':
          console.error('This model does not support images');
          // Suggest switching to gpt-5.5 or claude-sonnet-4-6
          break;
          
        case 'MODEL_NOT_PDF_CAPABLE':
          console.error('This model does not support PDFs');
          // Suggest switching to gpt-5.5 or claude-sonnet-4-6
          break;
          
        case 'TOO_MANY_IMAGES':
          console.error('Too many images. Maximum is 5.');
          break;
          
        case 'IMAGE_DATA_URL_TOO_LARGE':
          console.error('Image too large. Compress or reduce resolution.');
          break;
          
        case 'PDF_TOO_LARGE':
          console.error(`PDF too large. Max: ${errorData.extra?.limitBytes || 32} MB`);
          break;
          
        default:
          console.error('Request failed:', errorData.error);
      }
      
      throw new Error(errorData.error);
    }
    
    return response;
  } catch (error) {
    console.error('Network or parse error:', error);
    throw error;
  }
}
```

### Mid-Stream Errors

The streaming response may also include errors:

```typescript
// During NDJSON streaming:
// Stream error:
{
  "error": {
    "code": "OPENAI_STREAM_ERROR",
    "message": "Connection lost"
  }
}
```

### Validation Before Sending

```typescript
function validateImageRequest(images: Array<{url: string}>) {
  if (images.length > 5) {
    throw new Error('Maximum 5 images allowed');
  }
  
  for (const img of images) {
    const url = img.url;
    
    // Check URL scheme
    if (!url.startsWith('data:') && !url.startsWith('https://')) {
      throw new Error('Image URLs must be data: or https: schemes');
    }
    
    // Check HTTPS URL length
    if (url.startsWith('https://') && url.length > 8192) {
      throw new Error('HTTPS URL too long (max 8192 characters)');
    }
    
    // Estimate data URL size
    if (url.startsWith('data:')) {
      const base64Part = url.split(',')[1] || '';
      const estimatedBytes = (base64Part.length * 3) / 4;
      if (estimatedBytes > 1.5 * 1024 * 1024) {
        throw new Error('Image data URL too large (~1.5 MiB limit)');
      }
    }
  }
}

function validatePDFRequest(pdfs: Array<{base64: string}>) {
  if (pdfs.length > 3) {
    throw new Error('Maximum 3 PDFs allowed');
  }
  
  let totalBytes = 0;
  for (const pdf of pdfs) {
    const estimatedBytes = (pdf.base64.length * 3) / 4;
    totalBytes += estimatedBytes;
    
    if (estimatedBytes > 32 * 1024 * 1024) {
      throw new Error('PDF too large (32 MiB limit per file)');
    }
  }
  
  if (totalBytes > 35 * 1024 * 1024) {
    throw new Error('Combined PDFs too large (35 MiB total limit)');
  }
}
```

---

## Additional Notes

### Model Selection Guide

**For image analysis:**
- **General vision tasks**: `gpt-5.5`, `gpt-5.4`, `claude-sonnet-4-6`, or `gemini-3.1-pro-preview`
- **Fast image analysis**: `gemini-3.1-pro-preview`
- **With X/Twitter search**: `grok-4-1-fast-reasoning`

**For PDF analysis:**
- **Best choice**: `claude-sonnet-4-6` (native PDF support, up to 100 pages)
- **Quick preview** (≤8 pages): `grok-4-1-fast-reasoning`
- **OpenAI**: `gpt-5.5` and `gpt-5.4` support native PDF analysis
- **Higher-effort OpenAI reasoning**: use `gpt-5.5` or `gpt-5.4` with `reasoning.effort: "high"`

**For web search:**
- **General web search**: `grok-4-1-fast-reasoning` plus OpenAI/Gemini/Claude
- **X/Twitter search**: `grok-4-1-fast-reasoning` only
- **URL grounding**: `gemini-3.1-pro-preview`

### Performance Tips

1. **Image optimization**: Compress images before encoding to base64 to reduce payload size
2. **Use detail levels wisely**: `"low"` detail is faster and cheaper for simple tasks
3. **PDF size**: For large PDFs with Claude, consider splitting into multiple requests
4. **HTTPS vs data URLs**: HTTPS URLs reduce request size but require server to fetch

### Security Notes

- **PII Redaction**: By default, all text, PDFs, and images are redacted for PII using Microsoft Presidio
- **User Control**: Users can control PII redaction behavior using the `skipPiiRedaction` parameter
- **Granular Control**: Users can choose to skip redaction for text, PDFs, and/or images independently
- **TEE Security**: No file upload to client-side storage; all processing happens in TEE enclave

---

## Support

For issues or questions:
1. Check error codes in this guide
2. Validate request format against examples
3. Ensure model supports the requested feature (see Quick Reference table)
4. Contact backend team for server-side issues

**Last Updated**: November 2025
