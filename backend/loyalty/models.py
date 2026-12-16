from decimal import Decimal
from django.db import models
from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator


class PointsRule(models.Model):
    """
    Rules for earning loyalty points.
    Admin can create rules based on different conditions.
    """
    RULE_TYPE_CHOICES = [
        ('per_euro', 'Points per Euro spent'),
        ('per_order', 'Points per order'),
        ('product_sku', 'Points for specific product (by SKU)'),
        ('product_title', 'Points for product (by title contains)'),
        ('minimum_order', 'Bonus points for minimum order value'),
        ('first_order', 'Bonus points for first order'),
    ]

    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    rule_type = models.CharField(max_length=50, choices=RULE_TYPE_CHOICES)

    # Points to award
    points = models.IntegerField(validators=[MinValueValidator(1)])

    # Conditions (used based on rule_type)
    condition_value = models.CharField(
        max_length=255,
        blank=True,
        help_text="SKU, product title keyword, or minimum order amount"
    )
    multiplier = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=1.0,
        help_text="For per_euro: points per euro (e.g., 10 = 10 points per euro)"
    )

    # Rule status
    is_active = models.BooleanField(default=True)
    priority = models.IntegerField(default=0, help_text="Higher priority rules are evaluated first")

    # Validity period
    valid_from = models.DateTimeField(null=True, blank=True)
    valid_until = models.DateTimeField(null=True, blank=True)

    # Registration filter
    only_after_registration = models.BooleanField(
        default=False,
        help_text="Only award points for orders placed after the user registered in the app"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-priority', '-created_at']
        verbose_name = 'Points Rule'
        verbose_name_plural = 'Points Rules'

    def __str__(self):
        return f"{self.name} ({self.get_rule_type_display()})"


class RewardCategory(models.Model):
    """
    Categories for grouping related rewards (e.g., "Sweaters" for S/M/L/XL variants).
    """
    name = models.CharField(max_length=200)
    ordering = models.IntegerField(default=0, help_text="Lower numbers appear first")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['ordering', 'name']
        verbose_name = 'Reward Category'
        verbose_name_plural = 'Reward Categories'

    def __str__(self):
        return self.name


class Reward(models.Model):
    """
    Rewards that can be redeemed with loyalty points.
    Can be a fixed discount, percentage discount, or free product.
    """
    REWARD_TYPE_CHOICES = [
        ('fixed_discount', 'Fixed amount discount'),
        ('percentage_discount', 'Percentage discount'),
        ('free_shipping', 'Free shipping'),
        ('free_product', 'Free product'),
    ]

    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    reward_type = models.CharField(max_length=50, choices=REWARD_TYPE_CHOICES)

    # Cost in points
    points_cost = models.IntegerField(validators=[MinValueValidator(1)])

    # Category
    category = models.ForeignKey(
        'RewardCategory',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='rewards',
        help_text="Group this reward under a category. Leave empty for uncategorized."
    )

    # Reward value
    discount_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="For fixed_discount: amount in euros"
    )
    discount_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="For percentage_discount: percentage (e.g., 10 for 10%)"
    )
    shopify_product_id = models.CharField(
        max_length=255,
        blank=True,
        help_text="For free_product: Shopify product GID (e.g., gid://shopify/Product/123456)"
    )

    # Image
    image_url = models.URLField(
        blank=True,
        help_text="Product image URL. Auto-fetched from Shopify when saving with a product ID."
    )

    # Shopify integration
    shopify_discount_code = models.CharField(
        max_length=255,
        blank=True,
        help_text="Pre-created Shopify discount code to use"
    )
    create_shopify_discount = models.BooleanField(
        default=False,
        help_text="Automatically create a unique Shopify discount code when redeemed"
    )

    # Limits
    max_redemptions = models.IntegerField(
        null=True,
        blank=True,
        help_text="Maximum total redemptions (null = unlimited)"
    )
    max_per_customer = models.IntegerField(
        null=True,
        blank=True,
        help_text="Maximum redemptions per customer (null = unlimited)"
    )
    minimum_order_value = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Minimum order value to use this reward"
    )

    # Status
    is_active = models.BooleanField(default=True)
    valid_from = models.DateTimeField(null=True, blank=True)
    valid_until = models.DateTimeField(null=True, blank=True)

    # Display order
    ordering = models.IntegerField(default=0, help_text="Lower numbers appear first within a category")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['ordering', 'points_cost']
        verbose_name = 'Reward'
        verbose_name_plural = 'Rewards'

    def __str__(self):
        return f"{self.name} ({self.points_cost} points)"

    @property
    def redemption_count(self):
        return self.redemptions.count()


class PointsBalance(models.Model):
    """
    Current points balance for each user.
    """
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='points_balance'
    )
    balance = models.IntegerField(default=0)
    lifetime_earned = models.IntegerField(default=0)
    lifetime_spent = models.IntegerField(default=0)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Points Balance'
        verbose_name_plural = 'Points Balances'

    def __str__(self):
        return f"{self.user.email}: {self.balance} points"


