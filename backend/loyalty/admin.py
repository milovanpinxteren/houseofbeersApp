import logging
from django.contrib import admin, messages
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from .models import (PointsRule, RewardCategory, Reward, PointsBalance, PointsTransaction, Redemption,
                     ProcessedOrder, SyncState, Notification, NotificationRead,
                     BirthdayRewardConfig, BirthdayReward,
                     Campaign, CampaignAward, CampaignPreview, CampaignRaffle,
                     CampaignRafflePrize, CampaignRaffleWinner, RaffleEntry,
                     ServiceGrant, DeckGift, DeckGiftAward)

logger = logging.getLogger(__name__)


@admin.register(PointsRule)
class PointsRuleAdmin(admin.ModelAdmin):
    list_display = ['name', 'rule_type', 'rule_summary', 'is_active', 'priority', 'only_after_registration', 'valid_from', 'valid_until']
    list_filter = ['rule_type', 'is_active', 'only_after_registration']
    search_fields = ['name', 'description']
    ordering = ['-priority', '-created_at']
    readonly_fields = ['rule_preview']

    fieldsets = (
        (None, {
            'fields': ('name', 'description', 'rule_type'),
            'description': 'Choose a rule type to see which fields to fill in below.'
        }),
        ('Points Configuration', {
            'fields': ('points', 'multiplier', 'condition_value'),
            'description': '''
                <div style="background: #f8f9fa; padding: 15px; border-radius: 8px; margin-bottom: 15px; border-left: 4px solid #17a2b8;">
                    <strong style="color: #17a2b8;">📋 How to configure each rule type:</strong>
                    <table style="margin-top: 10px; width: 100%; border-collapse: collapse; font-size: 13px;">
                        <tr style="background: #e9ecef;">
                            <th style="padding: 8px; text-align: left; border: 1px solid #dee2e6;">Rule Type</th>
                            <th style="padding: 8px; text-align: left; border: 1px solid #dee2e6;">Points</th>
                            <th style="padding: 8px; text-align: left; border: 1px solid #dee2e6;">Multiplier</th>
                            <th style="padding: 8px; text-align: left; border: 1px solid #dee2e6;">Condition Value</th>
                            <th style="padding: 8px; text-align: left; border: 1px solid #dee2e6;">Example</th>
                        </tr>
                        <tr>
                            <td style="padding: 8px; border: 1px solid #dee2e6;"><strong>Points per Euro</strong></td>
                            <td style="padding: 8px; border: 1px solid #dee2e6; color: #6c757d;">Not used</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6;">Order total × multiplier = points<br><small style="color:#666;">e.g., 0.1 = 1pt/€10, 1 = 1pt/€1</small></td>
                            <td style="padding: 8px; border: 1px solid #dee2e6; color: #6c757d;">Not used</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6; color: #28a745;">Multiplier=0.1 → €100 order = 10 points<br>Multiplier=1 → €100 order = 100 points</td>
                        </tr>
                        <tr style="background: #f8f9fa;">
                            <td style="padding: 8px; border: 1px solid #dee2e6;"><strong>Points per Order</strong></td>
                            <td style="padding: 8px; border: 1px solid #dee2e6;">Fixed points to award</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6; color: #6c757d;">Not used</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6; color: #6c757d;">Not used</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6; color: #28a745;">Points=50 → Every order gets 50 points</td>
                        </tr>
                        <tr>
                            <td style="padding: 8px; border: 1px solid #dee2e6;"><strong>Product by SKU</strong></td>
                            <td style="padding: 8px; border: 1px solid #dee2e6;">Points per item</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6; color: #6c757d;">Not used</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6;">Product SKU</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6; color: #28a745;">Points=100, SKU="SPECIAL-BEER" → 100 pts per item</td>
                        </tr>
                        <tr style="background: #f8f9fa;">
                            <td style="padding: 8px; border: 1px solid #dee2e6;"><strong>Product by Title</strong></td>
                            <td style="padding: 8px; border: 1px solid #dee2e6;">Points per item</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6; color: #6c757d;">Not used</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6;">Keyword in title</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6; color: #28a745;">Points=25, Keyword="IPA" → 25 pts for any IPA</td>
                        </tr>
                        <tr>
                            <td style="padding: 8px; border: 1px solid #dee2e6;"><strong>Minimum Order</strong></td>
                            <td style="padding: 8px; border: 1px solid #dee2e6;">Bonus points</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6; color: #6c757d;">Not used</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6;">Min. order €</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6; color: #28a745;">Points=200, Min=100 → 200 bonus if order ≥ €100</td>
                        </tr>
                        <tr style="background: #f8f9fa;">
                            <td style="padding: 8px; border: 1px solid #dee2e6;"><strong>First Order</strong></td>
                            <td style="padding: 8px; border: 1px solid #dee2e6;">Welcome bonus</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6; color: #6c757d;">Not used</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6; color: #6c757d;">Not used</td>
                            <td style="padding: 8px; border: 1px solid #dee2e6; color: #28a745;">Points=500 → New customers get 500 points</td>
                        </tr>
                    </table>
                </div>
            '''
        }),
        ('Rule Preview', {
            'fields': ('rule_preview',),
            'description': 'This shows what the rule will do based on your configuration.'
        }),
        ('Status & Priority', {
            'fields': ('is_active', 'priority', 'only_after_registration'),
            'description': 'Higher priority rules are evaluated first. Use this to ensure important rules apply before general ones.'
        }),
        ('Validity Period', {
            'fields': ('valid_from', 'valid_until'),
            'classes': ('collapse',),
            'description': 'Optional: Set a time period when this rule is active. Leave empty for always active.'
        }),
    )

    def rule_summary(self, obj):
        """Display a human-readable summary of the rule in the list view."""
        if obj.rule_type == 'per_euro':
            multiplier = float(obj.multiplier) if obj.multiplier else 0
            # Show as "1 point per €X" for clarity
            if multiplier > 0:
                euros_per_point = 1 / multiplier
                if euros_per_point == int(euros_per_point):
                    return format_html('<span style="color: #28a745;">1 point per €{} spent</span>', int(euros_per_point))
                else:
                    return format_html('<span style="color: #28a745;">{} points per €1 spent</span>', multiplier)
            return format_html('<span style="color: #dc3545;">Not configured</span>')
        elif obj.rule_type == 'per_order':
            return format_html('<span style="color: #28a745;">{} points per order</span>', obj.points)
        elif obj.rule_type == 'product_sku':
            return format_html('<span style="color: #17a2b8;">{} points for SKU "{}"</span>', obj.points, obj.condition_value or '?')
        elif obj.rule_type == 'product_title':
            return format_html('<span style="color: #17a2b8;">{} points for "{}" products</span>', obj.points, obj.condition_value or '?')
        elif obj.rule_type == 'minimum_order':
            return format_html('<span style="color: #ffc107;">{} bonus points on €{}+ orders</span>', obj.points, obj.condition_value or '?')
        elif obj.rule_type == 'first_order':
            return format_html('<span style="color: #6f42c1;">{} welcome bonus points</span>', obj.points)
        return '-'
    rule_summary.short_description = 'Rule Effect'

    def rule_preview(self, obj):
        """Display a detailed preview of what the rule does."""
        if not obj.pk:
            return mark_safe('''
                <div style="background: #fff3cd; padding: 15px; border-radius: 8px; border-left: 4px solid #ffc107;">
                    <strong>👆 Fill in the fields above to see a preview of your rule.</strong><br>
                    <span style="color: #856404;">Select a rule type and configure the points to see how it will work.</span>
                </div>
            ''')

        preview_html = '<div style="background: #d4edda; padding: 15px; border-radius: 8px; border-left: 4px solid #28a745;">'
        preview_html += '<strong style="color: #155724;">✅ Rule Summary:</strong><br><br>'

        if obj.rule_type == 'per_euro':
            multiplier = float(obj.multiplier) if obj.multiplier else 0
            # Calculate example points using actual formula: order_total * multiplier
            pts_25 = int(25 * multiplier)
            pts_50 = int(50 * multiplier)
            pts_100 = int(100 * multiplier)

            if multiplier > 0:
                euros_per_point = 1 / multiplier
                if euros_per_point == int(euros_per_point):
                    explanation = f'<strong>1 point for every €{int(euros_per_point)} spent</strong>'
                else:
                    explanation = f'<strong>{multiplier} points for every €1 spent</strong>'
            else:
                explanation = '<strong style="color: #dc3545;">Multiplier not set!</strong>'

            preview_html += f'''
                <strong>"{obj.name}"</strong> awards {explanation}.<br><br>
                <em>Formula: order total × {multiplier} = points</em><br><br>
                <em>Examples:</em><br>
                • €25 order → €25 × {multiplier} = <strong>{pts_25} points</strong><br>
                • €50 order → €50 × {multiplier} = <strong>{pts_50} points</strong><br>
                • €100 order → €100 × {multiplier} = <strong>{pts_100} points</strong>
            '''
        elif obj.rule_type == 'per_order':
            preview_html += f'''
                <strong>"{obj.name}"</strong> awards <strong>{obj.points} points for every order</strong>.<br><br>
                <em>This is a flat bonus regardless of order value.</em>
            '''
        elif obj.rule_type == 'product_sku':
            preview_html += f'''
                <strong>"{obj.name}"</strong> awards <strong>{obj.points} points</strong> for each product with SKU <strong>"{obj.condition_value}"</strong>.<br><br>
                <em>If a customer orders 3 of this product, they get {obj.points * 3} points.</em>
            '''
        elif obj.rule_type == 'product_title':
            preview_html += f'''
                <strong>"{obj.name}"</strong> awards <strong>{obj.points} points</strong> for each product containing <strong>"{obj.condition_value}"</strong> in the title.<br><br>
                <em>Example: If "{obj.condition_value}" matches "Premium {obj.condition_value} Beer", points are awarded.</em>
            '''
        elif obj.rule_type == 'minimum_order':
            min_val = obj.condition_value or '0'
            preview_html += f'''
                <strong>"{obj.name}"</strong> awards a <strong>{obj.points} point bonus</strong> when order total is <strong>€{min_val} or more</strong>.<br><br>
                <em>This is a one-time bonus per order, not multiplied.</em>
            '''
        elif obj.rule_type == 'first_order':
            preview_html += f'''
                <strong>"{obj.name}"</strong> awards <strong>{obj.points} welcome points</strong> on a customer's <strong>first order ever</strong>.<br><br>
                <em>Only applies once per customer, for their very first purchase.</em>
            '''

        preview_html += '</div>'
        return mark_safe(preview_html)
    rule_preview.short_description = 'What this rule does'

    class Media:
        js = ('loyalty/js/pointsrule_admin.js',)


