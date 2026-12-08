"""
Service-to-service notifications API, mounted at /api/service/notifications/.

Called by hob (houseofbeers_whatsapp) to schedule push broadcasts around a
product drop: a reminder roughly an hour before it opens, and a "de bieren
staan online" message right after. Same auth convention as
/api/service/loyalty/: HMAC-SHA256 over the raw body with the shared
SERVICE_API_HMAC_SECRET, all endpoints POST with a JSON body.

Nothing here sends anything. A row is written with status 'scheduled' and the
existing `process_scheduled_broadcasts` beat task (every 5 minutes) queues it
once `scheduled_for` has passed - which is also why a time in the past is a
perfectly valid request: it means "send on the next tick".

Contract (FROZEN - hob implements against exactly this):

POST upsert/    -> 201 {'status': 'created', ...}
                   200 {'status': 'updated', ...}
                   200 {'status': 'already_sent', ...}
    Required: external_ref, title, body, scheduled_for (ISO 8601 WITH offset).
    Optional: url (default '/'), kind (default 'announcement'),
    audience (default 'push_only'; 'selected' is not accepted here).
POST cancel/    -> 200 {'status': 'cancelled' | 'noop' | 'already_sent'}
    Required: external_ref.

`external_ref` is the idempotency key: hob can re-press its button as often
as it likes and gets one broadcast per ref. Once the fan-out has started the
row is frozen (`already_sent`) - a re-press cannot rewrite what went out.
"""
import logging

from django.http import JsonResponse
from django.utils.dateparse import parse_datetime

from loyalty.service_api import verify_service_hmac

from .models import Broadcast, NotificationKindSetting

logger = logging.getLogger(__name__)

# Keep pushed values inside the model's field sizes. Over-long copy is
# trimmed rather than refused (phones truncate anyway); an over-long
# external_ref is refused, because silently trimming an idempotency key
# invites collisions.
_MAX_LENGTHS = {
    'external_ref': 100,
    'title': 120,
    'body': 500,
    'url': 300,
}

VALID_KINDS = [k for k, _ in NotificationKindSetting.KIND_CHOICES]

# 'selected' needs an explicit recipient list, which this API has no way to
# carry - it would silently resolve to nobody.
VALID_AUDIENCES = [Broadcast.AUDIENCE_ALL, Broadcast.AUDIENCE_PUSH_ONLY]


def _clean_str(payload, key, required=False, default=''):
    """Trimmed string field (truncated to the column width) or an error."""
    value = payload.get(key, default)
    if value is None:
        value = default
    if not isinstance(value, str):
        return None, f'{key} must be a string'
    value = value.strip()
    if required and not value:
        return None, f'{key} is required'
    max_length = _MAX_LENGTHS.get(key)
    if max_length and len(value) > max_length:
        value = value[:max_length]
    return value, None


def _broadcast_payload(broadcast):
    return {
        'id': broadcast.id,
        'external_ref': broadcast.external_ref,
        'broadcast_status': broadcast.status,
        'title': broadcast.title,
        'kind': broadcast.kind,
        'audience': broadcast.audience,
        'scheduled_for': (
            broadcast.scheduled_for.isoformat()
            if broadcast.scheduled_for else None
        ),
    }


