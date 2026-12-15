"""
Service to proxy requests to the Beer Recommender API.
"""

import logging
import time
from urllib.parse import quote

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

# Total wall-clock budget for one web request's upstream work. Individual
# timeouts are not enough on their own: a request can try Untappd, poll, then
# fall back to Shopify and poll again. Without a shared budget those stack well
# past gunicorn's 30s worker timeout and the worker gets killed mid-request.
REQUEST_BUDGET_SECONDS = 20


class Deadline:
    """Shared wall-clock budget across every upstream call in one request."""

    def __init__(self, seconds: float = REQUEST_BUDGET_SECONDS):
        self._expires_at = time.monotonic() + seconds

    def remaining(self) -> float:
        return max(0.0, self._expires_at - time.monotonic())

    def expired(self, min_useful: float = 1.0) -> bool:
        """True when too little time is left for another upstream call."""
        return self.remaining() < min_useful

# Beer Recommender API base URL
RECOMMENDER_API_URL = getattr(
    settings,
    'RECOMMENDER_API_URL',
    'https://recommendation.houseofbeers.nl/api'
)


def _resolve_user(email: str = None, username: str = None):
    """
    Find the app user behind a recommender call.

    The recommender is identified by email (Shopify profile) or Untappd
    username; the views construct this service without a user object, so the
    Bierhoppen feedback payload is looked up from that identity. Email match
    is exact-first on purpose — there are unmerged case-duplicate account
    pairs, and an ambiguous case-insensitive match must not pick one at
    random.
    """
    try:
        from django.contrib.auth import get_user_model

        if username:
            from .models import UntappdProfile
            profile = (
                UntappdProfile.objects
                .filter(username__iexact=username)
                .select_related('user')
                .first()
            )
            if profile:
                return profile.user

        if email:
            User = get_user_model()
            user = User.objects.filter(email=email).first()
            if user:
                return user
            matches = list(User.objects.filter(email__iexact=email)[:2])
            if len(matches) == 1:
                return matches[0]
    except Exception as exc:  # pragma: no cover - identity lookup is best effort
        logger.warning(f"Could not resolve user for recommender feedback: {exc}")
    return None


def _attach_feedback(payload: dict, user=None, email: str = None, username: str = None):
    """
    Attach the caller's swipe feedback (`{liked_ids, disliked_ids,
    skipped_ids}`) to a recommender payload.

    The recommender is stateless and tolerates unknown keys, so sending this
    is deploy-order-safe. Never raises: a feedback problem must not break
    recommendations.
    """
    try:
        from .services_swipe import get_feedback_payload

        swipe_user = user or _resolve_user(email=email, username=username)
        feedback = get_feedback_payload(swipe_user) if swipe_user else None
        if feedback:
            payload['feedback'] = feedback
    except Exception as exc:
        logger.warning(f"Could not attach swipe feedback: {exc}")
    return payload