@admin.register(RewardCategory)
class RewardCategoryAdmin(admin.ModelAdmin):
    list_display = ['name', 'ordering', 'is_active', 'reward_count']
    list_editable = ['ordering', 'is_active']
    search_fields = ['name']
    ordering = ['ordering', 'name']

    def reward_count(self, obj):
        return obj.rewards.filter(is_active=True).count()
    reward_count.short_description = 'Active Rewards'


@admin.register(Reward)
class RewardAdmin(admin.ModelAdmin):
    list_display = ['name', 'category', 'ordering', 'reward_type', 'points_cost', 'is_active', 'has_image', 'redemption_count_display']
    list_editable = ['ordering']
    list_filter = ['category', 'reward_type', 'is_active']
    search_fields = ['name', 'description']
    ordering = ['category', 'ordering', 'points_cost']
    readonly_fields = ['image_preview']

    fieldsets = (
        (None, {
            'fields': ('name', 'description', 'reward_type', 'points_cost', 'category')
        }),
        ('Reward Value', {
            'fields': ('discount_amount', 'discount_percentage', 'shopify_product_id')
        }),
        ('Image', {
            'fields': ('image_url', 'image_preview'),
            'description': 'Auto-fetched from Shopify when saving with a product ID. You can also set a custom URL.'
        }),
        ('Shopify Integration', {
            'fields': ('shopify_discount_code', 'create_shopify_discount')
        }),
        ('Limits', {
            'fields': ('max_redemptions', 'max_per_customer', 'minimum_order_value'),
            'classes': ('collapse',)
        }),
        ('Status & Validity', {
            'fields': ('is_active', 'valid_from', 'valid_until', 'ordering')
        }),
    )

    def redemption_count_display(self, obj):
        return obj.redemption_count
    redemption_count_display.short_description = 'Redemptions'

    def has_image(self, obj):
        if obj.image_url:
            return format_html('<span style="color: green;">Yes</span>')
        return format_html('<span style="color: gray;">No</span>')
    has_image.short_description = 'Image'

    def image_preview(self, obj):
        if obj.image_url:
            return format_html(
                '<img src="{}" style="max-height: 150px; border-radius: 8px;" />',
                obj.image_url
            )
        return 'No image'
    image_preview.short_description = 'Preview'

    def save_model(self, request, obj, form, change):
        """Auto-fetch product image from Shopify if product ID is set and no custom image."""
        if obj.shopify_product_id and not obj.image_url:
            try:
                from users.services import ShopifyService
                service = ShopifyService()
                image_url = service.get_product_image(obj.shopify_product_id)
                if image_url:
                    obj.image_url = image_url
            except Exception as e:
                logger.error(f"Failed to fetch product image: {e}")
        super().save_model(request, obj, form, change)


