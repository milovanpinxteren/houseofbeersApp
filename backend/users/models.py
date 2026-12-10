from datetime import timedelta

from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager as DjangoUserManager
from django.db import models
from django.db.models import Q
from django.utils import timezone

# last_active_at is written at most once per this window per user, so a chatty
# session costs one UPDATE rather than one per request. The field is used for
# audience segmentation ("nobody who has visited in 90 days"), where
# quarter-hour precision is far more than enough.
LAST_ACTIVE_THROTTLE = timedelta(minutes=15)


class UserManager(DjangoUserManager):
    def get_by_natural_key(self, username):
        """
        Case-insensitive email lookup, exact match first.

        Exact-first matters: a handful of legacy accounts exist in
        case-duplicate pairs (e.g. Foo@x.com and foo@x.com are different
        users), and both must stay reachable with the casing they registered.
        """
        try:
            return self.get(**{self.model.USERNAME_FIELD: username})
        except self.model.DoesNotExist:
            matches = self.filter(
                **{f"{self.model.USERNAME_FIELD}__iexact": username}
            )
            if len(matches) == 1:
                return matches[0]
            raise

    def unlinked_from_shopify(self):
        """
        Users with no Shopify customer id.

        Both NULL and '' count as unlinked — sync_all_users used to filter
        on __isnull only, which silently skipped every row where linking had
        been tried and left an empty string instead of NULL (210 of the
        production unlinked rows were like this). This is the one place that
        definition lives; the admin filter and the nightly relink task both
        use it via `User.UNLINKED_SHOPIFY_Q` to stay in sync with it.
        """
        return self.filter(self.model.UNLINKED_SHOPIFY_Q)


