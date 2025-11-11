# Gemini Streaming: Frontend Integration Guide

**Audience:** Frontend developers integrating with Google Gemini models (gemini-2.5-flash, gemini-2.5-pro, etc.)

This guide explains how to handle Gemini-specific streaming responses and metadata.

---

## Overview

Gemini models follow the same NDJSON streaming format as other providers, but include additional metadata fields that provide grounding information, web search queries, and token usage statistics.

### Key Differences from Other Providers

1. **Grounding Metadata**: When Gemini performs web searches or uses grounding, metadata is included
2. **Token Usage**: Detailed token counts are provided in the completion payload
3. **Web Search Queries**: The actual search queries Gemini used are accessible
4. **URL Context**: If URLs were provided, metadata about their usage is included

---

## Request Format

### Basic Request (POST /prompt)

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "What are the latest developments in AI?",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "gemini-2.5-flash",
    userId: userHash,
    chatId: chatId
  })
});
```

### With Web Search/Grounding

Gemini automatically performs web searches when appropriate. No special `tools` parameter is needed - grounding is built into Gemini models.

```typescript
// Gemini will automatically search the web if needed
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "What happened in the news today?",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "gemini-2.5-flash",
    userId: userHash,
    chatId: chatId
  })
});
```

### With URL Context

Gemini can use external URLs as context:

```typescript
const response = await fetch('/prompt', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    message: {
      id: crypto.randomUUID(),
      content: "Summarize the main points from these articles",
      role: "user",
      createdAt: Date.now()
    },
    modelId: "gemini-2.5-pro",
    userId: userHash,
    chatId: chatId,
    urls: [
      "https://example.com/article1",
      "https://example.com/article2"
    ]
  })
});
```

---

## Response Format

### NDJSON Stream Structure

The response is a stream of newline-delimited JSON objects:

#### 1. First Line (Initialization)
```json
{
  "piiParameters": {},
  "assistantMessageId": "uuid",
  "requestId": "uuid"
}
```

#### 2. Text Chunks (Multiple Lines)
```json
{ "w": ["Here", "are", "some"], "requestId": "uuid" }
{ "w": ["streaming", "words"], "requestId": "uuid" }
```

#### 3. Optional: Still Working Indicator
If TTFT exceeds ~10 seconds:
```json
{
  "status": "stillWorking",
  "ttftMs": 10234,
  "requestId": "uuid"
}
```

#### 4. Final Line (Completion) - **GEMINI-SPECIFIC**
```json
{
  "complete": true,
  "assistantMessage": {
    "id": "uuid",
    "content": "Full response text...",
    "role": "assistant",
    "createdAt": 1234567890
  },
  "limitReached": false,
  "requestId": "uuid",
  "geminiMetadata": {
    "groundingMetadata": {
      "webSearchQueries": ["latest AI developments 2025"],
      "groundingSupports": [...],
      "searchEntryPoint": {...}
    },
    "usageMetadata": {
      "promptTokenCount": 15,
      "candidatesTokenCount": 247,
      "totalTokenCount": 262
    },
    "urlContextMetadata": {...}
  }
}
```

---

## Handling the Stream

### TypeScript Example

```typescript
interface StreamChunk {
  // Initialization
  piiParameters?: Record<string, string>;
  assistantMessageId?: string;
  
  // Streaming text
  w?: string[];
  
  // Status updates
  status?: "stillWorking";
  ttftMs?: number;
  
  // Completion (Gemini-specific)
  complete?: boolean;
  assistantMessage?: {
    id: string;
    content: string;
    role: "assistant";
    createdAt: number;
  };
  geminiMetadata?: {
    groundingMetadata?: {
      webSearchQueries?: string[];
      groundingSupports?: any[];
      searchEntryPoint?: any;
    };
    usageMetadata?: {
      promptTokenCount: number;
      candidatesTokenCount: number;
      totalTokenCount: number;
    };
    urlContextMetadata?: any;
  };
  
  // Error
  error?: {
    code: string;
    message: string;
  };
  
  // Always present
  requestId: string;
}