@admin.register(PointsBalance)
class PointsBalanceAdmin(admin.ModelAdmin):
    list_display = ['user', 'balance', 'lifetime_earned', 'lifetime_spent', 'updated_at']
    search_fields = ['user__email', 'user__first_name', 'user__last_name']
    readonly_fields = ['user', 'lifetime_earned', 'lifetime_spent', 'updated_at']
    ordering = ['-balance']
    actions = ['trigger_full_sync']

    fieldsets = (
        (None, {
            'fields': ('user', 'balance'),
            'description': 'You can manually adjust the balance here. A transaction record will be created automatically.'
        }),
        ('Lifetime Statistics', {
            'fields': ('lifetime_earned', 'lifetime_spent', 'updated_at'),
        }),
    )

    def has_add_permission(self, request):
        return False  # Balances are created automatically

    @admin.action(description='Trigger full points recalculation')
    def trigger_full_sync(self, request, queryset):
        """
        Dispatch full sync tasks for selected users.

        Falls back to running the sync inline when Celery cannot be reached
        (mirrors the plain `manage.py sync_points --type full` command,
        which runs synchronously by default - --async is the opt-in). A
        full sync is a bounded, staff-triggered recalculation for however
        many users got selected here, not a fan-out to customers, so
        blocking the admin request for a handful of users is an acceptable
        trade for "it actually ran" over "silently never happened". This is
        NOT the right pattern for broadcasts (see BroadcastAdmin) - sending
        messages inline would hold the request open while mailing/pushing
        customers, and a timeout mid-send is worse than a clear error.
        """
        from loyalty.tasks import full_sync_user_points

        queued = 0
        ran_sync = 0
        failed = 0
        for balance in queryset:
            if not balance.user.shopify_customer_id:
                continue
            try:
                full_sync_user_points.delay(balance.user.id)
                queued += 1
            except Exception:
                logger.exception(
                    "Could not queue full_sync_user_points for user %s; "
                    "running it synchronously instead",
                    balance.user_id,
                )
                try:
                    full_sync_user_points(balance.user.id)
                    ran_sync += 1
                except Exception:
                    logger.exception(
                        "Synchronous full sync also failed for user %s",
                        balance.user_id,
                    )
                    failed += 1

        if queued:
            self.message_user(request, f"Full sync dispatched for {queued} user(s).")
        if ran_sync:
            self.message_user(
                request,
                f"Task queue unavailable - ran full sync immediately for "
                f"{ran_sync} user(s) instead.",
                level=messages.WARNING,
            )
        if failed:
            self.message_user(
                request,
                f"Full sync could not be queued or run for {failed} user(s). "
                f"Nothing happened for them - see the server logs.",
                level=messages.ERROR,
            )
        if not (queued or ran_sync or failed):
            self.message_user(
                request, "No users with Shopify accounts selected.",
                level=messages.WARNING,
            )

    def save_model(self, request, obj, form, change):
        """Create a transaction record when balance is manually adjusted."""
        if change and 'balance' in form.changed_data:
            from .models import PointsTransaction
            old_balance = PointsBalance.objects.get(pk=obj.pk).balance
            points_diff = obj.balance - old_balance

            if points_diff != 0:
                # lifetime_spent only tracks reward redemptions; manual
                # adjustments go into lifetime_earned (signed)
                obj.lifetime_earned += points_diff

                # Save the balance first
                super().save_model(request, obj, form, change)

                # Create transaction record
                PointsTransaction.objects.create(
                    user=obj.user,
                    transaction_type='adjusted',
                    points=points_diff,
                    balance_after=obj.balance,
                    description=f"Manual adjustment by admin ({request.user.email})"
                )
                return

        super().save_model(request, obj, form, change)


