"""
Service-to-service community API, mounted at /api/service/community/.

Called by hob (houseofbeers_whatsapp) to run beer sales held in app groups:
it needs the group roster and the raw group-chat transcript for a date
range to feed its existing sales-intake pipeline. Read-only, GET-only.

AUTH — deviation from the sibling services, flagged here on purpose:
/api/service/loyalty/ (and events/fulfillment/notifications, which all reuse
its decorator) sign the raw POST body: "All endpoints are POST with a JSON
body (uniform signing, no query strings)" (loyalty/service_api.py). These two
endpoints need query-string filters (date range, pagination) and a path
param, so there is no body to sign. `verify_service_hmac_get` below keeps
everything else identical — same shared secret (SERVICE_API_HMAC_SECRET),
same X-Signature header, same `sha256=<hex>` format, same
hmac.compare_digest check, same 503 when the secret is unset — and signs the
raw query string instead of the body. Report this deviation to the caller;
do not silently extend it to new endpoints without re-checking the contract.
"""
import hashlib
import hmac
import logging
from datetime import date, datetime, time, timedelta
from functools import wraps
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.paginator import EmptyPage, Paginator
from django.db.models import Count
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET

from .models import Group, GroupMessage

logger = logging.getLogger(__name__)

# Project TIME_ZONE (config/settings.py). start/end are calendar dates in
# this zone, not UTC — see group_messages_view.
LOCAL_TZ = ZoneInfo('Europe/Amsterdam')

MESSAGES_PAGE_SIZE = 500
MAX_RANGE_DAYS = 62


def verify_service_hmac_get(view_func):
    @csrf_exempt
    @require_GET
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        secret = getattr(settings, 'SERVICE_API_HMAC_SECRET', '')
        if not secret:
            return JsonResponse(
                {'error': 'Service API is not configured'}, status=503
            )

        provided = request.headers.get('X-Signature', '')
        query_string = request.META.get('QUERY_STRING', '').encode('utf-8')
        expected = 'sha256=' + hmac.new(
            secret.encode('utf-8'), query_string, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(provided, expected):
            logger.warning("Service API request with invalid signature rejected")
            return JsonResponse({'error': 'Invalid signature'}, status=403)

        return view_func(request, *args, **kwargs)

    return wrapper


@verify_service_hmac_get
def groups_list_view(request):
    """All active groups with their real member count.

    Count is taken straight off this unscoped queryset (Count('memberships')
    with no user filter joined in) — the GroupsListView trap (member_count
    collapsing to 1 because a user-filtered join got reused for the Count)
    cannot occur here: there is no per-user filter to share the join with.
    """
    groups = Group.objects.filter(is_active=True).annotate(
        member_count=Count('memberships', distinct=True),
    ).order_by('id')

    return JsonResponse({'groups': [
        {
            'id': group.id,
            'name': group.name,
            'member_count': group.member_count,
            'is_active': group.is_active,
        }
        for group in groups
    ]})


def _parse_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _sender_payload(user):
    """Mirrors GroupMessageSerializer.get_sender_name's display_name
    fallback (profile display_name -> first_name -> 'Member'), tolerant of
    a missing community_profile. NEVER include shopify_link_last_error
    (users/models.py:194-203) — it embeds other members' identifiers."""
    profile = getattr(user, 'community_profile', None)
    if profile and profile.display_name:
        display_name = profile.display_name
    else:
        display_name = user.first_name or 'Member'

    return {
        'app_user_id': user.id,
        'display_name': display_name,
        'first_name': user.first_name,
        'last_name': user.last_name,
        'email': user.email,
        'phone_e164': user.phone_e164 or '',
        'shopify_customer_id': user.shopify_customer_id or '',
        'link_status': user.link_status,
        'is_staff': user.is_staff,
    }


def _message_payload(message):
    return {
        'id': message.id,
        'content': message.content,
        'created_at': timezone.localtime(message.created_at).isoformat(),
        'beer_id': message.beer_id,
        'beer_title': message.beer_title,
        'beer_image_url': message.beer_image_url,
        'beer_style': message.beer_style,
        'sender': _sender_payload(message.sender),
    }


@verify_service_hmac_get
def group_messages_view(request, group_id):
    """
    Chronological group-chat transcript for [start, end] inclusive calendar
    dates, interpreted in Europe/Amsterdam local time — NOT naive UTC dates
    against the UTC-stored created_at, so a 23:30 CET/CEST message lands in
    the right local day.
    """
    group = Group.objects.filter(pk=group_id).first()
    if group is None:
        return JsonResponse({'error': 'Unknown group_id'}, status=404)

    start_raw = request.GET.get('start')
    end_raw = request.GET.get('end')
    if not start_raw or not end_raw:
        return JsonResponse(
            {'error': 'start and end are both required (YYYY-MM-DD)'},
            status=400,
        )

    start_date = _parse_date(start_raw)
    end_date = _parse_date(end_raw)
    if start_date is None or end_date is None:
        return JsonResponse(
            {'error': 'start and end must be valid YYYY-MM-DD dates'},
            status=400,
        )
    if end_date < start_date:
        return JsonResponse({'error': 'end must not be before start'}, status=400)
    if (end_date - start_date).days + 1 > MAX_RANGE_DAYS:
        return JsonResponse(
            {'error': f'range must not exceed {MAX_RANGE_DAYS} days'}, status=400
        )

    # [start 00:00 local, end+1day 00:00 local) — half-open so the whole end
    # date is covered without double-counting into the next day.
    range_start = datetime.combine(start_date, time.min, tzinfo=LOCAL_TZ)
    range_end = datetime.combine(
        end_date + timedelta(days=1), time.min, tzinfo=LOCAL_TZ
    )

    try:
        page_number = int(request.GET.get('page', 1))
        if page_number < 1:
            page_number = 1
    except (TypeError, ValueError):
        page_number = 1

    messages = GroupMessage.objects.filter(
        group=group,
        created_at__gte=range_start,
        created_at__lt=range_end,
    ).select_related(
        'sender', 'sender__community_profile',
    ).order_by('created_at', 'id')

    paginator = Paginator(messages, MESSAGES_PAGE_SIZE)
    try:
        page = paginator.page(page_number)
        results = list(page.object_list)
    except EmptyPage:
        results = []

    return JsonResponse({
        'group': {'id': group.id, 'name': group.name},
        'page': page_number,
        'pages': paginator.num_pages,
        'count': paginator.count,
        'results': [_message_payload(message) for message in results],
    })