async function streamGeminiResponse(
  prompt: string,
  modelId: string,
  userId: string,
  chatId: string
) {
  const response = await fetch('/prompt', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      message: {
        id: crypto.randomUUID(),
        content: prompt,
        role: "user",
        createdAt: Date.now()
      },
      modelId,
      userId,
      chatId
    })
  });

  const reader = response.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split('\n');
    buffer = lines.pop() || ''; // Keep incomplete line in buffer

    for (const line of lines) {
      if (!line.trim()) continue;

      const chunk: StreamChunk = JSON.parse(line);

      // Handle streaming text
      if (chunk.w) {
        displayWords(chunk.w);
      }

      // Handle completion with Gemini metadata
      if (chunk.complete) {
        console.log('Response complete!');
        
        if (chunk.geminiMetadata) {
          handleGeminiMetadata(chunk.geminiMetadata);
        }
      }

      // Handle errors
      if (chunk.error) {
        console.error('Stream error:', chunk.error);
      }
    }
  }
}

function handleGeminiMetadata(metadata: any) {
  // Display search queries if available
  if (metadata.groundingMetadata?.webSearchQueries) {
    console.log('Gemini searched for:', 
      metadata.groundingMetadata.webSearchQueries
    );
    displaySearchQueries(metadata.groundingMetadata.webSearchQueries);
  }

  // Show token usage
  if (metadata.usageMetadata) {
    console.log('Token usage:', {
      prompt: metadata.usageMetadata.promptTokenCount,
      response: metadata.usageMetadata.candidatesTokenCount,
      total: metadata.usageMetadata.totalTokenCount
    });
  }

  // Handle grounding supports (citations, sources)
  if (metadata.groundingMetadata?.groundingSupports) {
    displaySources(metadata.groundingMetadata.groundingSupports);
  }
}
```

---

## Gemini Metadata Fields

### `geminiMetadata.groundingMetadata`

Contains information about web searches and grounding:

```typescript
{
  "webSearchQueries": string[];        // Search queries Gemini used
  "groundingSupports": Array<{         // Citations and sources
    "segment": { startIndex: number; endIndex: number };
    "groundingChunkIndices": number[];
    "confidenceScores": number[];
  }>;
  "searchEntryPoint": {                // Search UI entry point
    "renderedContent": string;         // HTML for search widget
  };
}
```

**Use cases:**
- Show users what Gemini searched for
- Display source citations
- Render search entry points in your UI

### `geminiMetadata.usageMetadata`

Token usage statistics:

```typescript
{
  "promptTokenCount": number;          // Input tokens
  "candidatesTokenCount": number;      // Output tokens
  "totalTokenCount": number;           // Total tokens
}
```

**Use cases:**
- Display token counts to users
- Track usage for billing/analytics
- Optimize prompts based on token consumption

### `geminiMetadata.urlContextMetadata`

Information about URL context usage (when `urls` array is provided):

```typescript
{
  // Structure varies based on Gemini's response
  // Contains metadata about how URLs were processed
}
```

---

## Alternative: Fetching Metadata Separately

For compatibility with older clients, metadata can also be fetched via a separate endpoint:

```typescript
// After receiving the completion with requestId
const metadataResponse = await fetch(
  `/prompt/metadata?requestId=${requestId}`,
  { method: 'GET' }
);

const geminiMetadata = await metadataResponse.json();
// Same structure as geminiMetadata field above
```

**Note:** 
- Metadata is cached for 10 minutes
- Recommended to use inline `geminiMetadata` from completion payload instead
- Separate endpoint useful for retry scenarios or delayed rendering

---

## Best Practices

### 1. Check Provider Before Expecting Metadata

```typescript
const isGemini = modelId.startsWith('gemini-');

if (chunk.complete) {
  if (isGemini && chunk.geminiMetadata) {
    handleGeminiMetadata(chunk.geminiMetadata);
  }
}
```

### 2. Handle Missing Metadata Gracefully

Not all Gemini responses include grounding metadata:

```typescript
if (chunk.geminiMetadata?.groundingMetadata?.webSearchQueries) {
  // Only show search queries if they exist
  displaySearchQueries(
    chunk.geminiMetadata.groundingMetadata.webSearchQueries
  );
}
```

### 3. Display Token Usage for Transparency

```typescript
if (chunk.geminiMetadata?.usageMetadata) {
  const { promptTokenCount, candidatesTokenCount } = 
    chunk.geminiMetadata.usageMetadata;
  
  showTokenCount(`${promptTokenCount} → ${candidatesTokenCount}`);
}
```

### 4. Progressive Enhancement for Search Queries

Show search queries as "thinking" indicators:

```typescript
// When you detect Gemini is being used
if (isGemini) {
  showThinkingIndicator("Searching the web...");
}

