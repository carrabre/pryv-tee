#!/usr/bin/env python3
"""
Simple cost calculator to estimate API costs for different models and text inputs.
This demonstrates the cost calculation logic without requiring full system setup.

Usage:
    python cost_calculator.py "Your input text" "Expected output text" gpt-4o
    python cost_calculator.py "Hello" "Hi there!" gpt-4.1-nano
"""

import sys
import re
from pathlib import Path
from typing import Literal

# Add parent directory to path for imports (though this script is standalone)
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

# Model pricing (per 1M tokens) - same as models.py
MODEL_PRICES = {
    "gpt-5": {"input": 1.25, "output": 10.00, "provider": "openai"},
    "gpt-5.1": {"input": 1.25, "output": 10.00, "provider": "openai"},
    "gpt-5-pro": {"input": 5.00, "output": 15.00, "provider": "openai"},
    "gpt-4o": {"input": 2.50, "output": 10.00, "provider": "openai"},
    "gpt-4.1-mini": {"input": 0.40, "output": 1.60, "provider": "openai"},
    "gpt-4.1-nano": {"input": 0.10, "output": 0.40, "provider": "openai"},
    "o3": {"input": 2.00, "output": 8.00, "provider": "openai"},
    "o3-mini": {"input": 1.10, "output": 4.40, "provider": "openai"},
    "grok-2-1212": {"input": 2.00, "output": 10.00, "provider": "xai"},
    "grok-3": {"input": 3.00, "output": 15.00, "provider": "xai"},
    "grok-3-mini": {"input": 0.30, "output": 0.50, "provider": "xai"},
    "grok-4": {"input": 3.00, "output": 15.00, "provider": "xai"},
    "grok-4-fast-reasoning": {"input": 3.00, "output": 15.00, "provider": "xai"},
    "claude-sonnet-4-5": {"input": 3.00, "output": 15.00, "provider": "anthropic"},
    "claude-opus-4-5": {"input": 15.00, "output": 75.00, "provider": "anthropic"},
    "claude-opus-4-1": {"input": 15.00, "output": 75.00, "provider": "anthropic"},
}

def estimate_tokens(text: str) -> int:
    """
    Simple token estimation based on word count and character count.
    This is an approximation - real tokenization is more complex.
    
    Rule of thumb:
    - English: ~4 characters per token
    - Words: ~1.3 tokens per word
    - Punctuation and spaces add tokens
    """
    if not text.strip():
        return 0
    
    # Count words and characters
    words = len(text.split())
    chars = len(text)
    
    # Estimate based on character count (more accurate for varied text)
    char_based_tokens = chars / 4
    
    # Estimate based on word count
    word_based_tokens = words * 1.3
    
    # Use the higher estimate (more conservative)
    estimated_tokens = max(char_based_tokens, word_based_tokens)
    
    # Add some padding for punctuation, special characters
    estimated_tokens *= 1.1
    
    return int(estimated_tokens)

def calculate_cost(text: str, token_type: Literal["input", "output"], model_id: str) -> tuple[float, int]:
    """Calculate cost for text using estimated token count"""
    
    if model_id not in MODEL_PRICES:
        raise ValueError(f"Unknown model: {model_id}")
    
    model = MODEL_PRICES[model_id]
    token_count = estimate_tokens(text)
    price_per_million = model[token_type]
    
    # Price is per 1M tokens
    total_cost = token_count / 1_000_000 * price_per_million
    
    return total_cost, token_count

def format_cost(cost: float) -> str:
    """Format cost for display"""
    if cost >= 0.01:
        return f"${cost:.4f}"
    elif cost >= 0.0001:
        return f"${cost:.6f}"
    else:
        return f"${cost:.8f}"

