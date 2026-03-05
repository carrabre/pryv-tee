from data_structures import User
from models import ModelId
from plans import plans
from utils import now


def create_new_user() -> User:
    # New users start with no free allowance under the hard paywall policy.
    free_limit = float(plans["free"]["max_usd_spent"] or 0)
    return {
        "tier": "free",
        "usd_spent_in_period": free_limit,
        "period_begin_time": now(),
        "spent_on_model": {},
        "requests_by_model": {},
    }


def calc_requests_left(user: User, model_id: ModelId):
    user_plan = plans[user["tier"]]
    left_to_spend = user_plan["max_usd_spent"] - user["usd_spent_in_period"]

    spent_on_model = user["spent_on_model"].get(model_id, 0)
    requests_made = user["requests_by_model"].get(model_id, 0)

    if requests_made == 0:
        return None

    avg_spent_on_model = spent_on_model / requests_made
    requests_left = left_to_spend / avg_spent_on_model

    return int(requests_left)
