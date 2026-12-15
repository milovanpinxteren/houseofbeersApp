"""
Django settings for House of Beers API.
"""

import sys
from pathlib import Path
from datetime import timedelta
from decouple import config, Csv
import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = config('SECRET_KEY', default='django-insecure-dev-key-change-in-production')
DEBUG = config('DEBUG', default=True, cast=bool)
ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='localhost,127.0.0.1', cast=Csv())

# CSRF trusted origins (for Django admin behind proxy)
CSRF_TRUSTED_ORIGINS = config(
    'CSRF_TRUSTED_ORIGINS',
    default='',
    cast=Csv()
) or []

# Application definition
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    # Third party
    'rest_framework',
    'rest_framework_simplejwt',
    'corsheaders',
    # Local
    'users',
    'loyalty',
    'recommendations',
    'analytics',
    'community',
    'events',
    'notifications',
    'fulfillment',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# Database
# Use DATABASE_URL if available (production), otherwise SQLite (development)
DATABASE_URL = config('DATABASE_URL', default='')
if DATABASE_URL:
    DATABASES = {
        'default': dj_database_url.parse(DATABASE_URL, conn_max_age=600)
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
            # Dev-only: the livestream poll writes presence every 3s, and
            # concurrent runserver threads otherwise hit "database is
            # locked" (production runs Postgres and is unaffected).
            'OPTIONS': {'timeout': 20},
        }
    }

# Custom user model
AUTH_USER_MODEL = 'users.User'

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# Internationalization
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Europe/Amsterdam'
USE_I18N = True
USE_TZ = True

# Static files
STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

# WhiteNoise for serving static files in production
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

# Logging: without an explicit config, app-level logger.info() never reaches
# the console (Python's last-resort handler only emits WARNING+), which makes
# production issues like "was the password reset mail sent?" undiagnosable
# from Dokku logs. Route everything to stdout at INFO.
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'simple': {
            'format': '{levelname} {asctime} {name} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'simple',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'INFO',
    },
}

# Default primary key field type
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# REST Framework
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    # Scopes for the Bierhoppen PUBLIC guest funnel (recommendations/views_guest.py)
    # — every endpoint there is AllowAny, so these are IP-throttled via DRF's
    # ScopedRateThrottle rather than UserRateThrottle.
    'DEFAULT_THROTTLE_RATES': {
        'guest_start': '10/hour',
        'guest_swipe': '60/min',
        'guest_more': '30/hour',
        'guest_pack': '10/hour',
        'guest_claim': '10/hour',
        'guest_cart': '30/hour',
    },
}

# JWT Settings
SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=30),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'AUTH_HEADER_TYPES': ('Bearer',),
}

# CORS
CORS_ALLOWED_ORIGINS = config(
    'CORS_ALLOWED_ORIGINS',
    default='http://localhost:8081,http://localhost:19006',
    cast=Csv()
)
CORS_ALLOW_CREDENTIALS = True

# Shopify
SHOPIFY_STORE_URL = config('SHOPIFY_STORE_URL', default='')
SHOPIFY_ACCESS_TOKEN = config('SHOPIFY_ACCESS_TOKEN', default='')
# Location that receives inventory for products the app creates itself
# (livestream prize fulfillment). Bare numeric id or full
# gid://shopify/Location/<id> — both accepted. Empty = prize products are
# created untracked (no inventory step).
SHOPIFY_LOCATION_ID = config('SHOPIFY_LOCATION_ID', default='')

# Beer Recommender service
RECOMMENDER_API_URL = config(
    'RECOMMENDER_API_URL', default='https://recommendation.houseofbeers.nl/api'
)
RECOMMENDER_API_KEY = config('RECOMMENDER_API_KEY', default='')

# Service-to-service API (/api/service/...) — shared secret for HMAC-signed
# requests from trusted internal callers (hob). Empty = API disabled.
SERVICE_API_HMAC_SECRET = config('SERVICE_API_HMAC_SECRET', default='')

# Email SMTP (Hostinger)
EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST = config('EMAIL_HOST', default='smtp.hostinger.com')
EMAIL_PORT = config('EMAIL_PORT', default=465, cast=int)
EMAIL_USE_TLS = config('EMAIL_USE_TLS', default=False, cast=bool)
EMAIL_USE_SSL = config('EMAIL_USE_SSL', default=True, cast=bool)
EMAIL_HOST_USER = config('EMAIL_HOST_USER', default='')
EMAIL_HOST_PASSWORD = config('EMAIL_HOST_PASSWORD', default='')
DEFAULT_FROM_EMAIL = config('DEFAULT_FROM_EMAIL', default='noreply@houseofbeers.nl')