class RecommendationService:
    """Proxy service for the Beer Recommender API."""

    def __init__(self, deadline: 'Deadline' = None):
        self.base_url = RECOMMENDER_API_URL
        # Keep well under gunicorn's 30s worker timeout. Long-running profile
        # builds are handled asynchronously via the pending/task-status flow.
        self.timeout = 15
        # Shared across all calls made while serving one request, so retries
        # and fallbacks cannot stack past the worker timeout.
        self.deadline = deadline or Deadline()

    def _make_request(self, method: str, endpoint: str, **kwargs) -> dict:
        """Make HTTP request to recommendation API."""
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        api_key = getattr(settings, 'RECOMMENDER_API_KEY', '')
        if api_key:
            kwargs.setdefault('headers', {})['X-Recommender-Key'] = api_key
        # Never wait longer than the request's remaining budget allows.
        timeout = min(kwargs.pop('timeout', self.timeout), self.deadline.remaining())
        if timeout <= 0:
            raise RecommendationAPIError("Request budget exhausted. Please try again.")
        kwargs['timeout'] = timeout

        try:
            response = requests.request(method, url, **kwargs)
            response.raise_for_status()
            return response.json()
        except requests.exceptions.Timeout:
            logger.error(f"Timeout calling {url}")
            raise RecommendationAPIError("Request timed out. Please try again.")
        except requests.exceptions.HTTPError as e:
            logger.error(f"HTTP error from {url}: {e.response.status_code} - {e.response.text}")
            # Try to extract error message from response
            try:
                error_data = e.response.json()
                error_msg = error_data.get('error') or error_data.get('detail') or str(e)
            except Exception:
                error_msg = str(e)
            raise RecommendationAPIError(error_msg, status_code=e.response.status_code)
        except requests.exceptions.RequestException as e:
            logger.error(f"Request error calling {url}: {e}")
            raise RecommendationAPIError("Failed to connect to recommendation service.")

    def get_recommendations(
        self,
        email: str = None,
        username: str = None,
        limit: int = 10,
        price_max: float = None,
        style_filter: str = None,
        user=None,
    ) -> dict:
        """
        Get beer recommendations for a user.

        Args:
            email: Shopify customer email (for order-based profile)
            username: Untappd username (for Untappd-based profile)
            limit: Number of recommendations to return
            price_max: Maximum price filter
            style_filter: Filter by beer style

        Returns:
            Recommendation result with profile summary, recommendations, etc.
        """
        if not email and not username:
            raise ValueError("Either email or username must be provided")

        payload = {'limit': limit}

        if email:
            payload['email'] = email
        else:
            payload['username'] = username

        if price_max is not None:
            payload['price_max'] = float(price_max)
        if style_filter:
            payload['style_filter'] = style_filter

        _attach_feedback(payload, user=user, email=email, username=username)

        return self._make_request('POST', '/recommendations/', json=payload)

    def get_sixpack(
        self,
        email: str = None,
        username: str = None,
        *,
        budget: float,
        exclude_style_categories: list = None,
        include_alcohol_free: bool = False,
        adventurousness: str = 'balanced',
        max_abv: float = None,
        locked: list = None,
        exclude: list = None,
        force_refresh: bool = False,
        user=None,
    ) -> dict:
        """
        Build a personalized sixpack.

        Returns either the completed pack or a pending dict
        ({status: 'pending', task_id}) when the profile must be built first.
        """
        if not email and not username:
            raise ValueError("Either email or username must be provided")

        payload = {
            'budget': float(budget),
            'exclude_style_categories': exclude_style_categories or [],
            'include_alcohol_free': include_alcohol_free,
            'adventurousness': adventurousness,
            'locked': locked or [],
            'exclude': exclude or [],
            'force_refresh': force_refresh,
        }
        if email:
            payload['email'] = email
        else:
            payload['username'] = username
        if max_abv is not None:
            payload['max_abv'] = float(max_abv)

        _attach_feedback(payload, user=user, email=email, username=username)

        return self._make_request('POST', '/sixpack/', json=payload)

    def get_guest_pack(
        self, *, count: int, budget: float, feedback: dict = None,
        locked: list = None, exclude: list = None,
    ) -> dict:
        """
        Build a pack for the PUBLIC guest funnel — no email/username identity
        at all (anonymous visitor, no account). Frozen contract B:
        `{guest: true, count, budget, feedback, locked, exclude}` ->
        `{profile_type: 'guest', slots: [...], pack_value, budget,
        within_budget}` or a 422 `{'error': 'not_enough_beers'}` (raised here
        as RecommendationAPIError with status_code=422; the view maps that to
        its own 400) or a 400 validation error (e.g. locked/exclude overlap;
        the view maps that to its own 400 `invalid_request`).

        `locked` is the view's `{product_id, role}` shape; mapped here to the
        recommender's `{shopify_id, role}` slot shape. `exclude` is passed
        through as-is (a list of product-id strings).
        """
        payload = {
            'guest': True,
            'count': int(count),
            'budget': float(budget),
        }
        if feedback:
            payload['feedback'] = feedback
        if locked:
            payload['locked'] = [
                {'shopify_id': item['product_id'], 'role': item['role']}
                for item in locked
            ]
        if exclude:
            payload['exclude'] = list(exclude)

        return self._make_request('POST', '/sixpack/', json=payload)

    def push_swipe_signals(self, signals: list) -> dict:
        """
        Push a batch of Bierhoppen swipe signals (member + unclaimed guest)
        to the recommender's signals endpoint for the nightly export
        (`tasks_signals.export_swipe_signals`).

        Caller must already have verified `settings.RECOMMENDER_API_KEY` is
        non-empty — unlike every other call in this service, the signals
        endpoint fails closed (403) without the key, and the export task
        skips entirely rather than calling and collecting 403s.

        Args:
            signals: list of wire-shape dicts (see tasks_signals), max 1000.

        Returns:
            `{received, created, updated, skipped}`.
        """
        return self._make_request(
            'POST', '/signals/swipes/', json={'signals': signals}
        )

    def get_task_status(self, task_id: str, timeout: int = None) -> dict:
        """Poll for async task status."""
        kwargs = {}
        if timeout is not None:
            kwargs['timeout'] = timeout
        return self._make_request('GET', f'/tasks/{quote(task_id, safe="")}/', **kwargs)

    def get_profile(self, identifier: str, profile_type: str = 'untappd') -> dict:
        """
        Get detailed taste profile for visualization.

        Args:
            identifier: Email or Untappd username
            profile_type: 'untappd' or 'shopify'
        """
        params = {}
        if profile_type == 'shopify':
            params['type'] = 'shopify'

        return self._make_request(
            'GET', f'/profile/{quote(identifier, safe="")}/', params=params
        )

    def get_styles(self) -> dict:
        """Get available beer styles for filtering."""
        return self._make_request('GET', '/styles/')

    def poll_for_result(self, task_id: str, max_attempts: int = 3, interval: float = 2.0) -> dict:
        """
        Short inline poll for task completion (fast path only).

        Long-running tasks are NOT awaited here — if the task is still pending
        after max_attempts, the still-pending status dict is returned so the
        caller can hand the task_id to the client for long polling.

        Args:
            task_id: Celery task ID
            max_attempts: Maximum polling attempts (kept small to stay within
                the web request budget)
            interval: Seconds between polls

        Returns:
            Final result if the task completed, otherwise the pending status dict

        Raises:
            RecommendationAPIError: if the task failed
        """
        for attempt in range(max_attempts):
            # Stop early rather than eating budget the caller still needs for
            # its Shopify fallback — the client polls for the rest.
            if self.deadline.expired(min_useful=interval + 5):
                break
            # The task was just dispatched — give it a moment before checking
            time.sleep(interval)
            # Short timeout: status checks are lightweight, and the whole
            # inline poll must stay within the web request budget
            result = self.get_task_status(task_id, timeout=5)

            if result.get('status') == 'completed':
                return result.get('result', result)
            elif result.get('status') == 'failed':
                raise RecommendationAPIError(
                    result.get('error', 'Task failed')
                )

        # Still pending — return it so the caller can defer to client-side polling
        return {'status': 'pending', 'task_id': task_id}


class RecommendationAPIError(Exception):
    """Exception for recommendation API errors."""

    def __init__(self, message: str, status_code: int = None):
        super().__init__(message)
        self.status_code = status_code
