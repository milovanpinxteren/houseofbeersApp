"""
Weekly pickup-poll audience: upsert logic for the service API.

hob computes, once a week, which members currently have an open pickup
order and pushes the list of Shopify customer ids here. Validation only -
no user resolution happens at push time (see fulfillment/tasks.py for
that); this module's only job is to get a clean, upserted
PickupPollAudience row.
"""
import re

ISO_WEEK_RE = re.compile(r'^\d{4}-W\d{2}$')


class PickupPollError(Exception):
    """Validation error safe to expose to the (trusted) caller."""


def _validated_fields(payload):
    """(iso_week, shopify_customer_ids) or raise PickupPollError."""
    if not isinstance(payload, dict):
        raise PickupPollError("payload must be a JSON object")

    iso_week = payload.get('iso_week')
    if not isinstance(iso_week, str) or not ISO_WEEK_RE.match(iso_week):
        raise PickupPollError(
            "iso_week must match '<YYYY>-W<WW>', e.g. '2026-W51'"
        )

    ids = payload.get('shopify_customer_ids')
    if not isinstance(ids, list):
        raise PickupPollError("shopify_customer_ids must be a list")
    cleaned = []
    for value in ids:
        if isinstance(value, bool) or not isinstance(value, int):
            raise PickupPollError(
                "shopify_customer_ids must contain only integers"
            )
        cleaned.append(value)

    return iso_week, cleaned


def upsert_poll_audience(payload):
    """
    Create or replace the audience row for this iso_week.

    A re-push for the same week REPLACES the id list wholesale - hob's
    weekly computation is a fresh snapshot, never an accumulation.
    Returns (record, created).
    """
    from fulfillment.models import PickupPollAudience

    iso_week, ids = _validated_fields(payload)

    record, created = PickupPollAudience.objects.update_or_create(
        iso_week=iso_week,
        defaults={'shopify_customer_ids': ids},
    )
    return record, created