@verify_service_hmac
def broadcast_upsert_view(request, payload):
    """
    Schedule (or re-schedule) one push broadcast, idempotent on external_ref.

    A `scheduled_for` in the past is accepted on purpose: the 5-minute poller
    then picks it up on its next run, which is how hob asks for "send now".
    """
    errors = []

    external_ref = payload.get('external_ref')
    if not isinstance(external_ref, str) or not external_ref.strip():
        errors.append('external_ref is required')
        external_ref = None
    else:
        external_ref = external_ref.strip()
        if len(external_ref) > _MAX_LENGTHS['external_ref']:
            errors.append(
                f"external_ref must be at most "
                f"{_MAX_LENGTHS['external_ref']} characters"
            )

    title, err = _clean_str(payload, 'title', required=True)
    if err:
        errors.append(err)
    body, err = _clean_str(payload, 'body', required=True)
    if err:
        errors.append(err)
    url, err = _clean_str(payload, 'url', default='/')
    if err:
        errors.append(err)
    if not url:
        url = '/'

    kind, err = _clean_str(payload, 'kind', default='announcement')
    if err:
        errors.append(err)
    elif kind not in VALID_KINDS:
        errors.append(f"kind must be one of: {', '.join(VALID_KINDS)}")

    audience, err = _clean_str(
        payload, 'audience', default=Broadcast.AUDIENCE_PUSH_ONLY)
    if err:
        errors.append(err)
    elif audience not in VALID_AUDIENCES:
        errors.append(f"audience must be one of: {', '.join(VALID_AUDIENCES)}")

    scheduled_for = payload.get('scheduled_for')
    try:
        scheduled_for = parse_datetime(scheduled_for)
    except (TypeError, ValueError):
        scheduled_for = None
    if scheduled_for is None:
        errors.append('scheduled_for is required (ISO 8601 with a UTC offset)')
    elif scheduled_for.utcoffset() is None:
        errors.append('scheduled_for must include a timezone offset')
        scheduled_for = None

    if errors:
        return JsonResponse({'status': 'error', 'error': '; '.join(errors)},
                            status=400)

    broadcast = Broadcast.objects.filter(external_ref=external_ref).first()

    if broadcast is not None and broadcast.status in Broadcast.IMMUTABLE_STATUSES:
        logger.info(
            f"Service broadcast upsert ignored: {external_ref} is already "
            f"{broadcast.status}"
        )
        data = _broadcast_payload(broadcast)
        data['status'] = 'already_sent'
        return JsonResponse(data, status=200)

    fields = {
        'title': title,
        'body': body,
        'url': url,
        'kind': kind,
        'audience': audience,
        'scheduled_for': scheduled_for,
        # Mirrors what the admin does on its scheduled path, so the beat task
        # picks it up and the row does not read as an unqueued draft.
        'status': Broadcast.STATUS_SCHEDULED,
        'send_now': True,
        'error': '',
    }

    created = broadcast is None
    if created:
        broadcast = Broadcast.objects.create(external_ref=external_ref, **fields)
    else:
        for key, value in fields.items():
            setattr(broadcast, key, value)
        broadcast.save()

    logger.info(
        f"Service broadcast upsert: {'created' if created else 'updated'} "
        f"broadcast {broadcast.id} ('{broadcast.title}') for "
        f"{broadcast.scheduled_for.isoformat()} [{external_ref}]"
    )
    data = _broadcast_payload(broadcast)
    data['status'] = 'created' if created else 'updated'
    return JsonResponse(data, status=201 if created else 200)


@verify_service_hmac
def broadcast_cancel_view(request, payload):
    """
    Call off a scheduled broadcast. Idempotent: an unknown ref or an already
    cancelled one is a no-op, and a message that has already gone out is
    reported as such rather than rewritten.
    """
    external_ref, err = _clean_str(payload, 'external_ref', required=True)
    if err:
        return JsonResponse({'status': 'error', 'error': err}, status=400)

    broadcast = Broadcast.objects.filter(external_ref=external_ref).first()
    if broadcast is None:
        return JsonResponse({'status': 'noop',
                             'reason': 'unknown external_ref'})

    if broadcast.status in Broadcast.IMMUTABLE_STATUSES:
        data = _broadcast_payload(broadcast)
        data['status'] = 'already_sent'
        return JsonResponse(data, status=200)

    if broadcast.status == Broadcast.STATUS_CANCELLED:
        data = _broadcast_payload(broadcast)
        data['status'] = 'noop'
        data['reason'] = 'already cancelled'
        return JsonResponse(data, status=200)

    # send_now off as well: the admin's own save path would otherwise re-queue
    # this row the next time someone opens and saves it.
    Broadcast.objects.filter(pk=broadcast.pk).update(
        status=Broadcast.STATUS_CANCELLED, send_now=False,
    )
    broadcast.refresh_from_db()
    logger.info(
        f"Service broadcast cancel: broadcast {broadcast.id} "
        f"('{broadcast.title}') cancelled [{external_ref}]"
    )
    data = _broadcast_payload(broadcast)
    data['status'] = 'cancelled'
    return JsonResponse(data, status=200)