class PointsTransaction(models.Model):
    """
    Log of all points earned and spent.
    """
    TRANSACTION_TYPE_CHOICES = [
        ('earned', 'Points Earned'),
        ('spent', 'Points Spent'),
        ('adjusted', 'Manual Adjustment'),
        ('expired', 'Points Expired'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='points_transactions'
    )
    transaction_type = models.CharField(max_length=20, choices=TRANSACTION_TYPE_CHOICES)
    points = models.IntegerField()  # Positive for earned, negative for spent
    balance_after = models.IntegerField()

    # Reference to what caused this transaction
    description = models.CharField(max_length=500)
    breakdown = models.JSONField(
        null=True,
        blank=True,
        help_text="Per-rule breakdown of earned points: [{rule_id, rule_name, rule_type, points}]"
    )
    rule = models.ForeignKey(
        PointsRule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='transactions'
    )
    reward = models.ForeignKey(
        Reward,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='transactions'
    )

    # Shopify order reference
    shopify_order_id = models.CharField(max_length=255, blank=True)
    shopify_order_name = models.CharField(max_length=50, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Points Transaction'
        verbose_name_plural = 'Points Transactions'

    def __str__(self):
        return f"{self.user.email}: {self.points:+d} points - {self.description}"


class Redemption(models.Model):
    """
    Record of reward redemptions.
    """
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('completed', 'Completed'),
        ('cancelled', 'Cancelled'),
        ('expired', 'Expired'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='redemptions'
    )
    reward = models.ForeignKey(
        Reward,
        on_delete=models.CASCADE,
        related_name='redemptions'
    )
    points_spent = models.IntegerField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')

    # Generated discount code (if applicable)
    discount_code = models.CharField(max_length=255, blank=True)
    discount_code_used = models.BooleanField(default=False)

    # Shopify reference
    shopify_discount_id = models.CharField(max_length=255, blank=True)
    shopify_order_id = models.CharField(max_length=255, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    used_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Redemption'
        verbose_name_plural = 'Redemptions'

    def __str__(self):
        return f"{self.user.email} redeemed {self.reward.name}"


class ProcessedOrder(models.Model):
    """
    Track which Shopify orders have been processed for points.
    Prevents duplicate point awards.
    """
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='processed_orders'
    )
    shopify_order_id = models.CharField(max_length=255, unique=True)
    shopify_order_name = models.CharField(max_length=50)
    order_total = models.DecimalField(max_digits=10, decimal_places=2)
    points_awarded = models.IntegerField()

    processed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Processed Order'
        verbose_name_plural = 'Processed Orders'

    def __str__(self):
        return f"{self.shopify_order_name} - {self.points_awarded} points"


class SyncState(models.Model):
    """
    Tracks per-user sync state for incremental Shopify order syncing.
    Prevents concurrent syncs and stores cursor for partial sync.
    """
    SYNC_STATUS_CHOICES = [
        ('idle', 'Idle'),
        ('in_progress', 'In Progress'),
        ('failed', 'Failed'),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='sync_state'
    )
    last_successful_sync = models.DateTimeField(
        null=True, blank=True,
        help_text="Used as created_at_min for partial sync"
    )
    last_shopify_order_id = models.CharField(
        max_length=255, blank=True,
        help_text="Highest Shopify order ID seen"
    )
    sync_status = models.CharField(
        max_length=20,
        choices=SYNC_STATUS_CHOICES,
        default='idle'
    )
    sync_started_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Sync State'
        verbose_name_plural = 'Sync States'

    def __str__(self):
        return f"{self.user.email}: {self.sync_status} (last sync: {self.last_successful_sync})"

    @property
    def is_stale(self):
        """Check if an in-progress sync is stale (>10 minutes)."""
        from django.utils import timezone
        if self.sync_status != 'in_progress' or not self.sync_started_at:
            return False
        return (timezone.now() - self.sync_started_at).total_seconds() > 600


class Notification(models.Model):
    """
    Notifications/announcements for users.
    Created by admin, shown on home screen.
    """
    NOTIFICATION_TYPE_CHOICES = [
        ('announcement', 'Announcement'),
        ('promotion', 'Promotion'),
        ('event', 'Event'),
        ('news', 'News'),
    ]

    title = models.CharField(max_length=200)
    message = models.TextField()
    notification_type = models.CharField(
        max_length=20,
        choices=NOTIFICATION_TYPE_CHOICES,
        default='announcement'
    )

    # Optional link (e.g., to a product or external page)
    link_url = models.URLField(blank=True, help_text="Optional link to open when tapped")
    link_text = models.CharField(max_length=50, blank=True, help_text="Button text (e.g., 'View Products')")

    # Targeting
    is_active = models.BooleanField(default=True)
    show_from = models.DateTimeField(null=True, blank=True, help_text="Leave empty to show immediately")
    show_until = models.DateTimeField(null=True, blank=True, help_text="Leave empty to show indefinitely")

    # Tracking
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Notification'
        verbose_name_plural = 'Notifications'

    def __str__(self):
        return self.title

    @property
    def is_visible(self):
        """Check if notification should be shown based on dates."""
        from django.utils import timezone
        now = timezone.now()

        if not self.is_active:
            return False
        if self.show_from and now < self.show_from:
            return False
        if self.show_until and now > self.show_until:
            return False
        return True


class BirthdayRewardConfig(models.Model):
    """
    Single admin-editable configuration row for the birthday reward.
    Lets the business tune the offer without a deploy.

    Always stored at pk=1 - use BirthdayRewardConfig.load().
    """
    DISCOUNT_TYPE_CHOICES = [
        ('fixed_amount', 'Fixed amount off'),
        ('percentage', 'Percentage off'),
    ]

    is_active = models.BooleanField(
        default=True,
        help_text="Turn the whole birthday reward feature on or off"
    )
    discount_type = models.CharField(
        max_length=20,
        choices=DISCOUNT_TYPE_CHOICES,
        default='fixed_amount'
    )
    discount_value = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('5.00'),
        validators=[MinValueValidator(Decimal('0.01'))],
        help_text="Euros for fixed_amount, percent (e.g. 10 for 10%) for percentage"
    )
    validity_days = models.PositiveIntegerField(
        default=30,
        validators=[MinValueValidator(1)],
        help_text="How long the discount code stays valid"
    )
    send_hour = models.PositiveIntegerField(
        default=9,
        validators=[MinValueValidator(0), MaxValueValidator(23)],
        help_text="Local hour (Europe/Amsterdam) at which gifts are sent"
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Birthday Reward Config'
        verbose_name_plural = 'Birthday Reward Config'

    def __str__(self):
        state = 'active' if self.is_active else 'inactive'
        if self.discount_type == 'percentage':
            offer = f"{self.discount_value}% off"
        else:
            offer = f"€{self.discount_value} off"
        return f"Birthday reward ({state}): {offer}, sent at {self.send_hour}:00"

    def save(self, *args, **kwargs):
        # Singleton: there is only ever one config row. force_insert is
        # dropped so even objects.create() upserts pk=1 instead of failing.
        self.pk = 1
        kwargs.pop('force_insert', None)
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        # Never delete the singleton - deactivate it instead.
        pass

    @classmethod
    def load(cls):
        """Get the config row, creating it with defaults if it does not exist."""
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class BirthdayReward(models.Model):
    """
    A birthday gift issued to a user in a given year.

    unique_together (user, year) is the hard guarantee that nobody receives
    two gifts in one year, regardless of task retries or races.
    """
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='birthday_rewards'
    )
    year = models.IntegerField(help_text="Calendar year the birthday fell in")
    discount_code = models.CharField(max_length=255)
    expires_at = models.DateTimeField(null=True, blank=True)
    issued_at = models.DateTimeField(auto_now_add=True)
    redeemed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Stamped by the daily code-usage sweep once Shopify reports the code used"
    )

    # The offer as it stood when this gift was issued. BirthdayRewardConfig is
    # a mutable singleton, so reading the label off the live config would show
    # last year's code at this year's amount. Null on rows issued before these
    # fields existed - the API falls back to the config for those.
    discount_type = models.CharField(
        max_length=20,
        choices=BirthdayRewardConfig.DISCOUNT_TYPE_CHOICES,
        blank=True,
    )
    discount_value = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
    )

    # Deliberately not a ForeignKey: keeps loyalty and notifications
    # decoupled so either app can be deployed or dropped independently.
    delivery_id = models.IntegerField(
        null=True,
        blank=True,
        help_text="notifications.NotificationDelivery id (not a FK, apps stay decoupled)"
    )

    class Meta:
        unique_together = ['user', 'year']
        ordering = ['-issued_at']
        verbose_name = 'Birthday Reward'
        verbose_name_plural = 'Birthday Rewards'

    def __str__(self):
        return f"{self.user.email} - birthday {self.year} ({self.discount_code})"


class NotificationRead(models.Model):
    """
    Track which notifications a user has dismissed.
    """
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='read_notifications'
    )
    notification = models.ForeignKey(
        Notification,
        on_delete=models.CASCADE,
        related_name='read_by'
    )
    read_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ['user', 'notification']
        verbose_name = 'Notification Read'
        verbose_name_plural = 'Notifications Read'

    def __str__(self):
        return f"{self.user.email} read {self.notification.title}"


from .models_campaigns import *  # noqa
from .models_grants import *  # noqa
from .models_gifts import *  # noqa
