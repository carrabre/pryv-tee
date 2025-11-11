# Frontend PII Redaction Integration Guide

## Overview

The server **automatically redacts all images and PDFs** sent through the `/prompt` endpoint. No special frontend configuration is required - redaction happens transparently on the backend.

**Key Point**: Redaction is **server-side enforced** and cannot be disabled or bypassed by the frontend.

---

## Quick Start

### Sending Images (Automatic Redaction)

Images sent to the `/prompt` endpoint are automatically redacted before being forwarded to AI providers.

#### Example: Send Image with Text Prompt

```typescript
const response = await fetch('https://your-server.com/prompt', {
  method: 'POST',
  headers: {
    'Content-Type': 'application/json',
  },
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
    images: [
      {
        url: "data:image/png;base64,iVBORw0KGgo...",  // Your image
        detail: "auto"
      }
    ]
  })
});

// Server automatically:
// 1. Detects PII in the image
// 2. Redacts with black rectangles
// 3. Blurs any faces
// 4. Sends redacted image to AI
// 5. Returns AI response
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
  attachments?: Array<{
    type: "application/pdf";
    base64: string;     // PDF as base64 (without data: prefix)
    name?: string;
  }>;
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
          url: image,  // Server will automatically redact
          detail: 'auto'
        }]
      })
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

**What the frontend should know**:

1. ✅ **No PII reaches AI providers** - Server guarantees this
2. ✅ **Redaction is mandatory** - Cannot be disabled
3. ✅ **Images not stored** - Processed in-memory only
4. ✅ **Fail-safe** - Errors reject the request, never forward unredacted

**What you should NOT do**:
- ❌ Don't try to bypass redaction
- ❌ Don't send pre-redacted images (server will re-redact)
- ❌ Don't assume unredacted images are sent

### Data Flow

```
User's Device
    ↓ (upload)
Your Server
    ↓ (automatic redaction in-memory)
AI Provider (OpenAI/Anthropic/Google)
    ↓ (AI response)
Your Server
    ↓ (stream back)
User's Device
```

**Original images never leave your server** except in redacted form.

---

## Testing

### Verify Redaction Works

Send a test image with visible PII:

```typescript
// Test image with PII
const testImage = "data:image/png;base64,...";  // Image containing email/phone

const testPayload = {
  userId: "test_user",
  chatId: "test_chat",
  modelId: "gpt-4-vision",
  message: {
    id: "test_msg",
    content: "What email address do you see?",
    role: "user",
    createdAt: Date.now()
  },
  images: [{
    url: testImage,
    detail: "high"
  }]
};

const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(testPayload)
});

// AI should respond: "I don't see any email address" or "The email is redacted"
// If AI sees the actual email, redaction failed (report immediately)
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

**Q: AI still sees PII in my image**  
A: This should never happen. If it does:
1. Check server logs for redaction errors
2. Verify Tesseract and Presidio are installed
3. Report to backend team immediately

**Q: Redaction is too aggressive**  
A: Contact backend team to adjust threshold (server-side setting)

**Q: Image upload fails**  
A: Ensure image is:
- Valid base64 data URL
- Supported format (PNG, JPEG, WebP)
- Under size limit (if any)

**Q: Slow response with images**  
A: Redaction adds 2-8 seconds processing time. Consider:
- Resizing large images before upload
- Using `detail: "low"` for simple tasks
- Showing loading indicator to user

---

## Related Documentation

- [Server-Side Implementation](./SERVER_SIDE_PII_REDACTION.md)
- [API Guide](./api/FRONTEND_API_GUIDE.md)
- [Gemini Integration](./GEMINI_FRONTEND_GUIDE.md)

---

## Summary

**For Frontend Developers**:

1. ✅ Send images normally via `/prompt` endpoint
2. ✅ Server automatically redacts all PII
3. ✅ No special frontend code needed
4. ✅ Handle errors gracefully
5. ✅ Trust the server to protect privacy

**Key Takeaway**: Redaction is **transparent and automatic**. Your frontend code doesn't change - the server handles all privacy protection.