# Password Reset
PASSWORD_RESET_TIMEOUT = 3600  # 1 hour
FRONTEND_URL = config('FRONTEND_URL', default='http://localhost:8081')
# Where the PWA lives. Reset links MUST point here, not at this backend:
# iOS saves the password suggested on the reset page under the serving
# domain, so a reset on appadmin.houseofbeers.nl stores a password the app
# domain can never autofill (members ended up locked out in a reset loop).
APP_URL = config('APP_URL', default='https://app.houseofbeers.nl')

# Cache
# Shared Redis cache in production so state that must be consistent across
# gunicorn workers (DRF throttle counters in particular) is not held in
# per-process memory. Falls back to local memory when REDIS_URL is unset.
_REDIS_URL = config('REDIS_URL', default='')
if _REDIS_URL:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.redis.RedisCache',
            'LOCATION': _REDIS_URL,
        }
    }
elif 'test' in sys.argv:
    # Tests must never share cache state between runs: the file cache
    # below persists DRF throttle counters on disk, which made the
    # sixpack-checkout tests 429 after a few suite runs (2026-12-14).
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        }
    }
else:
    # File-based in dev (no Redis): survives runserver restarts, which
    # matters since the Bierhoppen rich-catalog warm is a full Shopify
    # walk — losing it on every restart burns the GraphQL throttle budget
    # (observed 2026-12-14). Dev-only; production always has REDIS_URL.
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.filebased.FileBasedCache',
            'LOCATION': str(BASE_DIR / '.dev_cache'),
            # DRF throttle counters churn a cache entry per request; at the
            # default MAX_ENTRIES=300 the file cache then culls HALF its
            # entries at random, which evicted the big rich-catalog entry
            # mid-session (observed 2026-12-14). Dev-only setting.
            'OPTIONS': {'MAX_ENTRIES': 20000},
        }
    }

# Celery Configuration
CELERY_BROKER_URL = config('REDIS_URL', default='redis://localhost:6379/0')
CELERY_RESULT_BACKEND = config('REDIS_URL', default='redis://localhost:6379/0')
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = 'Europe/Amsterdam'

