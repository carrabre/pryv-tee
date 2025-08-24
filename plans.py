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


plans: dict[UserTier, Plan] = {
    "free": {
        "tier": "free",
        "max_usd_spent": _get_float_env("PLAN_MAX_USD_SPENT_FREE", 0) or 0,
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


def get_plan_by_id(plan_id: str):
    return next((plan for plan in plans.values() if plan["plan_id"] == plan_id), None)
