import logging

from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.utils import timezone

from .validators import validate_birthdate

User = get_user_model()
logger = logging.getLogger(__name__)


class EmailTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Custom JWT serializer that uses email instead of username."""
    username_field = 'email'


class RegisterSerializer(serializers.ModelSerializer):
    # Declared explicitly so the model field's UniqueValidator does not
    # pre-empt validate_email(). It fires first on an exact match and its
    # message ("user with this email already exists") offers no way forward —
    # a dead end for someone who just scanned a flyer and landed here.
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, validators=[validate_password])
    password_confirm = serializers.CharField(write_only=True)
    # Optional: existing clients that never send a birthdate keep working.
    # When it IS supplied it goes through exactly the same rule as the
    # birthdate endpoint, so an under-18 registration fails.
    birthdate = serializers.DateField(
        required=False,
        allow_null=True,
        validators=[validate_birthdate],
    )
    # Flyer code (?ref=CODE or typed by hand). Never a validation error: an
    # unknown or expired code must not block an account, it just wins no bonus.
    signup_code = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        max_length=64,
        write_only=True,
    )
    # Optional at signup. Same precedent as signup_code just above: an
    # unparseable number must never block account creation, so this is a
    # plain CharField with no phone validator — normalize_phone() runs in
    # create() and a parse failure just leaves phone_e164 empty.
    phone = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        max_length=50,
    )

    class Meta:
        model = User
        fields = ['email', 'password', 'password_confirm', 'first_name', 'last_name',
                  'birthdate', 'signup_code', 'phone']

    def validate_email(self, value):
        # Stored lowercase so login and password reset are case-insensitive
        # regardless of what the phone keyboard capitalized.
        value = value.lower()
        if User.objects.filter(email__iexact=value).exists():
            # Names the way out. Someone arriving from a flyer QR lands on the
            # register screen, and "already exists" alone is a dead end.
            raise serializers.ValidationError(
                'A user with this email already exists. Please log in instead.'
            )
        return value

    def validate(self, attrs):
        if attrs['password'] != attrs['password_confirm']:
            raise serializers.ValidationError({'password_confirm': 'Passwords do not match.'})
        return attrs

    def create(self, validated_data):
        validated_data.pop('password_confirm')
        birthdate = validated_data.get('birthdate')
        signup_code = validated_data.pop('signup_code', '')
        phone = (validated_data.pop('phone', '') or '').strip()
        user = User.objects.create_user(
            username=validated_data['email'],
            email=validated_data['email'],
            password=validated_data['password'],
            first_name=validated_data.get('first_name', ''),
            last_name=validated_data.get('last_name', ''),
        )
        if birthdate:
            user.birthdate = birthdate
            user.birthdate_set_at = timezone.now()
            user.save(update_fields=['birthdate', 'birthdate_set_at'])

        if phone:
            # An unparseable phone must never block account creation (same
            # precedent as signup_code below): the raw value is always
            # stored, phone_e164 stays '' when it can't be parsed. Wrapped
            # in try/except even though normalize_phone() itself never
            # raises, so an unforeseen failure still can't cost the account.
            phone_e164 = ''
            try:
                from .phone import normalize_phone
                phone_e164 = normalize_phone(phone).get('e164', '')
            except Exception as e:
                logger.error(f"Phone normalization failed for {user.email}: {e}")
            user.phone = phone
            user.phone_e164 = phone_e164
            user.save(update_fields=['phone', 'phone_e164'])

        if signup_code:
            # Records the code on the user (raw always, FK only when usable).
            # Awarding the bonus happens in the view. Guarded here too: a
            # misconfigured flyer must cost someone a bonus, never an account.
            try:
                from .services.signup_codes import attach_signup_code
                attach_signup_code(user, signup_code)
            except Exception as e:
                logger.error(
                    f"Attaching signup code '{signup_code}' to {user.email} "
                    f"failed: {e}",
                    exc_info=True,
                )

        return user


class UserSerializer(serializers.ModelSerializer):
    birthdate_locked = serializers.BooleanField(read_only=True)
    # Derived, read-only category for the "no points/orders yet" home card.
    # A SerializerMethodField on purpose: it must NEVER be a plain pass-
    # through of User.shopify_link_last_error. That raw string encodes
    # another member's internal user id ('duplicate:<user_id>') or a
    # Shopify customer id ('phone_conflict:<shopify_customer_id>') — PII-
    # adjacent identifiers with no business leaving the server. link_status
    # exposes only the CATEGORY (linked / needs_help / api_error /
    # needs_phone / searching), computed in exactly one place
    # (User.link_status in models.py — see that property's docstring).
    # Do not add shopify_link_last_error to `fields` below, here or on any
    # other serializer, and do not change this field to read straight from
    # that column.
    link_status = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ['id', 'email', 'first_name', 'last_name', 'phone', 'shopify_customer_id',
                  'shopify_linked_at', 'date_joined', 'birthdate', 'birthdate_locked',
                  'link_status', 'is_staff']
        # birthdate is read-only here on purpose: it may only be written
        # through PATCH /api/users/me/birthdate/, which enforces the lock.
        # phone is read-only too: it may only be written through
        # PATCH /api/users/me/phone/ (the dedicated endpoint re-normalizes
        # phone_e164 and attempts a link; PATCH /users/me/ never does).
        # email IS writable here (the view is where its Shopify side effect
        # lives - UserMeView.patch attempts a link, or backfills the email
        # onto an already-linked member's Shopify customer; see
        # UserMeView._sync_shopify_email).
        read_only_fields = ['id', 'phone', 'shopify_customer_id', 'shopify_linked_at', 'date_joined',
                            'birthdate', 'birthdate_locked', 'is_staff']

    def get_link_status(self, obj):
        return obj.link_status


class BirthdateSerializer(serializers.Serializer):
    """Write serializer for PATCH /api/users/me/birthdate/."""
    birthdate = serializers.DateField(validators=[validate_birthdate])


class PhoneSerializer(serializers.Serializer):
    """
    Write serializer for PATCH /api/users/me/phone/.

    Deliberately NOT the same tolerance as RegisterSerializer.phone. There,
    the phone is incidental to signing up, so an unparseable value is
    stored as-is with phone_e164 left empty rather than blocking account
    creation (see RegisterSerializer.create and users/phone.py). Here the
    member is explicitly submitting a phone number so the app can go find
    their Shopify orders with it — silently accepting a number we can
    never search Shopify with would just leave them staring at the same
    "needs_phone" card with no idea why, so this endpoint rejects an
    unparseable number with a 400 instead.
    """
    phone = serializers.CharField(max_length=50)

    def validate_phone(self, value):
        from .phone import normalize_phone

        value = value.strip()
        normalized = normalize_phone(value)
        if not normalized['e164']:
            raise serializers.ValidationError(
                "We couldn't recognise this as a valid phone number. "
                "Please check the country code and try again."
            )
        # Stashed for the view: validated_data only carries the raw 'phone'
        # CharField value, and normalize_phone is a pure function, so the
        # view reuses this result instead of parsing the same string twice.
        self.normalized_phone = normalized
        return value


class PasswordResetRequestSerializer(serializers.Serializer):
    email = serializers.EmailField()


class PasswordResetConfirmSerializer(serializers.Serializer):
    token = serializers.CharField()
    uid = serializers.CharField()
    password = serializers.CharField(validators=[validate_password])
    password_confirm = serializers.CharField()

    def validate(self, attrs):
        if attrs['password'] != attrs['password_confirm']:
            raise serializers.ValidationError({'password_confirm': 'Passwords do not match.'})
        return attrs
