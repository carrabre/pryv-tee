#!/usr/bin/env python3
"""
Simplified script to demonstrate how free tier limits work by wallet address.
This shows the enforcement mechanism without requiring API access.

Usage:
    python simple_limit_checker.py <wallet_address>
"""

import sys
import hashlib
import os
from pathlib import Path
from dotenv import load_dotenv

# Add parent directory to path for imports (though this script doesn't import from parent currently)
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

# Load environment variables
load_dotenv()

def salt_wallet_address(wallet_address: str, salt="pryv-user-hash-salt-08ma2480mac28") -> str:
    """Generate user hash from wallet address (same as crypto_functions.py)"""
    return hashlib.sha256((salt + wallet_address.lower()).encode()).hexdigest()

def format_currency(amount):
    """Format currency amount for display"""
    return f"${amount:.4f}"

def demonstrate_limit_enforcement(wallet_address):
    """Demonstrate how free tier limits are enforced"""
    
    print(f"\n🔍 Free Tier Limit Enforcement Demo")
    print(f"Wallet Address: {wallet_address}")
    print("=" * 60)
    
    # Generate user hash (this is how users are identified internally)
    user_hash = salt_wallet_address(wallet_address)
    print(f"User Hash: {user_hash}")
    
    # Get plan limits from environment
    free_limit = float(os.environ.get("PLAN_MAX_USD_SPENT_FREE", "0.20"))
    basic_limit = float(os.environ.get("PLAN_MAX_USD_SPENT_BASIC", "8.00"))
    pro_limit = float(os.environ.get("PLAN_MAX_USD_SPENT_PRO", "22.00"))
    
    print(f"\n📊 Plan Limits:")
    print(f"  Free Tier: {format_currency(free_limit)} per month")
    print(f"  Basic Tier: {format_currency(basic_limit)} per month")
    print(f"  Pro Tier: {format_currency(pro_limit)} per month")
    
    print(f"\n🛡️ How Enforcement Works:")
    print(f"1. User makes API request with wallet signature")
    print(f"2. Wallet address is hashed to: {user_hash[:16]}...")
    print(f"3. User data is retrieved from IPFS using this hash")
    print(f"4. Current spending is checked against tier limit")
    print(f"5. If limit exceeded, request is BLOCKED with error:")
    print(f"   {{\"limit_reached\": true, \"timeUntilReset\": <milliseconds>}}")
    
    print(f"\n📈 Spending Tracking:")
    print(f"  - Each API call cost is calculated (input + output tokens)")
    print(f"  - Cost is added to user's 'usd_spent_in_period'")
    print(f"  - Spending resets every 30 days from first request")
    print(f"  - Data is stored encrypted on IPFS")
    
    print(f"\n🔒 Key Enforcement Points:")
    print(f"  File: app.py, lines 283-296")
    print(f"  Logic: if user['usd_spent_in_period'] > limit: BLOCK")
    print(f"  Reset: Every {30 * 24 * 60 * 60 * 1000} milliseconds (30 days)")
    
    # Simulate different spending scenarios
    print(f"\n💡 Example Scenarios:")
    
    scenarios = [
        {"spent": 0.00, "description": "New user"},
        {"spent": 0.10, "description": "Light usage"},
        {"spent": 0.19, "description": "Near limit"},
        {"spent": 0.20, "description": "At limit"},
        {"spent": 0.25, "description": "Over limit"}
    ]
    
    for scenario in scenarios:
        spent = scenario["spent"]
        remaining = free_limit - spent
        status = "✅ ALLOWED" if spent < free_limit else "🚫 BLOCKED"
        print(f"  {scenario['description']}: {format_currency(spent)} spent → {status}")
        if remaining > 0:
            print(f"    Remaining: {format_currency(remaining)}")
        else:
            print(f"    Over by: {format_currency(abs(remaining))}")

def main():
    if len(sys.argv) != 2:
        print("Usage: python simple_limit_checker.py <wallet_address>")
        print("Example: python simple_limit_checker.py 0x8E33CE5B5916E5a9f62829C2401569DF906Bf92a")
        sys.exit(1)
    
    wallet_address = sys.argv[1]
    
    # Validate wallet address format
    if not wallet_address.startswith("0x") or len(wallet_address) != 42:
        print("❌ Invalid wallet address format. Should be 0x followed by 40 hex characters.")
        sys.exit(1)
    
    demonstrate_limit_enforcement(wallet_address)
    
    print(f"\n📝 To check actual usage for this wallet:")
    print(f"1. Use the /user endpoint with userHash: {salt_wallet_address(wallet_address)}")
    print(f"2. Or run the full check_user_limits.py script with proper env setup")

if __name__ == "__main__":
    main() 