@admin.register(PointsTransaction)
class PointsTransactionAdmin(admin.ModelAdmin):
    list_display = ['user', 'transaction_type', 'points_display', 'balance_after', 'description', 'created_at']
    list_filter = ['transaction_type', 'created_at']
    search_fields = ['user__email', 'description', 'shopify_order_name']
    readonly_fields = ['user', 'transaction_type', 'points', 'balance_after', 'description',
                       'rule', 'reward', 'shopify_order_id', 'shopify_order_name', 'created_at']
    ordering = ['-created_at']

    def points_display(self, obj):
        if obj.points >= 0:
            return format_html('<span style="color: green;">+{}</span>', obj.points)
        return format_html('<span style="color: red;">{}</span>', obj.points)
    points_display.short_description = 'Points'

    def has_add_permission(self, request):
        return False  # Transactions are created by the system

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Redemption)
class RedemptionAdmin(admin.ModelAdmin):
    list_display = ['user', 'reward', 'points_spent', 'status', 'discount_code', 'created_at']
    list_filter = ['status', 'created_at']
    search_fields = ['user__email', 'reward__name', 'discount_code']
    readonly_fields = ['user', 'reward', 'points_spent', 'discount_code',
                       'shopify_discount_id', 'shopify_order_id', 'created_at', 'used_at']
    ordering = ['-created_at']
    actions = ['cancel_and_refund']

    fieldsets = (
        (None, {
            'fields': ('user', 'reward', 'points_spent', 'status')
        }),
        ('Discount Code', {
            'fields': ('discount_code', 'discount_code_used', 'expires_at')
        }),
        ('Shopify', {
            'fields': ('shopify_discount_id', 'shopify_order_id'),
            'classes': ('collapse',)
        }),
        ('Timestamps', {
            'fields': ('created_at', 'used_at'),
            'classes': ('collapse',)
        }),
    )

    @admin.action(description='Cancel and refund points')
    def cancel_and_refund(self, request, queryset):
        """Cancel selected redemptions and refund points to users."""
        from django.db import transaction
        from .models import PointsBalance, PointsTransaction

        refunded_count = 0
        skipped_count = 0

        for redemption in queryset:
            if redemption.status == 'cancelled':
                skipped_count += 1
                continue

            if redemption.discount_code_used:
                self.message_user(
                    request,
                    f"Skipped {redemption}: discount code was already used.",
                    level='warning'
                )
                skipped_count += 1
                continue

            with transaction.atomic():
                # Get or create balance
                balance, _ = PointsBalance.objects.get_or_create(user=redemption.user)

                # Refund points
                balance.balance += redemption.points_spent
                balance.lifetime_spent -= redemption.points_spent
                balance.save()

                # Create refund transaction
                PointsTransaction.objects.create(
                    user=redemption.user,
                    transaction_type='adjusted',
                    points=redemption.points_spent,
                    balance_after=balance.balance,
                    description=f"Refund for cancelled redemption: {redemption.reward.name} (by {request.user.email})",
                    reward=redemption.reward
                )

                # Mark redemption as cancelled
                redemption.status = 'cancelled'
                redemption.save()

                refunded_count += 1

        if refunded_count:
            self.message_user(request, f"Successfully cancelled and refunded {refunded_count} redemption(s).")
        if skipped_count:
            self.message_user(request, f"Skipped {skipped_count} redemption(s) (already cancelled or code used).", level='warning')


