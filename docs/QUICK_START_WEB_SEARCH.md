# Quick Start: Web Search

## TL;DR

✅ **Web search is already enabled!** Just send this from your frontend:

```javascript
{
  "message": "What are the latest AI developments?",
  "model": "claude-sonnet-4-5",
  "tools": ["web_search"]  // <-- Add this line
}
```

That's it! 🎉

## One-Time Setup

1. **Verify Model ID** (Important!)

Open `models.py` and check line 100:
```python
"id": "claude-3-7-sonnet-20250219",  # Update if needed
```

Visit https://docs.anthropic.com/en/docs/about-claude/models to get the latest model ID.

2. **Check API Key**

```bash
echo $CLAUDE_API_KEY
```

If not set:
```bash
export CLAUDE_API_KEY='sk-ant-api-...'
```

## Test It

```bash
# Simple test
python3 example_web_search.py

# Or via curl
curl -X POST http://localhost:5000/api/prompt \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -d '{"message": "What happened today?", "model": "claude-sonnet-4-5", "tools": ["web_search"]}'
```

## How It Works

```
Your Frontend
    ↓ sends: tools: ["web_search"]
app.py
    ↓ normalizes to: [{"type": "web_search"}]
ai_functions.py
    ↓ converts to: [{"type": "web_search_20250305", ...}]
Anthropic API
    ↓ searches the web automatically
    ↓ incorporates results into response
Your Frontend
    ✓ receives answer with current information
```

## Do NOT Do This

❌ You do **NOT** need to:
- Set up Google Custom Search API
- Implement `perform_web_search()` function
- Handle tool use loops manually
- Pay for separate search APIs

✅ Anthropic handles everything automatically!

## Full Documentation

- **Complete setup:** `WEB_SEARCH_SETUP_COMPLETE.md`
- **Detailed guide:** `md/WEB_SEARCH_GUIDE.md`
- **Example code:** `example_web_search.py`

## Need Help?

Check the logs:
```bash
tail -f server.log
```

Look for errors related to:
- Model ID (invalid model)
- API key (authentication failed)
- Tools parameter (malformed request)

---

**That's all! Your web search is ready to use! 🚀**

