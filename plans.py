import os

from typing import TypedDict

from data_structures import UserTier


class Plan(TypedDict):
    tier: UserTier
    max_usd_spent: int
    plan_id: str | None
    product_id: str | None


plans: dict[UserTier, Plan] = {
    "free": {
        "tier": "free",
        "max_usd_spent": float(os.environ["PLAN_MAX_USD_SPENT_FREE"]),
        "plan_id": None,
        "product_id": None,
    },
    "basic": {
        "tier": "basic",
        "max_usd_spent": float(os.environ["PLAN_MAX_USD_SPENT_BASIC"]),
        "plan_id": os.environ["STRIPE_PRICE_ID_BASIC"],
        "product_id": os.environ["STRIPE_PRODUCT_ID_BASIC"],
    },
    "pro": {
        "tier": "pro",
        "max_usd_spent": float(os.environ["PLAN_MAX_USD_SPENT_PRO"]),
        "plan_id": os.environ["STRIPE_PRICE_ID_PRO"],
        "product_id": os.environ["STRIPE_PRODUCT_ID_PRO"],
    },
}


def get_plan_by_id(plan_id: str):
    return next((plan for plan in plans.values() if plan["plan_id"] == plan_id), None)