def calculate_request_cost(input_text: str, output_text: str, model_id: str):
    """Calculate total cost for a request"""
    
    print(f"\n💰 Cost Calculation for {model_id.upper()}")
    print("=" * 50)
    
    # Calculate input cost
    input_cost, input_tokens = calculate_cost(input_text, "input", model_id)
    print(f"📥 Input: '{input_text[:50]}{'...' if len(input_text) > 50 else ''}'")
    print(f"   Estimated tokens: {input_tokens}")
    print(f"   Cost: {format_cost(input_cost)}")
    
    # Calculate output cost
    output_cost, output_tokens = calculate_cost(output_text, "output", model_id)
    print(f"📤 Output: '{output_text[:50]}{'...' if len(output_text) > 50 else ''}'")
    print(f"   Estimated tokens: {output_tokens}")
    print(f"   Cost: {format_cost(output_cost)}")
    
    # Total cost
    total_cost = input_cost + output_cost
    total_tokens = input_tokens + output_tokens
    
    print(f"\n💵 Total Cost: {format_cost(total_cost)}")
    print(f"🔢 Total Tokens: {total_tokens}")
    
    # Free tier analysis
    free_limit = 0.20
    remaining_budget = free_limit - total_cost
    requests_possible = int(free_limit / total_cost) if total_cost > 0 else float('inf')
    
    print(f"\n📊 Free Tier Analysis ($0.20 limit):")
    if total_cost <= free_limit:
        print(f"   ✅ Within budget: {format_cost(remaining_budget)} remaining")
        print(f"   📈 Estimated requests possible: ~{requests_possible}")
    else:
        print(f"   🚫 Over budget by: {format_cost(total_cost - free_limit)}")
    
    return total_cost, total_tokens

def compare_models(input_text: str, output_text: str):
    """Compare costs across all models"""
    
    print(f"\n🔍 Model Cost Comparison")
    print("=" * 60)
    print(f"Input: '{input_text[:30]}{'...' if len(input_text) > 30 else ''}'")
    print(f"Output: '{output_text[:30]}{'...' if len(output_text) > 30 else ''}'")
    print()
    
    costs = []
    for model_id in MODEL_PRICES.keys():
        input_cost, input_tokens = calculate_cost(input_text, "input", model_id)
        output_cost, output_tokens = calculate_cost(output_text, "output", model_id)
        total_cost = input_cost + output_cost
        total_tokens = input_tokens + output_tokens
        
        costs.append({
            'model': model_id,
            'cost': total_cost,
            'tokens': total_tokens,
            'requests_in_free_tier': int(0.20 / total_cost) if total_cost > 0 else float('inf')
        })
    
    # Sort by cost
    costs.sort(key=lambda x: x['cost'])
    
    print("| Model | Cost | Tokens | Free Tier Requests |")
    print("|-------|------|--------|--------------------|")
    
    for item in costs:
        requests = f"~{item['requests_in_free_tier']}" if item['requests_in_free_tier'] != float('inf') else "∞"
        print(f"| {item['model']:<13} | {format_cost(item['cost']):<8} | {item['tokens']:<6} | {requests:<18} |")

def main():
    if len(sys.argv) < 2:
        print("Usage:")
        print("  python cost_calculator.py <input_text> [output_text] [model]")
        print("  python cost_calculator.py 'Hello world' 'Hi there!' gpt-4o")
        print("  python cost_calculator.py 'Compare models' 'Here is comparison' --compare")
        print("\nAvailable models:")
        for model in MODEL_PRICES.keys():
            print(f"  - {model}")
        sys.exit(1)
    
    input_text = sys.argv[1]
    output_text = sys.argv[2] if len(sys.argv) > 2 else "Sample response text."
    
    if len(sys.argv) > 3:
        if sys.argv[3] == "--compare":
            compare_models(input_text, output_text)
        else:
            model_id = sys.argv[3]
            if model_id not in MODEL_PRICES:
                print(f"❌ Unknown model: {model_id}")
                print("Available models:", ", ".join(MODEL_PRICES.keys()))
                sys.exit(1)
            calculate_request_cost(input_text, output_text, model_id)
    else:
        compare_models(input_text, output_text)

if __name__ == "__main__":
    main() 
