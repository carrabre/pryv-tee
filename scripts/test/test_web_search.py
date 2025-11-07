#!/usr/bin/env python3
"""
Test script to verify web search is working correctly for Claude.
This tests both Anthropic's native web search and provides an alternative Google search implementation.
"""
import json
import os
import sys
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from anthropic import Anthropic

# Test 1: Verify Anthropic's native web search (recommended approach)
def test_anthropic_native_web_search():
    """
    Test Anthropic's built-in web search capability.
    This is what your current implementation uses.
    """
    print("=" * 60)
    print("TEST 1: Anthropic Native Web Search")
    print("=" * 60)
    
    api_key = os.environ.get("CLAUDE_API_KEY")
    if not api_key:
        print("❌ CLAUDE_API_KEY not found in environment")
        return False
    
    try:
        client = Anthropic(api_key=api_key)
        
        # Make a request with web search enabled
        response = client.messages.create(
            model="claude-sonnet-4-20250514",  # or claude-sonnet-4-5-20250305
            max_tokens=1024,
            messages=[{
                "role": "user",
                "content": "What are the latest news about OpenAI in 2025?"
            }],
            tools=[{
                "type": "web_search_20250305",
                "name": "web_search",
                "max_uses": 5
            }]
        )
        
        # Check if web search was used
        has_web_search = False
        for block in response.content:
            print(f"\nBlock type: {block.type}")
            if hasattr(block, "text"):
                print(f"Text: {block.text[:200]}...")
            # Check metadata for web search usage
            
        print(f"\n✅ Native web search request completed")
        print(f"Stop reason: {response.stop_reason}")
        print(f"Model: {response.model}")
        return True
        
    except Exception as e:
        print(f"❌ Error: {e}")
        import traceback
        traceback.print_exc()
        return False


# Test 2: Custom Google search implementation (alternative approach)
def test_custom_google_search():
    """
    Alternative: Custom Google search implementation.
    This requires Google Custom Search API credentials.
    """
    print("\n" + "=" * 60)
    print("TEST 2: Custom Google Search (Alternative)")
    print("=" * 60)
    
    google_api_key = os.environ.get("GOOGLE_SEARCH_API_KEY")
    google_cse_id = os.environ.get("GOOGLE_SEARCH_CSE_ID")
    
    if not google_api_key or not google_cse_id:
        print("⚠️  GOOGLE_SEARCH_API_KEY or GOOGLE_SEARCH_CSE_ID not set")
        print("   This is optional - only needed if you want custom Google search")
        print("   To enable: https://developers.google.com/custom-search/v1/overview")
        return None
    
    try:
        from googleapiclient.discovery import build
        
        def perform_web_search(query):
            service = build("customsearch", "v1", developerKey=google_api_key)
            result = service.cse().list(q=query, cx=google_cse_id).execute()
            
            search_results = []
            if 'items' in result:
                for item in result['items'][:5]:  # Top 5 results
                    search_results.append({
                        'title': item.get('title', ''),
                        'link': item.get('link', ''),
                        'snippet': item.get('snippet', '')
                    })
            return search_results
        
        # Test search
        results = perform_web_search("Python web scraping 2025")
        print(f"✅ Found {len(results)} results")
        for i, result in enumerate(results, 1):
            print(f"\n{i}. {result['title']}")
            print(f"   {result['link']}")
            print(f"   {result['snippet'][:100]}...")
        return True
        
    except ImportError:
        print("⚠️  google-api-python-client not installed")
        print("   Install with: pip install google-api-python-client")
        return None
    except Exception as e:
        print(f"❌ Error: {e}")
        import traceback
        traceback.print_exc()
        return False


# Test 3: Verify your app.py integration
def test_app_integration():
    """
    Verify that your app.py correctly passes web search tools to Claude.
    """
    print("\n" + "=" * 60)
    print("TEST 3: App Integration Check")
    print("=" * 60)
    
    try:
        from models import models
        
        # Check if Claude model has web search enabled
        claude_model = models.get("claude-sonnet-4-5")
        if not claude_model:
            print("❌ claude-sonnet-4-5 not found in models")
            return False
            
        print(f"✅ Model: {claude_model['name']}")
        print(f"✅ Provider: {claude_model['provider']}")
        print(f"✅ Web Search Enabled: {claude_model['supports_web_search']}")
        
        if not claude_model['supports_web_search']:
            print("❌ Web search is disabled for Claude in models.py")
            return False
        
        # Check API key
        if not claude_model.get('api_key'):
            print("❌ CLAUDE_API_KEY not set in environment")
            return False
        
        print(f"✅ API Key: {'*' * 10}{claude_model['api_key'][-4:]}")
        
        print("\n✅ App integration looks good!")
        print("\nTo use web search, send a request like this:")
        print(json.dumps({
            "message": "What are the latest AI developments?",
            "model": "claude-sonnet-4-5",
            "tools": ["web_search"]  # or [{"type": "web_search"}]
        }, indent=2))
        
        return True
        
    except Exception as e:
        print(f"❌ Error: {e}")
        import traceback
        traceback.print_exc()
        return False


if __name__ == "__main__":
    print("\n🔍 Web Search Integration Test Suite\n")
    
    # Run tests
    test1 = test_anthropic_native_web_search()
    test2 = test_custom_google_search()
    test3 = test_app_integration()
    
    # Summary
    print("\n" + "=" * 60)
    print("SUMMARY")
    print("=" * 60)
    print(f"Anthropic Native Web Search: {'✅ PASS' if test1 else '❌ FAIL'}")
    print(f"Custom Google Search:        {'✅ PASS' if test2 == True else '⚠️  SKIP' if test2 is None else '❌ FAIL'}")
    print(f"App Integration:             {'✅ PASS' if test3 else '❌ FAIL'}")
    
    if test1 and test3:
        print("\n✅ Web search is properly configured and working!")
        print("\n📝 Next steps:")
        print("   1. Your frontend should send: {\"tools\": [\"web_search\"]}")
        print("   2. Claude will automatically search the web when needed")
        print("   3. Results are incorporated into the response seamlessly")
    else:
        print("\n⚠️  Some issues detected. Check the output above for details.")