@admin.register(ProcessedOrder)
class ProcessedOrderAdmin(admin.ModelAdmin):
    list_display = ['shopify_order_name', 'user', 'order_total', 'points_awarded', 'processed_at']
    search_fields = ['shopify_order_name', 'shopify_order_id', 'user__email']
    readonly_fields = ['user', 'shopify_order_id', 'shopify_order_name',
                       'order_total', 'points_awarded', 'processed_at']
    ordering = ['-processed_at']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

@admin.register(SyncState)
class SyncStateAdmin(admin.ModelAdmin):
    list_display = ['user', 'sync_status', 'last_successful_sync', 'last_shopify_order_id', 'updated_at']
    list_filter = ['sync_status']
    search_fields = ['user__email']
    readonly_fields = ['user', 'sync_status', 'sync_started_at', 'last_successful_sync',
                       'last_shopify_order_id', 'last_error', 'updated_at']
    ordering = ['-updated_at']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ['title', 'notification_type', 'is_active', 'is_visible_display', 'show_from', 'show_until', 'created_at']
    list_filter = ['notification_type', 'is_active', 'created_at']
    search_fields = ['title', 'message']
    ordering = ['-created_at']

    fieldsets = (
        (None, {
            'fields': ('title', 'message', 'notification_type')
        }),
        ('Link (optional)', {
            'fields': ('link_url', 'link_text'),
            'classes': ('collapse',)
        }),
        ('Display Settings', {
            'fields': ('is_active', 'show_from', 'show_until')
        }),
    )

    def is_visible_display(self, obj):
        if obj.is_visible:
            return format_html('<span style="color: green;">Visible</span>')
        return format_html('<span style="color: gray;">Hidden</span>')
    is_visible_display.short_description = 'Status'


