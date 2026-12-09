"""Weekly pickup-poll audience pushed by hob.

Every week hob computes "which members currently have an open pickup
order" and POSTs the list of Shopify customer ids to the service API
(see service_api.py). One row per ISO week, upserted by `iso_week`: a
re-push within the same week REPLACES the id list wholesale (hob's
computation is a snapshot, not an accumulation).

Deliberately no per-user rows and no admin registration, mirroring
MissedItemsRecord (models_missed.py): this is a small, short-lived
snapshot the Wednesday-noon task (fulfillment/tasks.py:send_pickup_poll)
reads once a week and otherwise ignores.

Imported at the end of models.py so `from fulfillment.models import
PickupPollAudience` works.
"""
from django.db import models

__all__ = ['PickupPollAudience']


class PickupPollAudience(models.Model):
    # ISO 8601 week, e.g. "2026-W51" - stable, human-readable idempotency
    # key for "this week's push" regardless of how hob's own scheduling
    # jitters around Wednesday noon.
    iso_week = models.CharField(max_length=8, unique=True)

    # Shopify customer ids (ints) of members hob determined currently have
    # an open pickup order. Stored verbatim; the task resolves them to app
    # users at send time via User.shopify_customer_id.
    shopify_customer_ids = models.JSONField(default=list)

    # Bumped on every push (including a same-week re-push), so this is
    # "when we last heard from hob about this week", not "when the row was
    # first created".
    received_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-iso_week']
        verbose_name = 'Afhaalpoll doelgroep'
        verbose_name_plural = 'Afhaalpoll doelgroepen'

    def __str__(self):
        return (
            f"{self.iso_week}: {len(self.shopify_customer_ids)} "
            f"klant(en)"
        )