class User(AbstractUser):
    """Custom user model with Shopify integration."""

    email = models.EmailField(unique=True)

    # Second join key to Shopify, besides email. Added because 153 of 743
    # users were stuck on shopify_link_last_error='not_found': many are
    # shop-floor/POPUP members who ordered via WhatsApp, whose Shopify
    # customer record carries a phone number but no usable email. Optional
    # at signup; an unparseable value never blocks account creation (see
    # RegisterSerializer.create and users/phone.py).
    phone = models.CharField(
        max_length=50,
        blank=True,
        default='',
        help_text="Phone number exactly as the member typed it at signup."
    )
    # Normalised E.164 form of `phone` ('' when unparseable). Indexed
    # because ShopifyService.link_customer_to_user filters/searches on it.
    phone_e164 = models.CharField(
        max_length=32,
        blank=True,
        default='',
        db_index=True,
        help_text="Normalised E.164 phone number, used as the second "
                  "Shopify join key when the email lookup finds nothing."
    )

    shopify_customer_id = models.CharField(max_length=255, blank=True, null=True)
    shopify_linked_at = models.DateTimeField(blank=True, null=True)
    shopify_link_attempted_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text="Last time a Shopify link attempt was made for this user, "
                  "successful or not."
    )
    shopify_link_last_error = models.CharField(
        max_length=255,
        blank=True,
        default='',
        help_text="Outcome of the last Shopify link attempt when it did not "
                  "link: 'not_found', 'api_error', or 'duplicate:<user_id>'. "
                  "Empty when the last attempt succeeded or none was made."
    )

    # Shared definition of "unlinked" (NULL or '' shopify_customer_id), so the
    # manager method, the admin list filter and the nightly relink task all
    # agree on the same set of rows.
    UNLINKED_SHOPIFY_Q = Q(shopify_customer_id__isnull=True) | Q(shopify_customer_id='')

    # Birthday rewards. Validated 18+ wherever it is set (see users.validators).
    birthdate = models.DateField(
        blank=True,
        null=True,
        help_text="Date of birth. Must be 18+. Locked once a birthday gift has been issued."
    )
    birthdate_set_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text="When the birthdate was last set. Used for the anti-abuse lead time."
    )

    # Where this member came from. The FK is set only when the code was
    # actually redeemable at registration; signup_code_raw keeps whatever they
    # arrived with — including a mistyped or long-expired flyer code, because
    # "this flyer is still pulling people in" is worth knowing even when no
    # bonus was paid out.
    signup_code = models.ForeignKey(
        'users.SignupCode',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='signups',
    )
    signup_code_raw = models.CharField(
        max_length=64,
        blank=True,
        default='',
        help_text="The code as it arrived (QR or typed), valid or not."
    )
    # The once-ever marker for the welcome bonus. Checked and set under a row
    # lock in the same transaction as the points write, so a retried request
    # or a double-submitted form cannot pay out twice. "Registration happens
    # once" is not a guard we are willing to lean on.
    welcome_bonus_awarded_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text="When the signup-code welcome bonus was paid out. Set once, ever."
    )

    # Last time the user did anything in the app. Indexed because segment
    # queries filter on it.
    last_active_at = models.DateTimeField(
        blank=True,
        null=True,
        db_index=True,
        help_text="Last recorded activity. Updated from analytics.tracker.track()."
    )

    objects = UserManager()

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['username']

    class Meta:
        db_table = 'users'

    def __str__(self):
        return self.email

    def touch_last_active(self) -> bool:
        """
        Record that the user was just active. Returns True if it wrote.

        Throttled to one write per LAST_ACTIVE_THROTTLE, and written with a
        queryset UPDATE so it touches exactly one column - no signals, no
        auto_now fields, and no clobbering of concurrent writes to the row.
        """
        now = timezone.now()

        if self.last_active_at and (now - self.last_active_at) < LAST_ACTIVE_THROTTLE:
            return False

        User.objects.filter(pk=self.pk).update(last_active_at=now)
        self.last_active_at = now
        return True

    # link_status values. Five, and exactly five: the home-screen card that
    # explains an unlinked account switches on these, never on the raw
    # shopify_link_last_error string (see link_status below for why).
    LINK_STATUS_LINKED = 'linked'
    LINK_STATUS_NEEDS_HELP = 'needs_help'
    LINK_STATUS_API_ERROR = 'api_error'
    LINK_STATUS_NEEDS_PHONE = 'needs_phone'
    LINK_STATUS_SEARCHING = 'searching'

    @property
    def link_status(self) -> str:
        """
        One of five coarse categories derived from shopify_customer_id and
        shopify_link_last_error, for the app's "no points/orders yet" home
        card. This is the SINGLE SOURCE OF TRUTH for that derivation — the
        serializer's `link_status` field and the phone endpoint's response
        both call this property rather than re-deriving it.

        SECURITY: shopify_link_last_error itself must never reach the
        client. 'duplicate:<other_user_id>' leaks another member's internal
        user id; 'phone_conflict:<shopify_customer_id>' leaks a Shopify
        customer id. Both are PII-adjacent identifiers that have no business
        in a mobile app response. link_status exists precisely so the
        client learns the CATEGORY (needs manual help vs. needs a phone
        number vs. a transient API failure) without ever seeing the
        identifiers baked into the raw error string. Do not add a
        serializer field, admin API, or log line that echoes
        shopify_link_last_error back to a member-facing surface.

        - 'linked': shopify_customer_id is set.
        - 'needs_help': unlinked, and the last error is a conflict a human
          has to resolve (another user already holds that Shopify customer,
          or a phone match hit a different person's email).
        - 'api_error': unlinked, and the last link attempt failed because
          Shopify itself didn't answer (not a genuine "no such customer").
        - 'needs_phone': unlinked, no conflict/API error, and there is no
          phone number on file yet to try as the second join key.
        - 'searching': unlinked, no conflict/API error, and a phone number
          IS on file — the nightly sweep (or a retry) may still find a
          match.
        """
        if self.shopify_customer_id:
            return self.LINK_STATUS_LINKED

        error = self.shopify_link_last_error or ''
        if error.startswith('duplicate:') or error.startswith('phone_conflict:'):
            return self.LINK_STATUS_NEEDS_HELP
        if error == 'api_error':
            return self.LINK_STATUS_API_ERROR
        if not self.phone_e164:
            return self.LINK_STATUS_NEEDS_PHONE
        return self.LINK_STATUS_SEARCHING

    @property
    def birthdate_locked(self) -> bool:
        """
        The birthdate can be set once; after that it is locked in-app
        (admin can still correct it). Set-once is also the anti-abuse rule:
        nobody can move their birthday around to farm gifts.
        """
        return self.birthdate is not None


from .models_signup import *  # noqa: E402,F401,F403
