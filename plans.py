import os

from typing import TypedDict

from data_structures import UserTier


class Plan(TypedDict):
    tier: UserTier
    max_usd_spent: int
    plan_id: str | None
    product_id: str | None


def _get_float_env(var_name: str, default: float | None = None) -> float | None:
    value = os.environ.get(var_name)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        return default


FREE_PLAN_MAX_USD_SPENT = 0


plans: dict[UserTier, Plan] = {
    "free": {
        "tier": "free",
        # Hard paywall: free tier is always non-usable.
        "max_usd_spent": FREE_PLAN_MAX_USD_SPENT,
        "plan_id": None,
        "product_id": None,
    },
    "basic": {
        "tier": "basic",
        "max_usd_spent": _get_float_env("PLAN_MAX_USD_SPENT_BASIC", 0) or 0,
        "plan_id": os.environ.get("STRIPE_PRICE_ID_BASIC"),
        "product_id": os.environ.get("STRIPE_PRODUCT_ID_BASIC"),
    },
    "pro": {
        "tier": "pro",
        "max_usd_spent": _get_float_env("PLAN_MAX_USD_SPENT_PRO", 0) or 0,
        "plan_id": os.environ.get("STRIPE_PRICE_ID_PRO"),
        "product_id": os.environ.get("STRIPE_PRODUCT_ID_PRO"),
    },
}


# Apple In-App Purchase product ID to tier mapping
# These match the product IDs configured in App Store Connect
# Supports multiple billing periods (weekly, monthly, yearly) for each tier
APPLE_PRODUCT_TIER_MAP: dict[str, UserTier] = {
    # Weekly subscriptions
    "pryv.basic.weekly": "basic",
    "pryv.pro.weekly": "pro",
    # Monthly subscriptions (default)
    "pryv.basic": "basic",
    "pryv.pro": "pro",
    # Yearly subscriptions (if added later)
    "pryv.basic.yearly": "basic",
    "pryv.pro.yearly": "pro",
}


def get_plan_by_id(plan_id: str):
    """Get plan by Stripe price ID."""
    return next((plan for plan in plans.values() if plan["plan_id"] == plan_id), None)


def get_tier_by_apple_product(product_id: str) -> UserTier:
    """
    Get tier by Apple product ID.
    
    Args:
        product_id: Apple product identifier (e.g., "pryv.basic", "pryv.pro")
        
    Returns:
        UserTier ("basic" or "pro"), defaults to "basic" if not found
    """
    return APPLE_PRODUCT_TIER_MAP.get(product_id, "basic")
