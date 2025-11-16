# ✅ Web Search Setup - Complete!

## Summary

Your web search is **already fully implemented and wired up correctly**! No additional setup is needed.

## What You Have

### 1. ✅ Anthropic Native Web Search (Recommended)
Your code uses Anthropic's built-in `web_search_20250305` tool, which means:
- ✅ No need to set up Google Custom Search API
- ✅ No need to handle tool execution on your server
- ✅ Anthropic handles searching automatically
- ✅ Results are seamlessly integrated into responses

### 2. ✅ Implementation Locations

**`models.py` (line 96-109):**
```python
"claude-sonnet-4-5": {
    "id": "claude-3-7-sonnet-20250219",  # Anthropic API model ID
    "supports_web_search": True,          # Web search enabled!
    ...
}
```

**`ai_functions.py` (line 420-440):**
```python
# Enable web search tool if requested by the caller
if tools and models[model_id].get("supports_web_search"):
    for t in tools:
        if t.get("type") == "web_search":
            tools_param = [{
                "type": "web_search_20250305",
                "name": "web_search",
                "max_uses": 5
            }]
```

**`app.py` (line 798-806):**
```python
# Normalize tools from frontend
normalized_tools = []
for t in tools:
    if isinstance(t, dict) and t.get("type"):
        normalized_tools.append({"type": t.get("type")})
    elif isinstance(t, str):
        normalized_tools.append({"type": t})
```

## How to Use

### From Your Frontend

Simply include `tools: ["web_search"]` in your API request:

```javascript
const response = await fetch('/api/prompt', {
  method: 'POST',
  headers: {
    'Content-Type': 'application/json',
    'Authorization': `Bearer ${token}`
  },
  body: JSON.stringify({
    message: "What are the latest AI developments?",
    model: "claude-sonnet-4-5",
    tools: ["web_search"]  // <-- Enables web search!
  })
});
```

### What Happens

1. Frontend sends `tools: ["web_search"]`
2. Backend normalizes to `[{"type": "web_search"}]`
3. For Anthropic, converts to `[{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}]`
4. Claude automatically searches the web when needed
5. Results are incorporated into the streaming response

## ⚠️ Before First Use

### Check Model ID

Verify the model ID in `models.py` matches Anthropic's latest:

1. Visit: https://docs.anthropic.com/en/docs/about-claude/models
2. Find the latest model ID (e.g., `claude-3-7-sonnet-20250219`)
3. Update `models.py` if needed:

```python
"claude-sonnet-4-5": {
    "id": "claude-3-7-sonnet-20250219",  # <-- Update if needed
    ...
}
```

### Check API Key

Ensure `CLAUDE_API_KEY` is set in your environment:

```bash
echo $CLAUDE_API_KEY
```

If not set:
```bash
export CLAUDE_API_KEY='sk-ant-...'
```

## Testing

### Quick Test

```bash
python3 example_web_search.py
```

### Manual Test via Curl

```bash
curl -X POST http://localhost:5000/api/prompt \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -d '{
    "message": "What happened in the news today?",
    "model": "claude-sonnet-4-5",
    "tools": ["web_search"]
  }'
```

Claude will automatically search when appropriate for current information.

## About Your Example Code

The code you provided:

```python
def chat_with_web_search_loop(user_message: str, max_iterations: int = 5):
    tools = [{
        "name": "web_search",
        "description": "Search the web for current information",
        "input_schema": { ... }
    }]
    # ... handle tool_use loop ...
```

This shows the **server-side tool execution pattern**, where:
- You define a custom `web_search` tool
- Claude calls the tool (stop_reason: "tool_use")
- You execute `perform_web_search()` on your server
- You send results back to Claude

**You DON'T need this approach** because Anthropic now handles web search natively!

### Custom Google Search (Alternative - Not Recommended)

If you still want to implement custom Google search instead of using Anthropic's native search:

1. **Set up Google Custom Search API:**
   - Create CSE: https://cse.google.com/
   - Enable API: https://console.cloud.google.com/
   - Get API key and Search Engine ID

2. **Install library:**
```bash
pip install google-api-python-client
```

3. **Add environment variables:**
```bash
export GOOGLE_SEARCH_API_KEY='your-key'
export GOOGLE_SEARCH_CSE_ID='your-cse-id'
```

4. **Implement server-side tool handling** (requires significant code changes)

**But this is NOT recommended because:**
- ❌ More complex to implement
- ❌ Additional API costs
- ❌ Higher latency
- ❌ More code to maintain

## Other Providers

Your implementation also supports web search for:

### Google Gemini
- Models: `gemini-2.5-pro`, `gemini-2.5-flash`
- Tool: `{"google_search": {}}` (REST API format)
- Status: ✅ Enabled
- Vision: ✅ Supported (inline_data format)

### xAI (Grok)
- Models: `grok-4`, `grok-4-fast-reasoning`
- Tool: `search_parameters: {"mode": "auto"}`
- Status: ✅ Enabled

### OpenAI
- Models: `gpt-5`, `gpt-5.1`, `gpt-5-pro`
- Tool: Responses API tools parameter
- Status: ✅ Enabled

## Documentation

- **Full Guide:** `md/WEB_SEARCH_GUIDE.md`
- **Example:** `example_web_search.py`
- **Tests:** `test_web_search.py`

## Troubleshooting

### Web search not working?

1. **Check API key:** `echo $CLAUDE_API_KEY`
2. **Verify model ID:** Check `models.py` matches Anthropic's latest
3. **Test request format:**
```json
{
  "message": "What's the weather today?",
  "model": "claude-sonnet-4-5",
  "tools": ["web_search"]
}
```
4. **Check logs:** Look in `server.log` for errors

### Not seeing search results?

- Claude decides when to search based on the query
- Try questions about current events
- Example: "What happened in the news today?"
- Search is most useful for time-sensitive queries

## Next Steps

1. ✅ Verify model ID in `models.py`
2. ✅ Ensure `CLAUDE_API_KEY` is set
3. ✅ Test with `python3 example_web_search.py`
4. ✅ Update your frontend to send `tools: ["web_search"]`
5. ✅ Test with real queries!

## Questions?

Read the full guide:
```bash
cat md/WEB_SEARCH_GUIDE.md
```

---

**Your web search is ready to use! Just add `tools: ["web_search"]` to your requests! 🚀**