@admin.register(BirthdayRewardConfig)
class BirthdayRewardConfigAdmin(admin.ModelAdmin):
    """Single configuration row for the birthday reward."""
    list_display = ['__str__', 'is_active', 'discount_type', 'discount_value',
                    'validity_days', 'send_hour', 'updated_at']
    readonly_fields = ['updated_at']

    fieldsets = (
        ('The offer', {
            'fields': ('is_active', 'discount_type', 'discount_value', 'validity_days'),
            'description': 'Discount value is euros for "Fixed amount off", '
                           'or a percentage (e.g. 10 for 10%) for "Percentage off".'
        }),
        ('Timing', {
            'fields': ('send_hour',),
            'description': 'Send hour is Europe/Amsterdam local time.'
        }),
        ('Meta', {
            'fields': ('updated_at',),
            'classes': ('collapse',)
        }),
    )

    def has_add_permission(self, request):
        # Singleton - only one config row is ever allowed.
        return not BirthdayRewardConfig.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(BirthdayReward)
class BirthdayRewardAdmin(admin.ModelAdmin):
    """Audit trail of issued birthday gifts. Read-only."""
    list_display = ['user', 'year', 'discount_code', 'expires_at', 'issued_at', 'delivery_id']
    list_filter = ['year', 'issued_at']
    search_fields = ['user__email', 'discount_code']
    readonly_fields = ['user', 'year', 'discount_code', 'expires_at', 'issued_at', 'delivery_id']
    ordering = ['-issued_at']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(NotificationRead)
class NotificationReadAdmin(admin.ModelAdmin):
    list_display = ['user', 'notification', 'read_at']
    list_filter = ['read_at']
    search_fields = ['user__email', 'notification__title']
    readonly_fields = ['user', 'notification', 'read_at']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


# ============ Campaigns & raffles (escape hatch) ============
# Day-to-day management happens in the Campagne Studio
# (/admin/campaign-studio/); these plain admins are a mostly read-only
# escape hatch for inspection and emergency edits.

def _studio_link(url, text='Open in Campagne Studio'):
    return format_html('<a href="{}">{}</a>', url, text)