// On completion
if (chunk.geminiMetadata?.groundingMetadata?.webSearchQueries) {
  updateThinkingIndicator(
    `Searched: ${chunk.geminiMetadata.groundingMetadata.webSearchQueries.join(', ')}`
  );
}
```

---

## Error Handling

### Common Error Scenarios

```typescript
if (chunk.error) {
  switch (chunk.error.code) {
    case 'OPENAI_STREAM_ERROR':
      // Generic streaming error
      showError('Streaming interrupted. Please try again.');
      break;
      
    case 'OPENAI_RATE_LIMIT':
      // Rate limit (429)
      showError('Rate limit reached. Please wait and retry.');
      break;
      
    case 'UPSTREAM_TIMEOUT':
      // Timeout
      showError('Request timed out. Please try again.');
      break;
      
    default:
      showError(`Error: ${chunk.error.message}`);
  }
}
```

---

## Complete React Example

```tsx
import { useState, useCallback } from 'react';

interface GeminiMetadata {
  groundingMetadata?: {
    webSearchQueries?: string[];
    groundingSupports?: any[];
  };
  usageMetadata?: {
    promptTokenCount: number;
    candidatesTokenCount: number;
    totalTokenCount: number;
  };
}

export function GeminiChat({ modelId, userId, chatId }) {
  const [response, setResponse] = useState('');
  const [searchQueries, setSearchQueries] = useState<string[]>([]);
  const [tokenUsage, setTokenUsage] = useState<any>(null);
  const [isStreaming, setIsStreaming] = useState(false);

  const sendPrompt = useCallback(async (prompt: string) => {
    setIsStreaming(true);
    setResponse('');
    setSearchQueries([]);
    setTokenUsage(null);

    const res = await fetch('/prompt', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        message: {
          id: crypto.randomUUID(),
          content: prompt,
          role: 'user',
          createdAt: Date.now()
        },
        modelId,
        userId,
        chatId
      })
    });

    const reader = res.body!.getReader();
    const decoder = new TextDecoder();
    let buffer = '';

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop() || '';

      for (const line of lines) {
        if (!line.trim()) continue;
        const chunk = JSON.parse(line);

        if (chunk.w) {
          setResponse(prev => prev + ' ' + chunk.w.join(' '));
        }

        if (chunk.complete) {
          setIsStreaming(false);
          
          const metadata = chunk.geminiMetadata;
          if (metadata?.groundingMetadata?.webSearchQueries) {
            setSearchQueries(metadata.groundingMetadata.webSearchQueries);
          }
          if (metadata?.usageMetadata) {
            setTokenUsage(metadata.usageMetadata);
          }
        }
      }
    }
  }, [modelId, userId, chatId]);

  return (
    <div>
      <div className="response">{response}</div>
      
      {isStreaming && <div className="indicator">Streaming...</div>}
      
      {searchQueries.length > 0 && (
        <div className="searches">
          <strong>Searched:</strong> {searchQueries.join(', ')}
        </div>
      )}
      
      {tokenUsage && (
        <div className="tokens">
          Tokens: {tokenUsage.promptTokenCount} → {tokenUsage.candidatesTokenCount}
        </div>
      )}
    </div>
  );
}
```

---

## Summary

**Key Points:**

✅ Gemini uses standard NDJSON streaming format  
✅ Special `geminiMetadata` field in completion payload  
✅ Contains grounding data, search queries, and token usage  
✅ Metadata is optional - not all responses include it  
✅ Handle gracefully with optional chaining  
✅ Alternative metadata endpoint available for 10 minutes  

**Gemini-Specific Features:**

- 🔍 **Web Search Queries**: See what Gemini searched for
- 📊 **Token Usage**: Detailed input/output token counts
- 🔗 **Grounding Supports**: Source citations and confidence scores
- 🌐 **URL Context**: Metadata about provided URLs

For more information, see:
- [Main API Documentation](./README.md)
- [Frontend API Guide](./api/FRONTEND_API_GUIDE.md)

