"""Plans sold without a Stripe key.

Stripe's Payment Links take the money, and Stripe's signed events switch plans on and off. The enclave
then holds no key that could charge, refund or look up a customer. Plans are sold this way when
STRIPE_PAYMENT_LINKS is set and STRIPE_SECRET_KEY is not (docs/STRIPE_BILLING_FRONTEND.md).
"""

from __future__ import annotations

import calendar
import json
import os
import re
from datetime import datetime, timezone

# Stripe repeats an event for up to three days until it is accepted. A paid period that has been over for
# longer than this, without a word, was not renewed.
SILENCE_LIMIT_MS = 4 * 86_400_000
PURCHASES = ("checkout.session.completed", "checkout.session.async_payment_succeeded")
CHANGES = ("customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted")
_ACCOUNT = re.compile(r"[0-9a-f]{64}")  # crypto_functions.salt_wallet_address


def parse_payment_links(raw: str) -> dict[str, dict]:
    """`{"basic": {"id": "plink_…", "url": "https://…", "unit_amount": 1000}, "pro": {…}}`, with the
    monthly price in US cents. Raises ValueError for anything else."""
    try:
        links = json.loads(raw)
    except ValueError as exc:
        raise ValueError("STRIPE_PAYMENT_LINKS is not valid JSON.") from exc
    if not isinstance(links, dict) or not links or not set(links) <= {"basic", "pro"}:
        raise ValueError("STRIPE_PAYMENT_LINKS names the plans basic and pro, at least one of them.")
    for tier, link in links.items():
        if (
            not isinstance(link, dict)
            or not re.fullmatch(r"plink_[A-Za-z0-9]+", str(link.get("id")))
            or not re.fullmatch(r"https://[a-z0-9.-]+/[A-Za-z0-9/_-]+", str(link.get("url")))
            or type(link.get("unit_amount")) is not int
            or link["unit_amount"] <= 0
        ):
            raise ValueError(f"STRIPE_PAYMENT_LINKS.{tier} needs the id, url and unit_amount of a Payment Link.")
    if len({link["id"] for link in links.values()}) != len(links):
        raise ValueError("STRIPE_PAYMENT_LINKS uses one Payment Link for two plans.")
    return links


def payment_links() -> dict[str, dict]:
    """The links on sale by plan. Empty when a Stripe key is there: then the API creates every checkout."""
    from pinata import get_active_stripe_secret_key

    raw = os.environ.get("STRIPE_PAYMENT_LINKS")
    return parse_payment_links(raw) if raw and not get_active_stripe_secret_key() else {}


def checkout_url(link: dict, account: str) -> str:
    """The link, with the account that the plan is for. Stripe repeats it in the signed event."""
    if not _ACCOUNT.fullmatch(account):
        raise ValueError("Not an account id")
    return f"{link['url']}?client_reference_id={account}"


def _a_month_later(seconds: int) -> int:
    start = datetime.fromtimestamp(seconds, timezone.utc)
    year, month = (start.year + 1, 1) if start.month == 12 else (start.year, start.month + 1)
    return int(start.replace(year=year, month=month, day=min(start.day, calendar.monthrange(year, month)[1])).timestamp())


def apply_event(event: dict) -> str:
    """Stores what a signed event says about a plan, and returns what was done. A storage error is
    raised: the webhook answers with 500, and Stripe sends the event again."""
    from pinata import find_user_id_by_subscription_id, remove_user_subscription, save_user_subscription
    from plans import plans

    kind, said = event["type"], event["data"]["object"]
    if kind in PURCHASES:
        tier = next((tier for tier, link in payment_links().items() if link["id"] == said.get("payment_link")), None)
        if said.get("mode") != "subscription" or not tier:
            return "another product"
        if said.get("payment_status") not in ("paid", "no_payment_required"):
            return "not paid yet"
        account, subscription_id = said.get("client_reference_id"), said.get("subscription")
        if not isinstance(account, str) or not _ACCOUNT.fullmatch(account):
            return "paid without an account"
        # The purchase names neither the price nor the period. The next event about it has the exact dates.
        terms = {
            "items": {"data": [{"price": {"id": plans[tier]["plan_id"]}}]},
            "customer": said.get("customer"),
            "current_period_start": said["created"],
            "current_period_end": _a_month_later(said["created"]),
        }
        status = "active"
    elif kind in CHANGES:
        subscription_id, status = said["id"], said["status"]
        account = find_user_id_by_subscription_id(subscription_id)
        if not account:
            return "unknown subscription"
        if kind == "customer.subscription.deleted":
            remove_user_subscription(account, subscription_id)
            return "removed"
        # Since Stripe's version 2025-03-31, the period is written on the item.
        item = (said.get("items") or {}).get("data", [{}])[0]
        dates = {key: said.get(key) or item.get(key) for key in ("current_period_start", "current_period_end")}
        terms = {**said, **{key: value for key, value in dates.items() if value}}
    else:
        return "nothing to do"
    save_user_subscription(
        user_id=account,
        subscription_id=subscription_id,
        status=status,
        webhook_data={**terms, "event_id": event.get("id"), "event_created": event["created"], "events_only": True},
    )
    return "saved"
