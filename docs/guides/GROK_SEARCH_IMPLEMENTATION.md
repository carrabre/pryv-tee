# Grok Search Implementation

## ✅ Implementation Complete

Grok models (grok-4 and grok-4-fast-reasoning) now use xAI's **Responses API** with separate `web_search` and `x_search` tools, exactly as shown in official xAI documentation.

## What Changed

### 1. `ai_functions.py` - Streaming Function
**Location:** `stream_ai_response()` - lines 725-831

**Changed from Chat Completions to Responses API:**
```python
# OLD: Chat Completions API
with ai.chat.completions.stream(**stream_kwargs) as stream:
    for event in stream:
        if event.type == "content.delta":
            buffer += event.delta

# NEW: Responses API with tools
stream_kwargs["tools"] = [{"type": "web_search"}, {"type": "x_search"}]
with ai.responses.stream(**stream_kwargs) as stream:
    for event in stream:
        evt_type = getattr(event, "type", None)
        if evt_type in ("response.output_text.delta", "output_text.delta"):
            delta_text = getattr(event, "delta", "") or ""
            buffer += delta_text
```

### 2. `ai_functions.py` - Non-Streaming Function
**Location:** `get_ai_response()` - lines 913-978

**Changed from Chat Completions to Responses API:**
```python
# OLD: Chat Completions API
completion = ai.chat.completions.create(**xai_kwargs)
response_text = completion.choices[0].message.content

# NEW: Responses API with tools
create_kwargs["tools"] = [{"type": "web_search"}, {"type": "x_search"}]
response = ai.responses.create(**create_kwargs)
response_text = getattr(response, "output_text", None) or ""
```

### 3. `models.py` - Documentation
Added comments clarifying which models support Responses API search tools:
- ✅ `grok-4` - Supports `web_search` + `x_search` via Responses API
- ✅ `grok-4-1-fast-reasoning` - Supports `web_search` + `x_search` via Responses API
- ✅ `grok-4-fast-reasoning` - Supports `web_search` + `x_search` via Responses API

## How It Works

When the search flag is enabled:

1. **Frontend Request:**
```json
{
  "message": "What are the latest posts from @elonmusk about xAI?",
  "model": "grok-4",
  "tools": ["web_search"]
}
```

2. **Backend Processing:**
   - Receives `tools: ["web_search"]`
   - Normalizes to `[{"type": "web_search"}]` in `app.py`
   - Converts to `[{"type": "web_search"}, {"type": "x_search"}]` for xAI models in `ai_functions.py`

3. **xAI API Call:**
   - Uses **Responses API** endpoint (`/v1/responses`)
   - Passes tools: `[{"type": "web_search"}, {"type": "x_search"}]`
   - Grok autonomously decides which tool(s) to use based on the query

4. **Response:**
   - Grok autonomously decides which tools to use based on the query
   - Results are seamlessly integrated into the response
   - Citations may be available (see xAI docs for citation handling)

## Supported Models

### With Search Tools:
- **grok-4** - Reasoning model with `web_search` + `x_search` (Responses API)
- **grok-4-1-fast-reasoning** - Reasoning model with `web_search` + `x_search` (Responses API)
- **grok-4-fast-reasoning** - Fast reasoning model with `web_search` + `x_search` (Responses API)

## Testing

### Test Web Search:
```bash
curl -X POST http://localhost:5000/api/prompt \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -d '{
    "message": "What are the latest developments in AI?",
    "model": "grok-4",
    "tools": ["web_search"]
  }'
```

### Test X Search:
```bash
curl -X POST http://localhost:5000/api/prompt \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -d '{
    "message": "What are @elonmusk recent tweets about xAI?",
    "model": "grok-4",
    "tools": ["web_search"]
  }'
```

**Note:** Both `web_search` and `x_search` tools are enabled when search is requested, allowing Grok to autonomously choose which tool(s) to use.

## Benefits

1. **Separate Tools:** Independent `web_search` and `x_search` tools
2. **Official API:** Uses xAI's recommended Responses API approach
3. **Citations & Metadata:** Access to search citations and sources
4. **Autonomous Selection:** Grok decides which tool(s) to use per query
5. **Future-Proof:** Matches official xAI documentation exactly

## Important Notes

### API Implementation

This implementation uses **xAI's Responses API** (`ai.responses`) which:
- **Endpoint:** `/v1/responses` (not Chat Completions)
- **Tools:** `[{"type": "web_search"}, {"type": "x_search"}]`
- **Format:** Matches official xAI documentation

**Example from xAI docs:**
```python
payload = {
    "model": "grok-4-fast",
    "input": [{"role": "user", "content": "What are the latest updates from xAI?"}],
    "tools": [
        {"type": "web_search"},
        {"type": "x_search"}
    ]
}
```

**This is exactly what we're doing now!**

### Advanced Search Filters (Future Enhancement)

The xAI API supports advanced search filters that can be added:

**Web Search Filters:**
- `allowed_domains` / `excluded_domains` - Limit search to specific domains
- `enable_image_understanding` - Analyze images found during search

**X Search Filters:**
- `allowed_x_handles` / `excluded_x_handles` - Filter by X handles
- `from_date` / `to_date` - Date range filtering
- `enable_image_understanding` - Analyze images in X posts
- `enable_video_understanding` - Analyze videos in X posts

See the [xAI Search Tools Documentation](https://docs.x.ai/docs/guides/search) for implementation details.

## Troubleshooting

### Search not working?
1. **Check API Key:** Ensure `XAI_API_KEY` environment variable is set
2. **Verify Model:** Only grok-4 and grok-4-fast-reasoning support search
3. **Check Request Format:** Tools must be an array: `["web_search"]`

### X Search not returning results?
1. **Verify X Search Access:** Ensure your xAI account has X Search API access
2. **Check Query:** Try queries that explicitly mention X users or topics
3. **Review Logs:** Look for tool usage in server logs

## References

- [xAI Search Tools Documentation](https://docs.x.ai/docs/guides/search)
- [xAI Responses API](https://docs.x.ai/docs)