@admin.register(Campaign)
class CampaignAdmin(admin.ModelAdmin):
    list_display = ['name', 'status', 'action_type', 'window_start', 'window_end',
                    'preview_stale', 'studio_link']
    list_filter = ['status', 'action_type', 'preview_stale']
    search_fields = ['name', 'description']
    readonly_fields = ['created_at', 'updated_at', 'resolved_product_ids',
                       'resolved_at', 'studio_link']
    ordering = ['-created_at']

    def studio_link(self, obj):
        return _studio_link(f'/admin/campaign-studio/{obj.pk}/')
    studio_link.short_description = 'Studio'


class CampaignRafflePrizeInline(admin.TabularInline):
    """Read-only view of the prize tiers; the Studio builder owns editing."""
    model = CampaignRafflePrize
    extra = 0
    fields = ['ordering', 'name', 'quantity', 'discount_type',
              'discount_product_gid']
    readonly_fields = fields
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(CampaignRaffle)
class CampaignRaffleAdmin(admin.ModelAdmin):
    inlines = [CampaignRafflePrizeInline]
    list_display = ['prize_name', 'campaign', 'status', 'num_winners', 'draw_at',
                    'entry_mode', 'fulfillment_type', 'studio_link']
    list_filter = ['status', 'entry_mode', 'fulfillment_type']
    search_fields = ['prize_name', 'campaign__name']
    readonly_fields = ['campaign', 'status', 'drawn_at', 'reminder_sent_at']

    def studio_link(self, obj):
        return _studio_link(f'/admin/campaign-studio/{obj.campaign_id}/monitor/')
    studio_link.short_description = 'Studio'


@admin.register(RaffleEntry)
class RaffleEntryAdmin(admin.ModelAdmin):
    list_display = ['user', 'raffle', 'ticket_count', 'seen_at', 'result_seen_at',
                    'created_at']
    list_filter = ['raffle']
    search_fields = ['user__email', 'raffle__prize_name']
    readonly_fields = ['raffle', 'user', 'ticket_count', 'matched_products',
                       'seen_at', 'result_seen_at', 'created_at']
    ordering = ['-created_at']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(CampaignRaffleWinner)
class CampaignRaffleWinnerAdmin(admin.ModelAdmin):
    list_display = ['user', 'raffle', 'prize', 'fulfillment_status', 'prize_code',
                    'redeemed_at', 'drawn_at']
    list_filter = ['fulfillment_status', 'raffle']
    search_fields = ['user__email', 'prize_code', 'raffle__prize_name']
    readonly_fields = ['raffle', 'user', 'prize', 'prize_code', 'shopify_discount_id',
                       'code_expires_at', 'result_delivery_id', 'drawn_at']
    ordering = ['-drawn_at']

    def has_add_permission(self, request):
        return False


@admin.register(CampaignAward)
class CampaignAwardAdmin(admin.ModelAdmin):
    list_display = ['user', 'campaign', 'points_awarded', 'discount_code',
                    'created_at']
    list_filter = ['campaign']
    search_fields = ['user__email', 'campaign__name', 'discount_code']
    readonly_fields = ['campaign', 'user', 'points_awarded', 'points_transaction',
                       'discount_code', 'shopify_discount_id',
                       'notified_delivery_id', 'created_at']
    ordering = ['-created_at']


# Proxy model so the Puntentool gets a clickable entry on the admin index under
# Loyalty (same trick as CampagneStudio below); its "changelist" is a redirect
# to /admin/points-tool/. Proxying PointsTransaction because that is what the
# tool writes.
class PuntenTool(PointsTransaction):
    class Meta:
        proxy = True
        verbose_name = 'Puntentool'
        verbose_name_plural = 'Puntentool'


@admin.register(PuntenTool)
class PuntenToolAdmin(admin.ModelAdmin):
    # The tool's views enforce staff_member_required themselves; every staff
    # user should see and reach the entry regardless of model permissions.
    def has_module_permission(self, request):
        return request.user.is_staff

    def has_view_permission(self, request, obj=None):
        return request.user.is_staff

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        return HttpResponseRedirect(reverse('points_tool:index'))


# Proxy model so the Studio gets a clickable entry on the admin index under
# Loyalty (same trick as analytics.DashboardProxy); its "changelist" is a
# redirect to /admin/campaign-studio/.
class CampagneStudio(Campaign):
    class Meta:
        proxy = True
        verbose_name = 'Campagne Studio'
        verbose_name_plural = 'Campagne Studio'


