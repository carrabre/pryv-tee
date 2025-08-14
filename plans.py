from typing import TypedDict

from data_structures import UserTier


class Plan(TypedDict):
    tier: UserTier
    max_usd_spent: int


plans: dict[UserTier, Plan] = {
    "free": {
        "tier": "free",
        "max_usd_spent": 0.30,
    },
    "basic": {
        "tier": "basic",
        "max_usd_spent": 7.50,
    },
    "pro": {
        "tier": "pro",
        "max_usd_spent": 18.75,
    },
}
