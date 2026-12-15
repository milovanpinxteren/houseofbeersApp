from django.db import models
from django.conf import settings


class UsageEvent(models.Model):
    EVENT_TYPES = [
        ('login', 'Login'),
        ('register', 'Registration'),
        ('recommendations', 'View Recommendations'),
        ('taste_profile', 'View Taste Profile'),
        ('favorite_add', 'Add Favorite'),
        ('favorite_remove', 'Remove Favorite'),
        ('reward_redeem', 'Redeem Reward'),
        ('points_sync', 'Sync Points'),
        ('orders_view', 'View Orders'),
        ('untappd_link', 'Link Untappd'),
        ('untappd_unlink', 'Unlink Untappd'),
        ('cart_link', 'Generate Cart Link'),
        ('random_beer', 'Random Beer Spin'),
        ('sixpack_generate', 'Sixpack Spin'),
        ('sixpack_checkout', 'Sixpack Checkout'),
        ('app_shop_view', 'View App Shop'),
        ('app_shop_checkout', 'App Shop Checkout'),
        ('screen_view', 'Screen View'),
        ('notification_dismiss', 'Dismiss Notification'),
        ('community_post', 'Create Post'),
        ('community_like', 'Like Post'),
        ('community_comment', 'Comment on Post'),
        ('community_message', 'Send Message'),
        ('community_profile_view', 'View Member Profile'),
        ('community_visibility_toggle', 'Toggle Community Visibility'),
        ('community_group_join', 'Join Group'),
        ('community_group_leave', 'Leave Group'),
        ('community_group_message', 'Group Message'),
        ('community_message_reaction', 'React to DM Message'),
        ('community_group_message_reaction', 'React to Group Message'),
        ('community_suggestion', 'Create Suggestion'),
        ('community_suggestion_vote', 'Vote on Suggestion'),
        ('community_suggestion_comment', 'Comment on Suggestion'),
        ('event_join', 'Join Livestream Event'),
        ('event_chat', 'Livestream Chat Message'),
        ('event_chat_reaction', 'React to Livestream Chat'),
        ('event_bid', 'Place Auction Bid'),
        ('pickup_rsvp', 'Pickup RSVP'),
        ('pickup_rsvp_cancel', 'Cancel Pickup RSVP'),
        ('bierhoppen_swipe', 'Bierhoppen Swipe'),
        ('bierhoppen_deck_completed', 'Bierhoppen Deck Completed'),
        ('bierhoppen_guest_start', 'Bierhoppen Guest Start'),
        ('bierhoppen_guest_more', 'Bierhoppen Guest More'),
        ('bierhoppen_guest_pack', 'Bierhoppen Guest Pack'),
        ('bierhoppen_guest_cart', 'Bierhoppen Guest Cart Open'),
        ('bierhoppen_guest_claim', 'Bierhoppen Guest Claim'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='usage_events',
    )
    event_type = models.CharField(max_length=64, choices=EVENT_TYPES, db_index=True)
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['-timestamp']
        indexes = [
            models.Index(fields=['event_type', 'timestamp']),
            models.Index(fields=['user', 'timestamp']),
        ]

    def __str__(self):
        user_str = self.user.email if self.user else 'anonymous'
        return f"{self.get_event_type_display()} by {user_str} at {self.timestamp:%Y-%m-%d %H:%M}"


class AttributedOrder(models.Model):
    """
    One paid Shopify order whose `note_attributes` carried an
    `attributes[source]` value we recognize as app/web-driven — the
    "do they actually buy?" number for funnels (Bierhoppen, app-shop,
    sixpack, ...) that only ever see pre-purchase signals (swipes, spins,
    checkouts tagged in OUR database) and never know whether Shopify
    actually collected payment.

    Populated by `analytics.tasks.scan_attributed_orders()` (nightly), not
    by any request path — this table is a read-only Shopify mirror, same
    idiom as `loyalty.ProcessedOrder`. `source` is stored verbatim (e.g.
    'web-bierhoppen', 'app-bierhoppen', 'app-shop', 'app-sixpack') so new
    sources need no code change here, only a dashboard tile to read them.
    """

    source = models.CharField(max_length=64, db_index=True)
    shopify_order_id = models.CharField(max_length=64, unique=True)
    order_name = models.CharField(max_length=32, blank=True)
    total = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    order_created_at = models.DateTimeField(db_index=True)
    customer_email = models.CharField(max_length=254, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-order_created_at']
        indexes = [
            models.Index(fields=['source', 'order_created_at']),
        ]

    def __str__(self):
        return f"{self.order_name or self.shopify_order_id} ({self.source})"