# Periodic task schedule (celery beat)
from celery.schedules import crontab
CELERY_BEAT_SCHEDULE = {
    # No periodic partial sync: the nightly sweep catches everyone, and the
    # in-app sync button covers users who want their points right now.
    # (Removed 2026-08-10: it polled Shopify once per user every 3 hours,
    # ~2,000 API calls/day for ~24 orders/day.)
    'nightly-intermediate-sync': {
        'task': 'loyalty.tasks.periodic_intermediate_sync',
        'schedule': crontab(hour=3, minute=0),  # 3:00 AM Amsterdam time
    },
    # Re-resolves campaign tag/collection product snapshots and completes
    # non-raffle campaigns whose window has ended. After the 3:00 order sync
    # so completion sees that night's final progress.
    'refresh-campaign-snapshots': {
        'task': 'loyalty.tasks.refresh_campaign_snapshots',
        'schedule': crontab(hour=3, minute=30),
    },
    # Retries the Shopify customer lookup for every still-unlinked user.
    # Backstop for the find_customer_by_email bugs fixed 2026-12-09
    # (unencoded '+' emails, first-result-wins instead of exact match) —
    # existing unlinked rows need a retry, not just new signups. After the
    # 3:30 snapshot refresh, before the hourly :05/:10/:20 slots; checked
    # against every crontab() entry in this schedule for a collision, none
    # at hour=3 minute=45.
    'relink-unlinked-users': {
        'task': 'users.tasks.relink_unlinked_users',
        'schedule': crontab(hour=3, minute=45),
    },
    # Runs hourly but only acts at BirthdayRewardConfig.send_hour, so the
    # send hour is admin-tunable without touching this schedule. Also catches
    # up on birthdays missed while the worker was down.
    # Cache TTL is 2h; hourly refresh keeps the random-beer picker instant
    # while a missed cycle still can't go cold. The catalogue barely changes
    # within the hour, and the view falls back to a synchronous fetch anyway.
    'refresh-random-beer-products': {
        'task': 'recommendations.tasks.refresh_random_beer_products',
        'schedule': 60 * 60,
    },
    # NB: the app-shop (tag app-only) deliberately has NO beat entry — the
    # endpoint fetches on demand and caches 30 min (empty: 5 min), which
    # costs zero Shopify calls while the app is unused. The manual task
    # recommendations.tasks.refresh_app_only_products still exists.
    'birthday-scan': {
        'task': 'loyalty.tasks.birthday_scan',
        'schedule': crontab(minute=5),  # every hour at :05
    },
    # Day-before pickup reminder. Hourly, but only acts from
    # fulfillment.tasks.REMINDER_HOUR (18:00 local) onwards, so an outage at
    # 18:00 is caught up by the next run; dedupe keys prevent repeats.
    'pickup-reminders': {
        'task': 'fulfillment.tasks.send_pickup_reminders',
        'schedule': crontab(minute=10),  # every hour at :10
    },
    # Weekly "afhalen dit weekend?" poll. Hourly, but only acts on
    # Wednesday from fulfillment.tasks.POLL_SEND_HOUR (12:00 local)
    # onwards - the Python gate does the day/time check, this just has to
    # not collide with another :-something slot. hob pushes the week's
    # audience shortly before noon.
    'pickup-poll': {
        'task': 'fulfillment.tasks.send_pickup_poll',
        'schedule': crontab(minute=20),  # every hour at :20
    },
    # Retires push subscriptions that the push service reports as gone.
    'prune-push-subscriptions': {
        'task': 'notifications.tasks.prune_push_subscriptions',
        'schedule': crontab(hour=4, minute=30),
    },
    # Picks up admin-scheduled push messages whose send time has passed.
    # Every 5 minutes, so a scheduled message is never more than that late.
    'process-scheduled-broadcasts': {
        'task': 'notifications.tasks.process_scheduled_broadcasts',
        'schedule': 5 * 60,
    },
    # Draws campaign raffles whose draw_at has passed and sends the ~3h
    # pre-draw reminders. Every 5 minutes, so a draw is never much later
    # than the announced time.
    'campaign-raffle-scheduler': {
        'task': 'loyalty.tasks.campaign_raffle_scheduler',
        'schedule': crontab(minute='*/5'),
    },
    # Marks raffle prize codes as redeemed once Shopify reports usage.
    # After the nightly syncs, before the subscription prune.
    'check-raffle-redemptions': {
        'task': 'loyalty.tasks.check_winner_redemptions',
        'schedule': crontab(hour=4, minute=0),
    },
    # Did livestream prize/auction winners pay their draft order? Stamps
    # payment_status/paid_at on RaffleWinner/AuctionItem rows; the regie
    # page also has a manual "Check betalingen" button for event week.
    'check-prize-payments': {
        'task': 'events.tasks.check_prize_payments',
        'schedule': crontab(hour=4, minute=15),
    },
    # Distils Bierhoppen swipes into stored UserTasteProfile rows (push
    # targeting + analytics). Deck ordering computes affinity live, so this
    # is never in a request path. 4:45 is free (3:00/3:30/3:45/4:00/4:15/4:30
    # are taken).
    'recompute-swipe-taste-profiles': {
        'task': 'recommendations.tasks_swipe.recompute_taste_profiles',
        'schedule': crontab(hour=4, minute=45),
    },
    # Order-revenue attribution: re-scans the last 3 days of paid Shopify
    # orders and upserts an AttributedOrder for every one carrying a
    # recognized app/web `source` cart attribute — the "do they actually
    # buy?" number behind the Bierhoppen/app-shop/sixpack funnels. 5:00 is
    # free (3:00/3:30/3:45/4:00/4:15/4:30/4:45 are taken).
    'scan-attributed-orders': {
        'task': 'analytics.tasks.scan_attributed_orders',
        'schedule': crontab(hour=5, minute=0),
    },
    # Pushes Bierhoppen swipe signals (member + unclaimed guest) to the Beer
    # Recommender's signals endpoint, incremental via a stored watermark.
    # 5:15 is free (3:00/3:30/3:45/4:00/4:15/4:30/4:45/5:00 are taken).
    'export-swipe-signals': {
        'task': 'recommendations.tasks_signals.export_swipe_signals',
        'schedule': crontab(hour=5, minute=15),
    },
}

# Web Push (VAPID)
# Generate once with `vapid --gen` (ships with pywebpush). Changing the
# keypair invalidates every existing subscription, so treat it as permanent.
# The public key is also exposed to the PWA build as
# EXPO_PUBLIC_VAPID_PUBLIC_KEY; it is public by design.
VAPID_PUBLIC_KEY = config('VAPID_PUBLIC_KEY', default='')
VAPID_PRIVATE_KEY = config('VAPID_PRIVATE_KEY', default='')
VAPID_SUBJECT = config('VAPID_SUBJECT', default='mailto:info@houseofbeers.nl')

# Security settings for production
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SECURE_SSL_REDIRECT = config('SECURE_SSL_REDIRECT', default=True, cast=bool)
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000  # 1 year
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
