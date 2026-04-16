# Web Search Integration Guide

## Overview

Your application **already has web search fully enabled and wired up** for Claude (Anthropic). Here's how it works and how to use it.

## ⚠️ Important: Model ID Configuration

Before using, verify the Claude model ID in `models.py` is correct:

1. Check [Anthropic's Models page](https://docs.anthropic.com/en/docs/about-claude/models) for the latest model ID
2. Common model IDs (as of early 2025):
   - `claude-sonnet-4-6` - Claude 4.6 Sonnet (latest)
   - `claude-3.5-sonnet-20241022` - Claude 3.5 Sonnet
   - `claude-opus-4-7` - Claude 4.7 Opus

3. Update `models.py` if needed:
```python
"claude-sonnet-4-6": {
    "id": "claude-sonnet-4-6",  # <-- Update this line
    ...
}
```

## Current Implementation

### ✅ What's Already Working

1. **Claude Sonnet 4.6** has web search enabled in `models.py`:
```python
"claude-sonnet-4-6": {
    "supports_web_search": True,  # Web search is enabled
    ...
}
```

2. **Anthropic's Native Web Search** is implemented in `ai_functions.py`:
   - Uses Anthropic's built-in `web_search_20250305` tool
   - Anthropic handles the searching internally (no need to call Google API yourself)
   - Results are automatically incorporated into Claude's response

3. **Tool Normalization** in `app.py`:
   - Accepts `tools: ["web_search"]` or `tools: [{"type": "web_search"}]`
   - Automatically passes to the AI provider

## How to Use

### Frontend Request Format

Send a POST request to `/api/prompt` with:

```json
{
  "message": "What are the latest developments in AI?",
  "model": "claude-sonnet-4-6",
  "tools": ["web_search"]
}
```

Or with the full format:

```json
{
  "message": "Compare the latest iPhone and Samsung flagship phones",
  "model": "claude-sonnet-4-6",
  "tools": [{"type": "web_search"}]
}
```

### What Happens

1. Your backend receives the request
2. `app.py` normalizes the tools to `[{"type": "web_search"}]`
3. `ai_functions.py` converts this to Anthropic's format: `[{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}]`
4. Claude automatically searches the web when needed
5. Results are incorporated into the response seamlessly

### Example Response

Claude will:
- Automatically determine if web search is needed
- Perform searches using Anthropic's built-in capability
- Synthesize the information into a coherent response
- Stream the results back to your client

## Code Flow

```
Client Request
    ↓
app.py: /api/prompt endpoint
    ↓
Normalize tools (line 798-806)
    ↓
stream_ai_response() (line 1086)
    ↓
ai_functions.py: stream_ai_response()
    ↓
Anthropic provider (line 420-429)
    ↓
Convert to Anthropic format:
    {"type": "web_search_20250305", ...}
    ↓
ai.messages.stream() with tools
    ↓
Stream response back to client
```

## Key Implementation Details

### In `ai_functions.py` (lines 420-440):

```python
# Enable web search tool if requested by the caller
tools_param = None
try:
    if tools and models[model_id].get("supports_web_search"):
        for t in tools:
            if (isinstance(t, dict) and t.get("type") == "web_search") or \
               (isinstance(t, str) and t == "web_search"):
                tools_param = [{
                    "type": "web_search_20250305",
                    "name": "web_search",
                    "max_uses": 5
                }]
                break
except Exception:
    tools_param = None

# ... later in stream_kwargs ...

# Only include tools when it is a non-empty list
if isinstance(tools_param, list) and tools_param:
    stream_kwargs["tools"] = tools_param

with ai.messages.stream(**stream_kwargs) as stream:
    # Stream textual deltas as they arrive
    for delta in stream.text_stream:
        buffer += delta
        # ... streaming logic ...
```

## Comparison: Native vs. Custom Implementation

### ✅ Current Approach: Anthropic's Native Web Search (Recommended)

**Pros:**
- ✅ Already implemented and working
- ✅ No additional API keys needed
- ✅ Anthropic handles search quality and reliability
- ✅ Automatic result ranking and filtering
- ✅ Seamless integration with streaming responses
- ✅ Cost included in Claude API usage

**Cons:**
- You don't control the search provider
- Limited to 5 searches per request (configurable via `max_uses`)

### ❌ Alternative: Custom Google Search (Not Recommended)

If you want to implement custom Google search (like in your example code), you would need to:

1. **Set up Google Custom Search API:**
   - Create a Custom Search Engine at https://cse.google.com/
   - Enable Custom Search API in Google Cloud Console
   - Get API key and Search Engine ID
   - Install: `pip install google-api-python-client`

2. **Add environment variables:**
```bash
GOOGLE_SEARCH_API_KEY=your_api_key
GOOGLE_SEARCH_CSE_ID=your_cse_id
```

3. **Implement server-side tool handling:**
```python
def perform_web_search(query):
    from googleapiclient.discovery import build
    service = build("customsearch", "v1", 
                   developerKey=os.environ["GOOGLE_SEARCH_API_KEY"])
    result = service.cse().list(
        q=query, 
        cx=os.environ["GOOGLE_SEARCH_CSE_ID"]
    ).execute()
    
    search_results = []
    for item in result.get('items', [])[:5]:
        search_results.append({
            'title': item['title'],
            'link': item['link'],
            'snippet': item['snippet']
        })
    return search_results
```

4. **Handle tool use loop:**
```python
# This would require significant changes to ai_functions.py
# to handle tool_use responses and provide tool_result messages
```

**Why this is NOT recommended:**
- ❌ More complex to implement
- ❌ Requires additional API costs (Google Custom Search)
- ❌ Need to handle tool use loop manually
- ❌ Adds latency (multiple round trips)
- ❌ More code to maintain

## Other Providers

Your implementation also supports web search for:

### Google Gemini
- Uses `{"google_search": {}}` tool (REST API format)
- Native Gemini web search with grounding
- Enabled for `gemini-3.1-pro-preview`
- Supports multimodal inputs (text + images)

### xAI (Grok)
- Uses `search_parameters: {"mode": "auto"}`
- Native xAI Live Search
- Enabled for `grok-4-1-fast-reasoning`

### OpenAI
- Uses Responses API tools parameter
- Enabled for `gpt-5.4`
- Optional GPT-5.4 `reasoning.effort` values: `none`, `low`, `medium`, `high`, `xhigh`

## Testing

To test web search:

1. **Via curl:**
```bash
curl -X POST http://localhost:5000/api/prompt \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -d '{
    "message": "What are the latest developments in quantum computing?",
    "model": "claude-sonnet-4-6",
    "tools": ["web_search"]
  }'
```

2. **Via your frontend:**
```javascript
const response = await fetch('/api/prompt', {
  method: 'POST',
  headers: {
    'Content-Type': 'application/json',
    'Authorization': `Bearer ${token}`
  },
  body: JSON.stringify({
    message: "What's the weather like today?",
    model: "claude-sonnet-4-6",
    tools: ["web_search"]
  })
});
```

3. **Check the response:**
   - Claude will automatically search when needed
   - Results will be incorporated into the text stream
   - Look for current information in the response

## Troubleshooting

### Web search not working?

1. **Check API key:**
```bash
echo $CLAUDE_API_KEY
```

2. **Verify model configuration:**
```python
# In Python/Flask shell:
from models import models
print(models["claude-sonnet-4-6"]["supports_web_search"])  # Should be True
```

3. **Check request format:**
   - Tools must be an array: `["web_search"]`
   - Model must support web search
   - Message must be a string

4. **Check logs:**
   - Look for "anthropic_pdf_blocks" or similar debug output
   - Check for errors in server.log

### Not seeing web search results?

- Claude decides when to search based on the query
- Try questions about current events or recent information
- Example: "What happened in the news today?"

## Summary

✅ **Your web search is already fully functional!**

- No additional setup needed
- Just send `tools: ["web_search"]` with your requests
- Claude will automatically search when appropriate
- Works seamlessly with streaming responses

**You do NOT need to:**
- ❌ Set up Google Custom Search API
- ❌ Implement server-side tool execution
- ❌ Handle tool use loops manually
- ❌ Pay for separate search API

**The example code you provided is for a different pattern** (server-side tool execution), but Anthropic now handles web search natively, which is simpler and more efficient.