@admin.register(CampagneStudio)
class CampagneStudioAdmin(admin.ModelAdmin):
    # The Studio views enforce staff_member_required themselves; every staff
    # user should see and reach the entry regardless of model permissions.
    def has_module_permission(self, request):
        return request.user.is_staff

    def has_view_permission(self, request, obj=None):
        return request.user.is_staff

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        return HttpResponseRedirect(reverse('studio:campaign_list'))

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(CampaignPreview)
class CampaignPreviewAdmin(admin.ModelAdmin):
    list_display = ['campaign', 'status', 'created_at', 'finished_at']
    list_filter = ['status']
    search_fields = ['campaign__name']
    readonly_fields = ['campaign', 'status', 'error', 'result', 'created_at',
                       'finished_at']
    ordering = ['-created_at']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(ServiceGrant)
class ServiceGrantAdmin(admin.ModelAdmin):
    """External grants (hob). Read-only: mutations go through the service
    API so the audit trail and idempotency guarantees stay intact."""
    list_display = ['dedupe_key', 'source', 'points', 'status', 'user',
                    'reason', 'phone', 'created_at', 'granted_at']
    list_filter = ['status', 'source']
    search_fields = ['dedupe_key', 'reason', 'email', 'phone',
                     'shopify_customer_id', 'user__email']
    readonly_fields = [f.name for f in ServiceGrant._meta.fields]
    ordering = ['-created_at']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(DeckGift)
class DeckGiftAdmin(admin.ModelAdmin):
    """Bierhoppen deck gift — MEMBER-ONLY (the guest swipe funnel never
    sees these, a legal constraint on undisclosed chance-based rewards for
    anonymous visitors)."""
    list_display = ['name', 'gift_type', 'mode', 'active', 'window_start',
                    'window_end', 'total_cap', 'claimed_count']
    list_filter = ['gift_type', 'mode', 'active']
    search_fields = ['name', 'card_title']
    readonly_fields = ['created_at', 'updated_at', 'claimed_count']
    ordering = ['-created_at']

    fieldsets = (
        (None, {
            'fields': ('name', 'card_title', 'card_body', 'gift_type', 'active'),
        }),
        ('Puntencadeau', {
            'fields': ('points',),
            'description': 'Advies: houd de waarde onder €449 i.v.m. '
                           'kansspelbelasting bij willekeurige cadeaus.',
        }),
        ('Kortingscode / gratis product', {
            'fields': ('discount_type', 'discount_value', 'discount_product_gid',
                      'discount_validity_days', 'discount_title'),
        }),
        ('Aanbiedingslogica', {
            'fields': ('mode', 'odds', 'window_start', 'window_end'),
            'description': "'Willekeurig' rolt 1 op de N decks, deterministisch "
                           "per (cadeau, lid, dag) — een opnieuw opgebouwde deck "
                           "rolt nooit een ander antwoord.",
        }),
        ('Kansspel-limieten', {
            'fields': ('total_cap', 'terms_url'),
            'description': "Houd de totale potwaarde ≤ €4.500 voor het "
                           "kleine-kansspelregime. Spelvoorwaarden zijn "
                           "VERPLICHT bij willekeurige cadeaus.",
        }),
        ('Metadata', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',),
        }),
    )

    def claimed_count(self, obj):
        if not obj.pk:
            return '-'
        return obj.awards.filter(status=DeckGiftAward.STATUS_CLAIMED).count()
    claimed_count.short_description = 'Aantal geclaimd'


@admin.register(DeckGiftAward)
class DeckGiftAwardAdmin(admin.ModelAdmin):
    """Read-only: awards are only ever written by the claim/offer service."""
    list_display = ['gift', 'user', 'status', 'deck_date', 'resolved_at',
                    'discount_code']
    list_filter = ['status', 'gift']
    search_fields = ['user__email', 'gift__name', 'discount_code']
    readonly_fields = [f.name for f in DeckGiftAward._meta.fields]
    ordering = ['-offered_at']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
