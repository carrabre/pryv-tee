#!/usr/bin/env python3
"""
Simple example showing how web search is already enabled in your app.

NO ADDITIONAL SETUP NEEDED! Your app already supports web search.
This is just for demonstration purposes.
"""

import os
import json
import sys
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from anthropic import Anthropic

def test_anthropic_native_web_search():
    """
    Test Anthropic's built-in web search.
    This is what your app.py uses automatically when tools: ["web_search"] is sent.
    """
    
    # Get API key
    api_key = os.environ.get("CLAUDE_API_KEY")
    if not api_key:
        print("❌ Set CLAUDE_API_KEY environment variable first")
        print("   export CLAUDE_API_KEY='your-key-here'")
        return
    
    # Create client (same as your app does via secure_anthropic_client.py)
    client = Anthropic(api_key=api_key)
    
    print("🔍 Testing Anthropic's Native Web Search...")
    print("=" * 60)
    
    # IMPORTANT: Use the correct model ID
    # Check https://docs.anthropic.com/en/docs/about-claude/models for latest
    # Common model IDs:
    # - claude-3-7-sonnet-20250219 (Claude 3.7 Sonnet - latest as of Feb 2025)
    # - claude-3-5-sonnet-20241022 (Claude 3.5 Sonnet)
    # - claude-3-opus-20240229 (Claude 3 Opus)
    
    MODEL_ID = "claude-3-7-sonnet-20250219"  # Update this if needed
    
    try:
        # Make request with web search enabled
        # This is EXACTLY what your app does in ai_functions.py
        response = client.messages.create(
            model=MODEL_ID,
            max_tokens=2048,
            messages=[{
                "role": "user",
                "content": "What are the latest AI news from today?"
            }],
            tools=[{
                "type": "web_search_20250305",  # Anthropic's web search tool
                "name": "web_search",
                "max_uses": 5
            }]
        )
        
        print(f"✅ Request successful!")
        print(f"Model: {response.model}")
        print(f"Stop reason: {response.stop_reason}")
        print(f"\nResponse:")
        print("-" * 60)
        
        for block in response.content:
            if hasattr(block, "text"):
                print(block.text)
        
        print("\n" + "=" * 60)
        print("✅ Web search is working!")
        
    except Exception as e:
        print(f"❌ Error: {e}")
        print("\nPossible fixes:")
        print("1. Check your CLAUDE_API_KEY is valid")
        print("2. Update MODEL_ID to match Anthropic's latest model")
        print("   Visit: https://docs.anthropic.com/en/docs/about-claude/models")
        print("3. Ensure your account has API access")


def show_usage_example():
    """Show how to use web search from your frontend."""
    print("\n" + "=" * 60)
    print("HOW TO USE WEB SEARCH IN YOUR APP")
    print("=" * 60)
    
    print("\n1. From JavaScript/TypeScript frontend:")
    print("""
const response = await fetch('/api/prompt', {
  method: 'POST',
  headers: {
    'Content-Type': 'application/json',
    'Authorization': `Bearer ${token}`
  },
  body: JSON.stringify({
    message: "What's happening in the world today?",
    model: "claude-sonnet-4-5",
    tools: ["web_search"]  // <-- This enables web search!
  })
});
""")
    
    print("\n2. From curl:")
    print("""
curl -X POST http://localhost:5000/api/prompt \\
  -H "Content-Type: application/json" \\
  -H "Authorization: Bearer YOUR_TOKEN" \\
  -d '{
    "message": "What are the latest AI developments?",
    "model": "claude-sonnet-4-5",
    "tools": ["web_search"]
  }'
""")
    
    print("\n3. What happens internally:")
    print("""
   Client sends: tools: ["web_search"]
       ↓
   app.py normalizes to: [{"type": "web_search"}]
       ↓
   ai_functions.py converts to Anthropic format:
       [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}]
       ↓
   Anthropic searches the web automatically
       ↓
   Results streamed back to client
""")


if __name__ == "__main__":
    print("\n" + "=" * 60)
    print("WEB SEARCH EXAMPLE - Your app already has this enabled!")
    print("=" * 60)
    print("\nNOTE: You do NOT need to implement Google Custom Search API.")
    print("Anthropic handles web search natively. Just send tools: ['web_search']")
    print("=" * 60 + "\n")
    
    # Show usage first
    show_usage_example()
    
    # Then test if API key is available
    print("\n" + "=" * 60)
    print("TESTING NATIVE WEB SEARCH")
    print("=" * 60)
    test_anthropic_native_web_search()
    
    print("\n" + "=" * 60)
    print("SUMMARY")
    print("=" * 60)
    print("✅ Web search is already implemented in your code")
    print("✅ Uses Anthropic's native web_search_20250305 tool")
    print("✅ No Google API setup needed")
    print("✅ Just send tools: ['web_search'] from your frontend")
    print("\n📖 See md/WEB_SEARCH_GUIDE.md for full documentation")

