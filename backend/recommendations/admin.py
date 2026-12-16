from django.contrib import admin
from .models import (UntappdProfile, Favorite, SwipeSettings, BeerSwipe,
                     SwipeEvent, SwipeDeck, UserTasteProfile,
                     GuestSession, GuestSwipe, DeckBoost)


@admin.register(UntappdProfile)
class UntappdProfileAdmin(admin.ModelAdmin):
    list_display = ['user', 'username', 'linked_at', 'last_synced']
    search_fields = ['user__email', 'username']
    readonly_fields = ['linked_at', 'last_synced']


@admin.register(Favorite)
class FavoriteAdmin(admin.ModelAdmin):
    list_display = ['user', 'title', 'style', 'price', 'created_at']
    list_filter = ['style', 'created_at']
    search_fields = ['user__email', 'title', 'vendor']
    readonly_fields = ['created_at']


# --- Bierhoppen (daily beer swipe) -----------------------------------------

@admin.register(SwipeSettings)
class SwipeSettingsAdmin(admin.ModelAdmin):
    """Single settings row for Bierhoppen."""
    list_display = ['__str__', 'enabled', 'deck_size', 'dislike_cooldown_days',
                    'skip_cooldown_days', 'guest_enabled', 'guest_deck_size',
                    'updated_at']
    readonly_fields = ['updated_at']

    fieldsets = (
        ('Deck', {
            'fields': ('enabled', 'deck_size'),
            'description': 'Enabled off hides every Bierhoppen entry point in the app.'
        }),
        ('Cooldowns', {
            'fields': ('dislike_cooldown_days', 'skip_cooldown_days'),
            'description': 'How long before a disliked / skipped beer may return '
                           'to someone\'s deck. Likes never return.'
        }),
        ('Uitsluitingen', {
            'fields': ('excluded_tags', 'excluded_product_types', 'excluded_styles'),
            'description': 'Comma-separated, case-insensitive.'
        }),
        ('Gastfunnel', {
            'fields': ('guest_enabled', 'guest_deck_size'),
            'description': 'Publieke swipe-funnel voor anonieme bezoekers — eigen '
                           'kill switch, onafhankelijk van "enabled" hierboven.'
        }),
        ('Meta', {'fields': ('updated_at',), 'classes': ('collapse',)}),
    )

    def has_add_permission(self, request):
        # Singleton — only one settings row is ever allowed.
        return not SwipeSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(BeerSwipe)
class BeerSwipeAdmin(admin.ModelAdmin):
    """Latest verdict per (user, product). Read-only."""
    list_display = ['user', 'title', 'verdict', 'style', 'deck_date',
                    'times_swiped', 'boosted', 'updated_at']
    list_filter = ['verdict', 'boosted', 'deck_date']
    search_fields = ['user__email', 'title']
    ordering = ['-updated_at']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]


@admin.register(SwipeEvent)
class SwipeEventAdmin(admin.ModelAdmin):
    """Append-only raw swipe history. Read-only."""
    list_display = ['user', 'product_id', 'verdict', 'source', 'style',
                    'deck_date', 'boosted', 'created_at']
    list_filter = ['verdict', 'source', 'boosted', 'deck_date']
    search_fields = ['user__email', 'product_id', 'style', 'vendor']
    ordering = ['-created_at']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]


@admin.register(SwipeDeck)
class SwipeDeckAdmin(admin.ModelAdmin):
    """Persisted daily decks. Read-only."""
    list_display = ['user', 'date', 'card_count', 'completed_at', 'created_at']
    list_filter = ['date', 'completed_at']
    search_fields = ['user__email']
    ordering = ['-date']

    def card_count(self, obj):
        return len(obj.items or [])
    card_count.short_description = 'Kaarten'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]


@admin.register(UserTasteProfile)
class UserTasteProfileAdmin(admin.ModelAdmin):
    """Nightly-distilled swipe taste profiles. Read-only."""
    list_display = ['user', 'total_likes', 'total_dislikes', 'total_skips',
                    'computed_at']
    search_fields = ['user__email']
    ordering = ['-computed_at']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]


# --- Bierhoppen public guest funnel ----------------------------------------

@admin.register(GuestSession)
class GuestSessionAdmin(admin.ModelAdmin):
    """Anonymous swipe sessions. No PII — only the opaque token. Read-only."""
    list_display = ['token', 'campaign_code', 'card_count', 'claimed_by',
                    'claimed_at', 'created_at']
    list_filter = ['created_at']
    search_fields = ['token', 'campaign_code', 'claimed_by__email']
    ordering = ['-created_at']

    def card_count(self, obj):
        return len(obj.deck_items or [])
    card_count.short_description = 'Kaarten'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]


@admin.register(GuestSwipe)
class GuestSwipeAdmin(admin.ModelAdmin):
    """Latest verdict per (session, product). Read-only."""
    list_display = ['session', 'product_id', 'title', 'verdict', 'style',
                    'boosted', 'updated_at']
    list_filter = ['verdict', 'boosted']
    search_fields = ['session__token', 'product_id', 'title']
    ordering = ['-updated_at']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]


# --- Bierhoppen DeckBoost ("Mart heeft een nieuw bier met goede marge") ----

@admin.register(DeckBoost)
class DeckBoostAdmin(admin.ModelAdmin):
    """Admin-editable campaigns that push one product into decks for a period."""
    list_display = ['product_id', 'label', 'start_date', 'end_date', 'active',
                    'applies_to_guests', 'updated_at']
    list_filter = ['active', 'applies_to_guests']
    search_fields = ['product_id', 'label']
    readonly_fields = ['created_at', 'updated_at']
    ordering = ['-start_date', 'id']

    fieldsets = (
        (None, {
            'fields': ('product_id', 'label', 'active'),
            'description': 'Let op: de normale filters blijven altijd gelden — '
                           'geen voorraad, geen foto of een uitgesloten tag/'
                           'type/stijl betekent gewoonweg geen boost die dag.',
        }),
        ('Venster', {
            'fields': ('start_date', 'end_date'),
            'description': 'Inclusief: het product krijgt een gegarandeerde '
                           'plek op elke dag in dit bereik, zolang "Active" '
                           'aan staat.',
        }),
        ('Gastfunnel', {
            'fields': ('applies_to_guests',),
            'description': 'Ook een gegarandeerde plek geven in de publieke '
                           '(anonieme) gast-deck.',
        }),
        ('Meta', {'fields': ('created_at', 'updated_at'), 'classes': ('collapse',)}),
    )
