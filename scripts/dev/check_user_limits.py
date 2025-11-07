#!/usr/bin/env python3
"""
Script to check free tier limits and current spending for any wallet address.
This helps verify that the free tier limits are properly enforced.

Usage:
    python check_user_limits.py <wallet_address>
    python check_user_limits.py 0x8E33CE5B5916E5a9f62829C2401569DF906Bf92a
"""

import sys
import json
import os
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from crypto_functions import salt_wallet_address
from pinata import get_user
from user_functions import calc_requests_left
from plans import plans
from utils import now

MONTH_MILLISECONDS = 30 * 24 * 60 * 60 * 1000


def format_currency(amount):
    """Format currency amount for display"""
    return f"${amount:.4f}"


def format_time_remaining(milliseconds):
    """Format time remaining until reset"""
    if milliseconds <= 0:
        return "Reset available now"

    days = milliseconds / (24 * 60 * 60 * 1000)
    hours = (days % 1) * 24

    if days >= 1:
        return f"{int(days)} days, {int(hours)} hours"
    else:
        return f"{int(hours)} hours, {int((hours % 1) * 60)} minutes"


def check_user_limits(wallet_address):
    """Check spending limits and current usage for a wallet address"""

    print(f"\n🔍 Checking limits for wallet: {wallet_address}")
    print("=" * 60)

    # Generate user hash from wallet address
    user_hash = salt_wallet_address(wallet_address)
    print(f"User Hash: {user_hash}")

    try:
        # Get user data
        (user, _) = get_user(user_hash)

        # Get plan details
        user_tier = user["tier"]
        plan = plans[user_tier]

        print(f"\n📊 User Tier: {user_tier.upper()}")
        print(f"Max Spending Limit: {format_currency(plan['max_usd_spent'])}")

        # Check if in new period
        current_time_in_period = now() - user["period_begin_time"]
        is_new_period = current_time_in_period > MONTH_MILLISECONDS

        if is_new_period:
            print("🔄 User is in a new billing period (limits reset)")
            effective_spent = 0
        else:
            effective_spent = user["usd_spent_in_period"]
            time_until_reset = MONTH_MILLISECONDS - current_time_in_period
            print(f"⏰ Time until reset: {format_time_remaining(time_until_reset)}")

        print(f"\n💰 Spending Summary:")
        print(f"  Current Period Spent: {format_currency(effective_spent)}")
        print(
            f"  Remaining Budget: {format_currency(plan['max_usd_spent'] - effective_spent)}"
        )

        # Check if limit is reached
        limit_reached = not is_new_period and effective_spent >= plan["max_usd_spent"]

        if limit_reached:
            print("🚫 LIMIT REACHED - No more requests allowed until reset")
        else:
            remaining_budget = plan["max_usd_spent"] - effective_spent
            print(f"✅ WITHIN LIMITS - {format_currency(remaining_budget)} remaining")

        # Show spending by model
        if user["spent_on_model"]:
            print(f"\n📈 Spending by Model:")
            for model_id, spent in user["spent_on_model"].items():
                requests_made = user["requests_by_model"].get(model_id, 0)
                avg_cost = spent / requests_made if requests_made > 0 else 0
                requests_left = calc_requests_left(user, model_id)

                print(f"  {model_id}:")
                print(f"    Spent: {format_currency(spent)}")
                print(f"    Requests: {requests_made}")
                print(f"    Avg Cost: {format_currency(avg_cost)}")
                if requests_left is not None:
                    print(f"    Est. Requests Left: {requests_left}")
        else:
            print(f"\n📈 No spending recorded yet")

        # Show enforcement details
        print(f"\n🛡️ Enforcement Details:")
        print(f"  Period Start: {user['period_begin_time']}")
        print(f"  Current Time: {now()}")
        print(f"  Is New Period: {is_new_period}")
        print(f"  Limit Check: {'BLOCKED' if limit_reached else 'ALLOWED'}")

        return {
            "wallet_address": wallet_address,
            "user_hash": user_hash,
            "tier": user_tier,
            "limit_reached": limit_reached,
            "spent": effective_spent,
            "limit": plan["max_usd_spent"],
            "remaining": plan["max_usd_spent"] - effective_spent,
            "is_new_period": is_new_period,
        }

    except Exception as e:
        print(f"❌ Error checking user: {e}")
        print("This might be a new user with no data yet.")
        return None


def main():
    if len(sys.argv) != 2:
        print("Usage: python check_user_limits.py <wallet_address>")
        print(
            "Example: python check_user_limits.py 0x8E33CE5B5916E5a9f62829C2401569DF906Bf92a"
        )
        sys.exit(1)

    wallet_address = sys.argv[1]

    # Validate wallet address format
    if not wallet_address.startswith("0x") or len(wallet_address) != 42:
        print(
            "❌ Invalid wallet address format. Should be 0x followed by 40 hex characters."
        )
        sys.exit(1)

    result = check_user_limits(wallet_address)

    if result:
        print(f"\n📋 Summary:")
        print(f"  Status: {'🚫 BLOCKED' if result['limit_reached'] else '✅ ALLOWED'}")
        print(
            f"  Usage: {format_currency(result['spent'])} / {format_currency(result['limit'])}"
        )
        print(f"  Remaining: {format_currency(result['remaining'])}")


if __name__ == "__main__":
    main()
