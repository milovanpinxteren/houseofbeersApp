import json
import logging
import re
import time
import uuid
from html.parser import HTMLParser
from urllib.parse import quote
import requests
from typing import Optional
from django.conf import settings
from django.utils import timezone

from users.phone import normalize_phone

logger = logging.getLogger(__name__)

# Generated "Productdetails:" header blocks (written store-side by the sync
# pipeline) duplicate data the Bierhoppen swipe card already renders as chips
# (abv, volume, untappd rating) — see _strip_productdetails_boilerplate()
# below, used by _parse_rich_product(). The block is always the literal
# "Productdetails:" followed by a run of "Label: value" segments for a
# KNOWN, bounded set of labels (Alcoholpercentage/Volume/Untappd Score/IBU/
# Land[ van herkomst]), each with a narrowly-shaped value (a number,
# optionally with a unit/%, or — for Land — one to a few capitalized words).
#
# We deliberately do NOT use a generic "word(s) followed by a colon, value
# runs to the next colon or end of string" pattern: real prose can easily
# follow the last boilerplate value with no further colon anywhere in the
# rest of the description (observed in real data — a boilerplate block
# immediately followed by a plain prose sentence), and a greedy "run to next
# colon or end" value would then swallow that entire trailing sentence.
# Matching each label's value narrowly means stripping stops the instant
# real prose starts, whether or not the boilerplate block is the WHOLE
# description.
_PRODUCTDETAILS_PREFIX_RE = re.compile(r'^\s*productdetails\s*:\s*', re.IGNORECASE)


class _DescriptionHtmlParser(HTMLParser):
    """Splits a descriptionHtml blob into prose paragraphs and <li> items.

    Shopify product descriptions carry the "Productdetails" block as a
    real <ul>; flattened to prose it is noise, but as list ITEMS it is
    useful — the ⓘ overlay renders them as native bullets (PO 2026-12-15).
    The PROSE is rebuilt from the html too (paragraphs per block element,
    list content excluded) because Shopify's own plain `description` field
    glues block elements together without whitespace ("proost!Brouwdag:
    12 december 2024Op vat: ...") and duplicates the list block inline.
    """

    _BLOCK_TAGS = {'p', 'div', 'br', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol'}

    def __init__(self):
        super().__init__()
        self.items = []
        self.paragraphs = []
        self._in_li = False
        self._li_buf = []
        self._para_buf = []

    def _flush_paragraph(self):
        text = ' '.join(''.join(self._para_buf).split())
        self._para_buf = []
        # The "Productdetails:" label itself may be a paragraph right above
        # the <ul>; with the items extracted it carries no information.
        if text and not _PRODUCTDETAILS_PREFIX_RE.match(text):
            self.paragraphs.append(text)

    def handle_starttag(self, tag, attrs):
        if tag == 'li':
            self._in_li = True
            self._li_buf = []
        elif tag in self._BLOCK_TAGS:
            self._flush_paragraph()

    def handle_endtag(self, tag):
        if tag == 'li' and self._in_li:
            text = ' '.join(''.join(self._li_buf).split())
            if text:
                self.items.append(text[:160])
            self._in_li = False
        elif tag in self._BLOCK_TAGS:
            self._flush_paragraph()

    def handle_data(self, data):
        if self._in_li:
            self._li_buf.append(data)
        else:
            self._para_buf.append(data)

    def close(self):
        super().close()
        self._flush_paragraph()


def _parse_description_html(description_html: str, item_cap: int = 12):
    """(prose, items) from a product's descriptionHtml — see the parser
    docstring. Returns (None, []) when there is no html to parse (caller
    falls back to the plain description field)."""
    if not description_html:
        return None, []
    parser = _DescriptionHtmlParser()
    try:
        parser.feed(description_html)
        parser.close()
    except Exception:  # pragma: no cover - malformed markup, best effort
        return None, []
    prose = '\n\n'.join(parser.paragraphs)
    return prose, parser.items[:item_cap]
_BOILERPLATE_SEGMENT_RES = [
    re.compile(r'\s*alcoholpercentage\s*:\s*\d+(?:[.,]\d+)?\s*%?', re.IGNORECASE),
    re.compile(r'\s*volume\s*:\s*\d+(?:[.,]\d+)?\s*(?:cl|ml|l)\b\.?', re.IGNORECASE),
    re.compile(r'\s*untappd\s*score\s*:\s*\d+(?:[.,]\d+)?', re.IGNORECASE),
    re.compile(r'\s*ibu\s*:\s*\d+(?:[.,]\d+)?', re.IGNORECASE),
    # Land's value is deliberately ONE word only (most Dutch country names
    # are single words: Nederland, Belgie, Duitsland, ...) — a multi-word
    # value here would risk swallowing the next label's own words (e.g.
    # "Untappd"/"Score") when Land happens to precede it in the block.
    re.compile(
        r'\s*land(?:\s+van\s+herkomst)?\s*:\s*[A-Za-zÀ-ÿ]+\.?',
        re.IGNORECASE,
    ),
]


def _strip_productdetails_boilerplate(description: str) -> str:
    """
    Strip a leading generated "Productdetails: ..." block (see module
    comment above) from a plain-text product description. A description
    that does not start with "Productdetails:" (after leading whitespace)
    is returned unchanged. If the whole description turns out to be
    boilerplate, returns ''.
    """
    prefix_match = _PRODUCTDETAILS_PREFIX_RE.match(description)
    if not prefix_match:
        return description

    pos = prefix_match.end()
    while True:
        for pattern in _BOILERPLATE_SEGMENT_RES:
            seg_match = pattern.match(description, pos)
            if seg_match:
                pos = seg_match.end()
                break
        else:
            break  # no known label matched here — real prose, or end of string

    return description[pos:].strip()

# Shopify defaults every combinesWith field to false, which means "this code
# cannot be used together with ANY other discount". A member can easily hold
# several of our codes at once (a reward, a campaign code, a raffle prize, a
# birthday gift, a sixpack code), and they told us they could not use them in
# one order — this default was why. Every code we mint opts in to all three
# discount classes.
#
# Combination is symmetric: the OTHER discount has to allow it too, so any
# discount created by hand in the Shopify admin still needs its own
# Combinations boxes ticked. Shopify also caps a checkout at 5 product/order
# codes plus 1 shipping code, and order+order combination is only offered to
# stores without checkout.liquid customizations.
COMBINES_WITH_ALL = {
    'orderDiscounts': True,
    'productDiscounts': True,
    'shippingDiscounts': True,
}

# Base storefront URL for building product permalinks. Same literal used by
# loyalty/services/discounts.py and recommendations/views.py — there is no
# shared settings constant for it, so this mirrors those rather than
# inventing a new source of truth.
SHOP_BASE_URL = 'https://houseofbeers.nl'

# Per-page retry pauses (seconds) for the rich catalog walk when Shopify
# throttles mid-pagination — the bucket refills at a fixed rate, so waiting
# and retrying the same page completes the walk where an abort never can.
# Tests patch this to zeros; total worst-case delay ~50s/page is fine for
# the hourly warm task (the request path is shielded by the 5-min
# negative cache in recommendations.services_swipe).
RICH_WALK_RETRY_SLEEPS = (5, 15, 30)


class ShopifyService:
    """Service for interacting with Shopify Admin API."""

    def __init__(self, rest_retries: int = 0):
        store_url = settings.SHOPIFY_STORE_URL.rstrip('/')
        # Ensure URL has https:// prefix
        if not store_url.startswith('http://') and not store_url.startswith('https://'):
            store_url = f'https://{store_url}'
        self.store_url = store_url
        self.access_token = settings.SHOPIFY_ACCESS_TOKEN
        self.api_version = '2024-01'
        # Instance-level 429 retry budget for _request/_paginated_request,
        # used whenever a call site doesn't pass its own `retries` (see
        # those methods' docstrings). Defaults to 0 — off — so every
        # existing ShopifyService() construction keeps today's behaviour;
        # a caller that actually wants retries (e.g. the nightly relink
        # sweep in users/tasks.py) opts in at construction time instead of
        # changing this default for everyone.
        self.rest_retries = rest_retries
        # Side-channel flag set by get_app_only_products() — see its
        # docstring. Defaults False so callers that never call it (or call
        # it before get_app_only_products ever runs) see a safe value.
        self.presale_fetch_failed = False
        # Side-channel flag set by find_customer_by_email() — see its
        # docstring. Mirrors presale_fetch_failed: defaults False so callers
        # that never call it see a safe value.
        self.email_lookup_failed = False
        # Same idea, set by find_customer_by_phone() — see its docstring.
        self.phone_lookup_failed = False

    @property
    def headers(self) -> dict:
        return {
            'X-Shopify-Access-Token': self.access_token,
            'Content-Type': 'application/json',
        }

    @property
    def base_url(self) -> str:
        return f"{self.store_url}/admin/api/{self.api_version}"

    @staticmethod
    def _throttle_sleep_seconds(response, attempt: int) -> float:
        """
        Seconds to sleep before retrying a 429. Shopify's REST API sends a
        `Retry-After` response header on throttling responses (its GraphQL
        endpoint never does — that's why _graphql_request has no equivalent
        of this), so it's honoured here when present and parseable as a
        number. Otherwise falls back to the same growing 1.5 * attempt
        backoff _graphql_request uses for its own retries, so the two
        helpers degrade the same way when Shopify gives no guidance.
        """
        retry_after = response.headers.get('Retry-After')
        if retry_after:
            try:
                return float(retry_after)
            except (TypeError, ValueError):
                pass
        return 1.5 * attempt

    def _send_with_retry(self, method: str, url: str, retries: int, **kwargs):
        """
        Send one HTTP request, retrying on HTTP 429 up to `retries` times —
        the shared throttle loop behind both _request and _paginated_request.

        Honours Shopify's Retry-After header when present, else sleeps a
        growing 1.5 * attempt (see _throttle_sleep_seconds). retries=0 skips
        all of this: the first 429 goes straight to raise_for_status(),
        which is exactly today's (pre-retry) behaviour.

        Raises requests.exceptions.RequestException exactly like a bare
        response.raise_for_status() would — including once the retry budget
        on a 429 is exhausted — so callers' existing except blocks need no
        changes; only the extra attempts before that failure are new.
        """
        attempt = 0
        while True:
            response = requests.request(method, url, timeout=30, **kwargs)
            logger.info(f"Shopify API response: {response.status_code}")
            if response.status_code == 429:
                if attempt < retries:
                    attempt += 1
                    sleep_for = self._throttle_sleep_seconds(response, attempt)
                    logger.warning(
                        f"Shopify API throttled (429), retry {attempt}/"
                        f"{retries} after {sleep_for}s: {method} {url}"
                    )
                    time.sleep(sleep_for)
                    continue
                if retries:
                    logger.warning(
                        f"Shopify API throttle retry budget ({retries}) "
                        f"exhausted, giving up: {method} {url}"
                    )
            response.raise_for_status()
            return response

    def _request(self, method: str, endpoint: str, retries: int = None,
                 **kwargs) -> Optional[dict]:
        """
        Make a request to Shopify API.

        retries > 0 enables throttle handling, mirroring _graphql_request's
        retries parameter: an HTTP 429 is retried (via _send_with_retry)
        instead of immediately becoming a failure. Passing retries
        explicitly always wins; leaving it at the default (None) falls
        back to self.rest_retries, the per-instance budget set at
        ShopifyService construction (also 0/off by default — see
        __init__). Either way, retries=0 is today's unchanged behaviour
        where a 429 is just another RequestException: logged and turned
        into None.

        Once the retry budget is exhausted (or it's 0 and the first
        attempt is already throttled) the call still returns None exactly
        as before — callers already treat None as "no answer", and
        link_customer_to_user maps it to 'api_error' — but
        _send_with_retry's warning log distinguishes "Shopify throttled us
        and we gave up" from a generic Shopify outage, so a throttled sweep
        is visible in the logs for what it is.
        """
        if retries is None:
            retries = self.rest_retries
        url = f"{self.base_url}/{endpoint}"
        logger.info(f"Shopify API request: {method} {url}")
        try:
            response = self._send_with_retry(
                method, url, retries, headers=self.headers, **kwargs
            )
            data = response.json()
            logger.debug(f"Shopify API data: {data}")
            return data
        except requests.exceptions.RequestException as e:
            logger.error(f"Shopify API error: {e}")
            if hasattr(e, 'response') and e.response is not None:
                logger.error(f"Response body: {e.response.text}")
            return None

    def find_customer_by_email(self, email: str) -> Optional[dict]:
        """
        Find a Shopify customer by email.

        Shopify's `email:` search query is a token/fuzzy search, not an exact
        lookup — it can return customers whose email merely contains or is
        similar to the search term (and previously the search term wasn't
        even URL-encoded, so a `+` in an email broke the query outright).
        Every candidate in the response is checked for a case-insensitive
        EXACT match on the given email; the first (or only) result is never
        taken on faith. Returns None when nothing matches exactly.

        Sets self.email_lookup_failed (bool) as a side effect, mirroring
        presale_fetch_failed on get_app_only_products: True when the Shopify
        request itself failed (so link_customer_to_user can record
        'api_error' instead of 'not_found'), False when Shopify answered at
        all, even with zero or no-exact-match results.
        """
        logger.info(f"Searching for Shopify customer with email: {email}")
        encoded_email = quote(email, safe='')
        data = self._request(
            'GET', f'customers/search.json?query=email:{encoded_email}'
        )
        self.email_lookup_failed = data is None
        if not data:
            logger.info(f"No Shopify customer found for email: {email}")
            return None

        target = email.casefold()
        for customer in data.get('customers') or []:
            if (customer.get('email') or '').casefold() == target:
                logger.info(
                    f"Found Shopify customer: ID={customer.get('id')}, "
                    f"email={customer.get('email')}"
                )
                return customer

        logger.info(f"No exact-match Shopify customer found for email: {email}")
        return None

    def find_customer_by_phone(self, phone_e164: str) -> Optional[dict]:
        """
        Find a Shopify customer by phone, searching every normalised search
        variant (see users.phone.normalize_phone) — mirrors
        houseofbeers_whatsapp's ShopifyCustomerService.find_customer_by_phone,
        which searches ALL variants because Shopify stores phone numbers
        inconsistently depending on how they were entered.

        Shopify's `phone:` search is a token/fuzzy search, exactly like
        `email:` on find_customer_by_email — it can return a customer whose
        phone merely resembles the query. Every candidate, across every
        variant, is verified against an exact normalised-E.164 comparison;
        the first hit is never trusted on faith. Returns None when nothing
        matches exactly.

        Sets self.phone_lookup_failed (bool) as a side effect, mirroring
        email_lookup_failed: True when at least one variant's Shopify
        request itself failed (so link_customer_to_user can record
        'api_error' instead of 'not_found'), False when every variant that
        was searched got an answer, even with zero or no-exact-match
        results. Returns None immediately (no requests, flag left False)
        when phone_e164 is empty — there is nothing to search for.
        """
        self.phone_lookup_failed = False
        if not phone_e164:
            return None

        variants = normalize_phone(phone_e164).get('search_variants') or [phone_e164]

        for variant in variants:
            encoded = quote(variant, safe='')
            data = self._request(
                'GET', f'customers/search.json?query=phone:{encoded}'
            )
            if data is None:
                # Keep searching the remaining variants - a single failed
                # variant request shouldn't abandon the others - but the
                # overall outcome is no longer trustworthy as "not found".
                self.phone_lookup_failed = True
                continue

            for customer in data.get('customers') or []:
                candidate = normalize_phone(customer.get('phone') or '').get('e164')
                if candidate and candidate == phone_e164:
                    logger.info(
                        f"Found Shopify customer by phone: ID={customer.get('id')}, "
                        f"phone={customer.get('phone')}"
                    )
                    return customer

        logger.info(f"No exact-match Shopify customer found for phone: {phone_e164}")
        return None

    def get_customer(self, customer_id: str) -> Optional[dict]:
        """Get a Shopify customer by ID."""
        data = self._request('GET', f'customers/{customer_id}.json')
        if data:
            return data.get('customer')
        return None

    def get_customer_orders(self, customer_id: str, limit: int = 50) -> list:
        """Get orders for a Shopify customer."""
        data = self._request(
            'GET',
            f'customers/{customer_id}/orders.json?limit={limit}&status=any'
        )
        if data:
            return data.get('orders', [])
        return []

    def _paginated_request(self, endpoint: str, data_key: str = 'orders',
                           raise_on_error: bool = False,
                           retries: int = None) -> list:
        """
        Fetch all pages from a paginated Shopify REST endpoint.
        Follows Link header with rel="next" for cursor-based pagination.

        raise_on_error=False (the sync paths' historical behavior) returns
        whatever was fetched before a failure; raise_on_error=True re-raises,
        for callers that must distinguish "no results" from "Shopify down"
        (campaign backfill, tag/collection snapshots). That contract is
        unchanged by the throttle handling below — it only decides what
        happens once the retry budget is also exhausted.

        retries > 0 enables the same 429 handling _request has, via the
        shared _send_with_retry (Retry-After header if present, else a
        growing 1.5 * attempt sleep), applied fresh to EACH page — a page
        that gets throttled is retried in place rather than treated as a
        terminal failure. This matters more here than in _request:
        without it, a 429 on page 3 of 5 would hit the except block below
        and, with raise_on_error=False, silently return just the first two
        pages — a caller reads that as "that's all the orders", which is
        the dangerous failure mode a throttled sweep must not produce.
        Passing retries explicitly always wins; the default (None) falls
        back to self.rest_retries (0/off unless the instance opted in at
        construction — see __init__), so an unmodified ShopifyService()
        sees no difference from before.
        """
        if retries is None:
            retries = self.rest_retries
        all_results = []
        url = f"{self.base_url}/{endpoint}"

        while url:
            try:
                response = self._send_with_retry(
                    'GET', url, retries, headers=self.headers
                )
                data = response.json()

                results = data.get(data_key, [])
                all_results.extend(results)
                logger.info(f"Fetched {len(results)} {data_key} (total: {len(all_results)})")

                # Follow pagination via Link header
                url = None
                link_header = response.headers.get('Link', '')
                if 'rel="next"' in link_header:
                    for part in link_header.split(','):
                        if 'rel="next"' in part:
                            url = part.split(';')[0].strip().strip('<>')
                            break
            except requests.exceptions.RequestException as e:
                logger.error(f"Paginated request error: {e}")
                if raise_on_error:
                    raise
                break

        return all_results

    def get_all_customer_orders(self, customer_id: str) -> list:
        """
        Get ALL orders for a Shopify customer, paginating through all pages.
        Used for full sync / recalculation.
        """
        return self._paginated_request(
            f'customers/{customer_id}/orders.json?limit=250&status=any'
        )

    @staticmethod
    def _variant_available(variant: dict) -> bool:
        """
        A variant is purchasable when Shopify doesn't track its inventory,
        when it keeps selling while out of stock, or when stock is positive.
        """
        if not variant.get('inventory_management'):
            return True
        if variant.get('inventory_policy') == 'continue':
            return True
        return (variant.get('inventory_quantity') or 0) > 0

    def get_active_products(self) -> list:
        """
        Fetch all active, in-stock products from the store.

        Paginates through products.json (250/page) and returns a compact
        dict per product: id, title, product_type, tags (list), price
        (first variant), variant_id, image_url, handle and created_at.
        Out-of-stock products (no purchasable variant) are excluded.
        """
        raw_products = self._paginated_request(
            'products.json?limit=250&status=active',
            data_key='products',
        )

        products = []
        for product in raw_products:
            variants = product.get('variants') or []
            if not any(self._variant_available(v) for v in variants):
                continue

            first_variant = variants[0] if variants else {}
            image = product.get('image') or {}
            # REST API returns tags as a comma-separated string
            tags = [
                tag.strip()
                for tag in (product.get('tags') or '').split(',')
                if tag.strip()
            ]

            products.append({
                'id': product.get('id'),
                'title': product.get('title') or '',
                'product_type': (product.get('product_type') or '').strip(),
                'tags': tags,
                'price': first_variant.get('price'),
                'variant_id': str(first_variant.get('id') or ''),
                'image_url': image.get('src') or '',
                'handle': product.get('handle') or '',
                'created_at': product.get('created_at') or '',
            })

        logger.info(f"Fetched {len(products)} active in-stock products from Shopify")
        return products

    def get_shop_orders_in_window(self, start, end) -> list:
        """
        Get ALL paid shop orders created inside [start, end], newest-first,
        paginating through all pages. Used by the campaign backfill scan.
        Raises on a Shopify failure — a backfill/preview must report failure,
        not silently conclude "no orders".
        """
        return self._paginated_request(
            f'orders.json?limit=250&status=any&financial_status=paid'
            f'&order=created_at+desc'
            f'&created_at_min={start.isoformat()}&created_at_max={end.isoformat()}',
            raise_on_error=True,
        )

    def get_product_ids_by_tag(self, tag: str) -> list:
        """
        Get ids of all products carrying `tag` (case-insensitive).
        Fetches only id+tags fields, paginated, to keep the scan light.
        Raises on a Shopify failure so snapshot refreshes keep the previous
        snapshot instead of overwriting it with an empty list.
        """
        products = self._paginated_request(
            'products.json?limit=250&fields=id,tags',
            data_key='products',
            raise_on_error=True,
        )
        wanted = tag.strip().lower()
        matched = []
        for product in products:
            # REST API returns tags as a comma-separated string
            tags = [t.strip().lower() for t in (product.get('tags') or '').split(',')]
            if wanted in tags:
                matched.append(product.get('id'))
        logger.info(f"Found {len(matched)} products with tag '{tag}'")
        return matched

    def get_collection_product_ids(self, collection_id) -> list:
        """Get ids of all products in a collection (custom or smart).
        Raises on a Shopify failure (see get_product_ids_by_tag)."""
        products = self._paginated_request(
            f'collections/{collection_id}/products.json?limit=250&fields=id',
            data_key='products',
            raise_on_error=True,
        )
        return [product.get('id') for product in products]

    def get_customer_orders_since(self, customer_id: str, since_date) -> list:
        """
        Get orders for a Shopify customer created after since_date.
        Used for partial/incremental sync.
        """
        since_iso = since_date.isoformat()
        return self._paginated_request(
            f'customers/{customer_id}/orders.json?limit=250&status=any&created_at_min={since_iso}'
        )

    def _complete_link(
        self, user, customer_id: str, now, customer_email: str = ''
    ) -> bool:
        """
        Shared bookkeeping for a successful link, shared by the email and
        phone match paths in link_customer_to_user: stamp the row, clear the
        last error, and claim anything that was parked waiting for this
        user's Shopify identity.

        customer_email is the matched Shopify customer's email exactly as
        find_customer_by_email/find_customer_by_phone returned it ('' when
        absent) — passed straight through to sync_customer_email so the
        email backfill below never has to re-fetch the customer it was just
        handed.
        """
        user.shopify_customer_id = customer_id
        user.shopify_linked_at = now
        user.shopify_link_attempted_at = now
        user.shopify_link_last_error = ''
        user.save(update_fields=[
            'shopify_customer_id', 'shopify_linked_at',
            'shopify_link_attempted_at', 'shopify_link_last_error',
        ])
        logger.info(f"Linked user {user.email} to Shopify customer {customer_id}")

        # Points granted before this person joined (WhatsApp actions etc.)
        # are parked as pending service grants keyed on the Shopify
        # customer id — the link is the moment they become claimable.
        try:
            from loyalty.services.grants import claim_pending_grants
            claim_pending_grants(user)
        except Exception as e:
            logger.error(f"Pending grant claim failed for {user.email}: {e}")

        # Missed-items snapshots are parked the same way, keyed on the
        # Shopify customer id — the link makes them attachable too.
        try:
            from fulfillment.services.missed import claim_pending_missed
            claim_pending_missed(user)
        except Exception as e:
            logger.error(
                f"Pending missed-items claim failed for {user.email}: {e}"
            )

        # WhatsApp-originated customers are created with a phone and NO
        # email, and Shopify refuses to complete a draft-order invoice
        # checkout against a customer with no email — those members cannot
        # pay until someone adds an address by hand. The moment a link
        # succeeds we also know the member's real email, so backfill it
        # onto the Shopify record (write-only-into-empty; see
        # sync_customer_email for the guard). Wrapped exactly like the two
        # claims above: the link itself is the valuable outcome and must
        # succeed even if this fails.
        try:
            self.sync_customer_email(
                user, customer_id, user.email, current_email=customer_email
            )
        except Exception as e:
            logger.error(f"Email backfill failed for {user.email}: {e}")

        return True

    def backfill_customer_email(self, customer_id: str, email: str) -> Optional[str]:
        """
        Write `email` onto a Shopify customer via customerUpdate.

        Exists because WhatsApp-originated customers are created with a
        phone number and NO email — Shopify then refuses to complete a
        draft-order invoice checkout against them, so those members cannot
        pay until someone adds an address by hand. The moment the app learns
        such a member's email (a link, or a later profile/phone edit), this
        writes it onto the Shopify record so checkout starts working again.

        This method does NOT check whether the customer already has an
        email — it trusts the caller to only reach it once the current
        value is already known to be empty. Use sync_customer_email below
        instead of calling this directly; blindly overwriting a real
        address here would detach a customer's existing order history and
        notifications from them.

        Returns:
            'updated' on success.
            'email_taken' when Shopify rejected the write because another
                customer already holds that email. NOT a failure to retry —
                reconciling two customers who both claim one email is a
                human decision, and is never made here by calling
                customerMerge, which is irreversible.
            'failed' on any other userError or transport failure (already
                logged inside this method / _graphql_request).
        """
        mutation = """
        mutation backfillCustomerEmail($input: CustomerInput!) {
            customerUpdate(input: $input) {
                customer { id email }
                userErrors { field message }
            }
        }
        """
        variables = {
            "input": {
                "id": f"gid://shopify/Customer/{customer_id}",
                "email": email,
            }
        }

        data = self._graphql_request(mutation, variables)
        if not data:
            return 'failed'

        result = data.get("customerUpdate") or {}
        user_errors = result.get("userErrors") or []
        if user_errors:
            # customerUpdate's userErrors are the plain Shopify `UserError`
            # type (field + message only, no `code`/enum — confirmed
            # against the Admin API docs for this mutation), so there is
            # no stable error code to key off here. This is a STRING MATCH
            # against Shopify's wording for "Email has already been
            # taken", which is the fragile part of this whole path: if the
            # email_taken marker ever stops appearing, check here first
            # (Shopify having reworded the error) before assuming the
            # write started silently succeeding — an error that fails to
            # match still falls through to the 'failed' branch below,
            # logged with the raw userErrors, never treated as success.
            #
            # `field` is the one semi-stable signal available and is
            # preferred when present: it narrows out an unrelated
            # "...already been taken" error that happens to share the
            # wording (e.g. on an address, not the email) by requiring the
            # field path to actually mention email. When Shopify reports
            # no field for this error, there is nothing to narrow with, so
            # this falls back to the message text alone.
            def _is_email_taken(err):
                message = (err.get('message') or '').lower()
                if 'taken' not in message:
                    return False
                fields = err.get('field') or []
                if fields:
                    return any('email' in (f or '').lower() for f in fields)
                return True

            taken = any(_is_email_taken(err) for err in user_errors)
            if taken:
                logger.warning(
                    f"Email backfill for Shopify customer {customer_id} "
                    f"rejected: email already in use by another customer"
                )
                return 'email_taken'
            logger.error(
                f"Email backfill failed for Shopify customer {customer_id}: "
                f"{user_errors}"
            )
            return 'failed'

        logger.info(f"Backfilled email onto Shopify customer {customer_id}")
        return 'updated'

    def sync_customer_email(
        self, user, customer_id: str, new_email: str,
        current_email: str = None,
    ) -> None:
        """
        Guarded entrypoint for backfill_customer_email: decides whether a
        write is even safe, then records the outcome on `user` using the
        same bookkeeping idiom as the rest of the linking logic.

        Two callers, two ways of knowing the Shopify customer's current
        email:
          - _complete_link already has it on the dict
            find_customer_by_email/find_customer_by_phone returned, so it
            passes `current_email` straight through — no extra Shopify call.
          - A profile or phone edit on an ALREADY-linked member has no such
            dict (no lookup just happened), so the default
            `current_email=None` makes this method fetch the live value via
            get_customer() first. That one extra read is the price of
            actually knowing, rather than guessing, whether a write is safe.

        Never overwrites a non-empty email — that is the entire reason this
        method exists rather than callers hitting backfill_customer_email
        directly. On Shopify's "already taken" userError, records
        'email_taken:<customer_id>' on user.shopify_link_last_error (same
        shape as the existing 'phone_conflict:<id>' marker) instead of
        treating it as a failure to retry, and never calls customerMerge to
        resolve it — that merge is irreversible and the decision belongs to
        a human, not this method.

        Raises nothing itself, but callers still wrap calls to this method
        in their own try/except (the "never let this break linking/a
        profile save" rule) because it writes to the database, and an
        unexpected failure there must not propagate either.
        """
        if not new_email:
            return

        if current_email is None:
            fetched = self.get_customer(customer_id)
            if fetched is None:
                logger.warning(
                    f"Could not fetch Shopify customer {customer_id} to "
                    f"check its email before backfilling; skipping"
                )
                return
            current_email = fetched.get('email') or ''

        if (current_email or '').strip():
            # Already has an email on file — never overwrite a real address.
            return

        result = self.backfill_customer_email(customer_id, new_email)
        if result == 'email_taken':
            user.shopify_link_last_error = f'email_taken:{customer_id}'
            user.save(update_fields=['shopify_link_last_error'])

    def link_customer_to_user(self, user, email: str = None) -> bool:
        """
        Find and link a Shopify customer to a local user, by email first and
        by phone second. Returns True if successfully linked.

        Email: find_customer_by_email(search_email). If that finds nothing
        AND the user has a non-empty phone_e164, find_customer_by_phone is
        tried as a fallback join key — for shop-floor/POPUP members whose
        Shopify customer record has a phone but no usable email, which email
        alone can never reach.

        On any match (either key), in order:
          1. Duplicate guard: if another user already holds that Shopify
             customer id, refuse to link ('duplicate:<other_user_id>') —
             this check wins even over a phone match whose email also
             happens to agree with this user's.
          2. Phone-match email conflict: a phone match is only auto-linked
             when there's no email collision — the matched customer has no
             email, or one equal (case-insensitively) to this user's. A
             *different* non-empty email does not link
             ('phone_conflict:<customer_id>') and is left for manual review
             instead of silently merging two different people.
          3. Otherwise, link (see _complete_link, which also backfills the
             member's email onto the Shopify customer when it matched with
             none — see sync_customer_email).

        Records the attempt on the user row regardless of outcome
        (shopify_link_attempted_at) along with why it failed
        (shopify_link_last_error): 'not_found', 'api_error',
        'duplicate:<other_user_id>', or 'phone_conflict:<customer_id>'. On
        success shopify_link_last_error is cleared. 'api_error' is reported
        when either lookup's own Shopify request failed (email_lookup_failed
        or phone_lookup_failed), so a transient Shopify outage is never
        confused with a genuine "no such customer".

        Two production customer ids are each already shared by two users
        (pre-existing data, not caused by this method) — until that is
        cleaned up, shopify_customer_id has no uniqueness constraint, so this
        duplicate check is the only thing stopping a THIRD user from being
        linked to one of those ids, or a new duplicate pair from forming.
        """
        from users.models import User

        search_email = email or user.email
        now = timezone.now()
        customer = self.find_customer_by_email(search_email)
        matched_by_phone = False

        if not customer and user.phone_e164:
            customer = self.find_customer_by_phone(user.phone_e164)
            matched_by_phone = customer is not None

        if customer:
            customer_id = str(customer['id'])
            other = User.objects.filter(
                shopify_customer_id=customer_id
            ).exclude(pk=user.pk).first()
            if other:
                logger.warning(
                    f"Shopify customer {customer_id} is already linked to "
                    f"user {other.id} ({other.email}); refusing to also "
                    f"link user {user.id} ({user.email})"
                )
                user.shopify_link_attempted_at = now
                user.shopify_link_last_error = f'duplicate:{other.id}'
                user.save(update_fields=[
                    'shopify_link_attempted_at', 'shopify_link_last_error',
                ])
                return False

            if matched_by_phone:
                matched_email = (customer.get('email') or '').strip()
                if matched_email and matched_email.casefold() != user.email.casefold():
                    logger.warning(
                        f"Phone match for user {user.id} ({user.email}) found "
                        f"Shopify customer {customer_id} with a different "
                        f"email ({matched_email}); not auto-linking"
                    )
                    user.shopify_link_attempted_at = now
                    user.shopify_link_last_error = f'phone_conflict:{customer_id}'
                    user.save(update_fields=[
                        'shopify_link_attempted_at', 'shopify_link_last_error',
                    ])
                    return False

            return self._complete_link(
                user, customer_id, now, customer.get('email') or ''
            )

        user.shopify_link_attempted_at = now
        user.shopify_link_last_error = (
            'api_error'
            if (self.email_lookup_failed or self.phone_lookup_failed)
            else 'not_found'
        )
        user.save(update_fields=[
            'shopify_link_attempted_at', 'shopify_link_last_error',
        ])
        logger.info(f"No Shopify customer found for {search_email}")
        return False

    def sync_all_users(self) -> dict:
        """
        Sync all users without a Shopify customer ID (NULL or '').
        Returns stats about the sync.
        """
        from users.models import User

        stats = {'processed': 0, 'linked': 0, 'not_found': 0, 'errors': 0}

        users_to_sync = User.objects.unlinked_from_shopify()

        for user in users_to_sync:
            stats['processed'] += 1
            try:
                if self.link_customer_to_user(user):
                    stats['linked'] += 1
                else:
                    stats['not_found'] += 1
            except Exception as e:
                logger.error(f"Error syncing user {user.email}: {e}")
                stats['errors'] += 1

        logger.info(f"Shopify sync complete: {stats}")
        return stats

    def resync_user(self, user) -> bool:
        """
        Re-sync a specific user (even if already linked).
        Useful for updating customer data.
        """
        return self.link_customer_to_user(user)

    # The REST price-rule discount creator that used to live here is gone: the
    # REST API has no combinesWith field, so every code it minted was
    # permanently non-combinable. Its one caller (the birthday gift in
    # loyalty/tasks.py) now uses create_basic_discount.

    # ============ GraphQL API Methods ============

    @property
    def graphql_url(self) -> str:
        return f"{self.store_url}/admin/api/{self.api_version}/graphql.json"

    def _graphql_request(self, query: str, variables: dict = None,
                         api_version: str = None, retries: int = 0) -> Optional[dict]:
        """Make a GraphQL request to Shopify API.

        api_version overrides the service default for this one call — the
        fulfillment methods need 2026-04 input shapes (UNLISTED status,
        @idempotent) that the pinned default predates. retries > 0 enables
        throttle handling: HTTP 429 and GraphQL THROTTLED errors are retried
        with a growing sleep; every other failure still returns None at once.
        """
        url = (
            f"{self.store_url}/admin/api/{api_version}/graphql.json"
            if api_version else self.graphql_url
        )
        payload = {"query": query}
        if variables:
            payload["variables"] = variables

        logger.info(f"Shopify GraphQL request")
        attempt = 0
        while True:
            try:
                response = requests.post(
                    url,
                    headers=self.headers,
                    json=payload,
                    timeout=30,
                )
                logger.info(f"Shopify GraphQL response: {response.status_code}")
                if response.status_code == 429 and attempt < retries:
                    attempt += 1
                    time.sleep(1.5 * attempt)
                    continue
                response.raise_for_status()
                data = response.json()

                if "errors" in data:
                    throttled = any(
                        'THROTTLED' in str(err).upper()
                        for err in data["errors"]
                    )
                    if throttled and attempt < retries:
                        attempt += 1
                        time.sleep(1.5 * attempt)
                        continue
                    logger.error(f"GraphQL errors: {data['errors']}")
                    return None

                return data.get("data")
            except requests.exceptions.RequestException as e:
                logger.error(f"Shopify GraphQL error: {e}")
                if hasattr(e, "response") and e.response is not None:
                    logger.error(f"Response body: {e.response.text}")
                return None

    def get_app_only_products(self) -> list:
        """
        Fetch app-exclusive products: leftover WhatsApp-sale stock tagged
        `app-only` by the hob pipeline.

        These products are UNLISTED (invisible in webshop listings and in the
        status:active caches) but buyable via cart permalink. Each has an
        "Editie" option with a Sale and an App variant; ONLY the App variant
        (secondary price) is for the app — never use variants[0] here.

        Returns a list of dicts with the App variant's price/variant_id, the
        Sale variant's price (sale_price, the WhatsApp deal price shown for
        comparison) and the Untappd metafields for a rich card UI.

        Buyability: products additionally tagged `app-archived` had their app
        window closed by a newer sale — they stay in the list with
        buyable=False as the "gemist" FOMO wall. Non-archived products whose
        App variant is out of stock are excluded (sold out mid-window is a
        normal disappearance, not a missed deal). Buyable products sort
        first, newest first within each batch.

        Also merges in **presale** products (tag `presale`, single-variant,
        ACTIVE status — the shop's management system tags leftover presale
        stock this way after a WhatsApp presale). Presale items sort FIRST
        (ahead of the app-only batch): they're the current active campaign,
        not a backlog of leftovers. A product carrying both `app-only` and
        `presale` tags is deduped to its presale form only.

        Sets `self.presale_fetch_failed` (bool) as a side effect: True when
        the presale fetch itself failed (as opposed to genuinely finding no
        presale products). The merged list returned here cannot represent
        that on its own — regular app-only leftovers can make the overall
        list non-empty even when presale fetch failed — so cache-writing
        callers (recommendations/views.py, recommendations/tasks.py) must
        check this flag and use the short TTL instead of the long one, or a
        transient presale outage would hide presale items for the full
        long-TTL window instead of being retried on the next cache miss.
        """
        presale_products = self.get_presale_products()
        self.presale_fetch_failed = presale_products is None
        if presale_products is None:
            presale_products = []
        presale_ids = {p['id'] for p in presale_products}
        query = """
        query appOnlyProducts($cursor: String) {
            products(first: 50, after: $cursor, query: "tag:'app-only'") {
                pageInfo { hasNextPage endCursor }
                edges {
                    node {
                        id
                        legacyResourceId
                        title
                        handle
                        status
                        tags
                        createdAt
                        description(truncateAt: 600)
                        featuredImage { url }
                        variants(first: 10) {
                            edges {
                                node {
                                    id
                                    legacyResourceId
                                    price
                                    inventoryQuantity
                                    selectedOptions { name value }
                                }
                            }
                        }
                        metafields(first: 30, namespace: "custom") {
                            edges { node { key value type } }
                        }
                    }
                }
            }
        }
        """

        products = []
        cursor = None
        for _page in range(10):  # safety bound; app-only sets are small
            data = self._graphql_request(query, {"cursor": cursor})
            if not data:
                break
            conn = data.get('products') or {}
            for edge in conn.get('edges') or []:
                node = edge['node']
                parsed = self._parse_app_only_product(node)
                if parsed:
                    products.append(parsed)
            page_info = conn.get('pageInfo') or {}
            if not page_info.get('hasNextPage'):
                break
            cursor = page_info.get('endCursor')

        # Dedupe: a product carrying both tags is a presale product first.
        products = [p for p in products if p['id'] not in presale_ids]

        # Buyable batch first, archived (gemist) wall after; newest first
        # within each batch (ISO timestamps compare lexicographically, and the
        # stable buyable pass preserves the date order per batch)
        products.sort(key=lambda p: p.get('created_at') or '', reverse=True)
        products.sort(key=lambda p: not p['buyable'])

        # Presale (active campaign) first, newest first within the batch,
        # then the app-only batch (buyable, then archived) as above.
        presale_products.sort(key=lambda p: p.get('created_at') or '', reverse=True)
        return presale_products + products

    def get_presale_products(self) -> Optional[list]:
        """
        Fetch presale leftover products: after a WhatsApp presale, leftover
        beer becomes ONE new ACTIVE product tagged `presale` (plus
        `presale-run-<id>`), carrying `custom.estimated_delivery_date` and
        generous inventory. Normally single-variant — use variants[0] — but
        `_parse_presale_product` guards against a product that was
        hand-tagged `presale` while still carrying an `Editie` option (see
        its docstring).

        `status:active` is explicit and load-bearing: the Admin API's
        product search does NOT implicitly filter by status (see
        `search_products`'s own explicit `status:active`), so a presale that
        gets stopped — the management system flips it to DRAFT — must be
        excluded here or it would keep appearing in the app after being
        pulled.

        The `tag:'presale'` clause in the query below is a COARSE prefilter
        ONLY — Shopify's Admin Search tokenizes `tag:` on hyphens, so it also
        matches any tag merely containing the word, e.g. last year's
        `chicago-2025-presale` campaign tag or a WhatsApp import tag like
        `21-02-presale`. Verified against live prod data (2026-11-15): the
        loose search returns 351 products, only 26 of which carry the real,
        exact `presale` tag together with a `presale-run-<id>` tag (today's
        run 113); the other 325 are stale — including 2 still ACTIVE
        products from the 2025 campaign that would otherwise be served to the
        app as "current" pre-orders with no delivery date at all. So
        `_parse_presale_product` enforces the real filter itself: EXACT
        membership of `presale` in the node's own `tags` list, AND at least
        one tag starting with `presale-run-` (the run id is read dynamically
        from that tag, never hardcoded — the next presale run must pass this
        filter without a code change). Do not rely on the GraphQL query
        clause alone for correctness.

        Returns None (never []) when the first page request itself fails,
        so callers can tell "fetch failed, unknown" apart from "fetched
        successfully, genuinely no presale items right now" — the two must
        not share a cache TTL (see get_app_only_products /
        `presale_fetch_failed`). A failure on a LATER page (mid-pagination)
        still returns whatever was collected so far, matching
        `_paginated_request`'s `raise_on_error=False` behavior elsewhere in
        this file.
        """
        query = """
        query presaleProducts($cursor: String) {
            products(first: 50, after: $cursor, query: "tag:'presale' AND status:active") {
                pageInfo { hasNextPage endCursor }
                edges {
                    node {
                        id
                        legacyResourceId
                        title
                        handle
                        status
                        tags
                        createdAt
                        description(truncateAt: 600)
                        featuredImage { url }
                        variants(first: 5) {
                            edges {
                                node {
                                    id
                                    legacyResourceId
                                    price
                                    inventoryQuantity
                                    selectedOptions { name value }
                                }
                            }
                        }
                        metafields(first: 30, namespace: "custom") {
                            edges { node { key value type } }
                        }
                    }
                }
            }
        }
        """

        products = []
        cursor = None
        fetched_any_page = False
        for _page in range(10):  # safety bound; presale sets are small
            data = self._graphql_request(query, {"cursor": cursor})
            if not data:
                if not fetched_any_page:
                    logger.error(
                        "Presale product fetch failed on the first page; "
                        "returning None (unknown), not an empty list"
                    )
                    return None
                break
            fetched_any_page = True
            conn = data.get('products') or {}
            for edge in conn.get('edges') or []:
                node = edge['node']
                parsed = self._parse_presale_product(node)
                if parsed:
                    products.append(parsed)
            page_info = conn.get('pageInfo') or {}
            if not page_info.get('hasNextPage'):
                break
            cursor = page_info.get('endCursor')

        return products

    #: Exact Shopify tag every real presale listing carries. The GraphQL
    #: search in get_presale_products() uses this as `tag:'presale'`, which
    #: Shopify tokenizes on hyphens and so ALSO matches unrelated tags like
    #: `chicago-2025-presale` — this constant is for the real, exact check
    #: below, not the search clause.
    PRESALE_TAG = 'presale'
    #: Prefix of the per-run tag (`presale-run-<run_id>`) a real presale
    #: listing also carries. The run id is read from the tag at parse time —
    #: never hardcode a specific run here.
    PRESALE_RUN_TAG_PREFIX = 'presale-run-'

    @classmethod
    def _parse_presale_product(cls, node: dict) -> Optional[dict]:
        """Parse one GraphQL presale product node into the app-shop dict shape."""
        import json as _json

        # The real filter: get_presale_products()'s `tag:'presale'` search
        # clause is a coarse prefilter that also matches e.g.
        # `chicago-2025-presale` (hyphen tokenization) or an old WhatsApp
        # import tag with "presale" in it. A real, current presale listing
        # carries the EXACT `presale` tag AND a `presale-run-<id>` tag (see
        # graduate_presale_product / _create_webshop_product in the hob repo,
        # apps/integrations/shopify/products.py). Requiring both here —
        # checked against the node's own tags, not the search result —
        # dropped exactly the 325 stale/unrelated products out of 351 when
        # verified against live prod data on 2026-11-15, including 2 ACTIVE
        # leftovers from the 2025 campaign that would otherwise have been
        # served to the app as "current" pre-orders with no delivery date.
        tags = node.get('tags') or []
        if cls.PRESALE_TAG not in tags:
            return None
        if not any(tag.startswith(cls.PRESALE_RUN_TAG_PREFIX) for tag in tags):
            logger.warning(
                f"Product {node.get('legacyResourceId')} carries the exact "
                f"`presale` tag but no `presale-run-<id>` tag; skipping — "
                f"it cannot be attributed to a current presale run"
            )
            return None

        variant_edges = (node.get('variants') or {}).get('edges') or []
        if not variant_edges:
            return None

        # A human could hand-tag a regular two-variant (Editie Sale/App)
        # product `presale` in Shopify admin. Blindly taking variants[0]
        # would then risk exposing the Sale variant — the WhatsApp deal
        # price and full sale inventory — in the app. If ANY variant
        # carries an Editie option, this is really an app-only-shaped
        # product wearing the wrong tag: prefer the App variant (same
        # selector _parse_app_only_product uses); with no App variant,
        # skip the product entirely rather than guess which one is safe.
        variants = [edge['node'] for edge in variant_edges]
        has_editie_option = any(
            any(o.get('name') == 'Editie' for o in (v.get('selectedOptions') or []))
            for v in variants
        )
        if has_editie_option:
            variant = next(
                (v for v in variants if any(
                    o.get('name') == 'Editie' and o.get('value') == 'App'
                    for o in (v.get('selectedOptions') or [])
                )),
                None,
            )
            if not variant:
                logger.warning(
                    f"Presale product {node.get('legacyResourceId')} carries "
                    f"an Editie option with no App variant; skipping"
                )
                return None
        else:
            variant = variants[0]

        inventory = variant.get('inventoryQuantity') or 0
        # Unlike app-only leftovers (which keep a sold-out, non-archived item
        # as the "gemist" card), a presale has no archive concept at all — a
        # sold-out item here just means the current run is sold out, not that
        # the campaign is over. Keeping it with buyable=False would make the
        # PWA render it on the not-buyable branch, which is the missed-deal
        # card (struck-through double prices, "sale voorbij" copy) — wrong
        # for a still-running presale. So it is dropped outright, exactly
        # like a sold-out app-only product without the archive tag.
        if inventory <= 0:
            return None
        buyable = True  # no app-archived concept here

        metafields = {}
        for m_edge in (node.get('metafields') or {}).get('edges') or []:
            m = m_edge['node']
            metafields[m['key']] = m['value']

        def _mf_json(key):
            raw = metafields.get(key)
            if not raw:
                return None
            try:
                return _json.loads(raw)
            except (ValueError, TypeError):
                return None

        rating = None
        score = _mf_json('untappd_score')
        if isinstance(score, dict):
            try:
                rating = float(score.get('value'))
            except (TypeError, ValueError):
                rating = None
        if rating is None and metafields.get('untappd_rating'):
            try:
                rating = float(metafields['untappd_rating'])
            except (TypeError, ValueError):
                rating = None

        untappd_link = _mf_json('untappd_link')
        untappd_url = untappd_link.get('url') if isinstance(untappd_link, dict) else None

        checkins = None
        if metafields.get('untappd_checkins'):
            try:
                checkins = int(metafields['untappd_checkins'])
            except (TypeError, ValueError):
                checkins = None

        image = node.get('featuredImage') or {}

        # Presale: a FUTURE ETA is the normal case (the point is selling
        # before the delivery arrives), unlike the app-only path where a
        # future ETA marks an exceptional pre-order. A PAST ETA is
        # deliberately NOT dropped here either: the shop's management system
        # removes the `presale` tag server-side once the window closes, so
        # this feed should just reflect whatever the product currently
        # carries rather than re-deriving staleness client-side.
        eta = metafields.get('estimated_delivery_date') or None

        price = variant.get('price')

        return {
            'id': node.get('legacyResourceId'),
            'title': metafields.get('app_title') or node.get('title'),
            'shopify_title': node.get('title'),
            'handle': node.get('handle'),
            'description': node.get('description') or '',
            'image_url': image.get('url') or '',
            'tags': node.get('tags') or [],
            'created_at': node.get('createdAt'),
            'price': price,
            # No separate WhatsApp price to show for a presale item.
            'sale_price': price,
            'buyable': buyable,
            'variant_id': str(variant.get('legacyResourceId') or ''),
            'inventory': inventory,
            'untappd_rating': rating,
            'untappd_checkins': checkins,
            'untappd_url': untappd_url,
            'style': metafields.get('soort_bier') or '',
            'abv': metafields.get('alcoholpercentage') or '',
            'country': metafields.get('land_van_herkomst') or '',
            'volume': metafields.get('inhoud') or '',
            'deposit': metafields.get('deposit') or '',
            'estimated_delivery_date': eta,
            # Additive marker so a future PWA build can tell presale items
            # apart; older/current PWA code ignores unknown keys.
            'is_presale': True,
        }

    @staticmethod
    def _parse_app_only_product(node: dict) -> Optional[dict]:
        """Parse one GraphQL product node into an app-shop dict (or None)."""
        import json as _json

        # The App variant carries the secondary price and the leftover stock;
        # the Sale variant's price is the WhatsApp deal shown for comparison.
        app_variant = None
        sale_variant = None
        for v_edge in (node.get('variants') or {}).get('edges') or []:
            v = v_edge['node']
            options = {o['name']: o['value'] for o in v.get('selectedOptions') or []}
            if options.get('Editie') == 'App':
                app_variant = v
            elif options.get('Editie') == 'Sale':
                sale_variant = v
        if not app_variant:
            return None

        # `app-archived` = app window closed by a newer sale: keep the product
        # visible as a missed deal (not buyable). Without the tag, zero
        # inventory just means sold out — drop it as before.
        archived = 'app-archived' in (node.get('tags') or [])
        inventory = app_variant.get('inventoryQuantity') or 0
        if inventory <= 0 and not archived:
            return None
        buyable = not archived and inventory > 0

        metafields = {}
        for m_edge in (node.get('metafields') or {}).get('edges') or []:
            m = m_edge['node']
            metafields[m['key']] = m['value']

        def _mf_json(key):
            raw = metafields.get(key)
            if not raw:
                return None
            try:
                return _json.loads(raw)
            except (ValueError, TypeError):
                return None

        rating = None
        score = _mf_json('untappd_score')
        if isinstance(score, dict):
            try:
                rating = float(score.get('value'))
            except (TypeError, ValueError):
                rating = None
        if rating is None and metafields.get('untappd_rating'):
            try:
                rating = float(metafields['untappd_rating'])
            except (TypeError, ValueError):
                rating = None

        untappd_link = _mf_json('untappd_link')
        untappd_url = untappd_link.get('url') if isinstance(untappd_link, dict) else None

        checkins = None
        if metafields.get('untappd_checkins'):
            try:
                checkins = int(metafields['untappd_checkins'])
            except (TypeError, ValueError):
                checkins = None

        image = node.get('featuredImage') or {}

        # Pre-order: hob's custom.estimated_delivery_date metafield (date,
        # YYYY-MM-DD) marks beer sold BEFORE the brewery delivery arrives.
        # Selling those in the app window is deliberate (decided 2026-10-14 —
        # pre-ordering is an app perk) but the app must SAY so. A past ETA is
        # dropped: hob's standing policy is that ETAs are pushed forward when
        # shipments slip, so a passed date means the beer arrived.
        eta = metafields.get('estimated_delivery_date') or None
        if eta:
            from datetime import date as _date
            try:
                if _date.fromisoformat(eta) < _date.today():
                    eta = None
            except (TypeError, ValueError):
                eta = None

        return {
            'id': node.get('legacyResourceId'),
            'title': metafields.get('app_title') or node.get('title'),
            'shopify_title': node.get('title'),
            'handle': node.get('handle'),
            'description': node.get('description') or '',
            'image_url': image.get('url') or '',
            'tags': node.get('tags') or [],
            'created_at': node.get('createdAt'),
            'price': app_variant.get('price'),
            'sale_price': sale_variant.get('price') if sale_variant else None,
            'buyable': buyable,
            'variant_id': str(app_variant.get('legacyResourceId') or ''),
            'inventory': inventory,
            'untappd_rating': rating,
            'untappd_checkins': checkins,
            'untappd_url': untappd_url,
            'style': metafields.get('soort_bier') or '',
            'abv': metafields.get('alcoholpercentage') or '',
            'country': metafields.get('land_van_herkomst') or '',
            'volume': metafields.get('inhoud') or '',
            'deposit': metafields.get('deposit') or '',
            # Future delivery date = pre-order; the app labels the card
            'estimated_delivery_date': eta,
        }

    @staticmethod
    def _rich_variant_purchasable(variant: dict) -> bool:
        """
        GraphQL-field equivalent of `_variant_available()` (the REST
        purchasability check used by get_active_products()): untracked
        inventory, or inventory_policy CONTINUE, or quantity > 0. GraphQL has
        no direct analogue of REST's `inventory_management` string — the
        equivalent signal is `inventoryItem.tracked` (False = untracked =
        always purchasable, mirroring a falsy inventory_management).
        """
        tracked = (variant.get('inventoryItem') or {}).get('tracked')
        if not tracked:
            return True
        if (variant.get('inventoryPolicy') or '').upper() == 'CONTINUE':
            return True
        return (variant.get('inventoryQuantity') or 0) > 0

    @staticmethod
    def _parse_rich_product(node: dict) -> Optional[dict]:
        """
        Parse one GraphQL product node (from get_active_products_rich) into
        the Bierhoppen swipe-feature dict, or None when the product has no
        purchasable variant.

        Metafield parsing mirrors `_parse_app_only_product` exactly — that
        method is the ground truth for this store's `custom` metafield
        contract (legacy JSON `untappd_score` falling back to plain-decimal
        `untappd_rating`, JSON `untappd_link.url`, `untappd_checkins`,
        `soort_bier`, `alcoholpercentage`, `land_van_herkomst`, `inhoud`).

        A variant must ALSO require shipping to be selected — live catalog
        check (2026-12-14) found every one of the store's 22 non-shipping
        active products is an event/tasting/diner ticket or a Fee/FeeFlex
        Fee line, none of which are swipeable beers. `requiresShipping` is
        the structural signal for that (digital/service/ticket products set
        it false); Shopify always sends the field, but we treat a missing
        value as shippable (True) so a parser hiccup can never nuke the
        whole catalog. A product with no variant that is BOTH purchasable
        AND shipping-requiring is excluded entirely (returns None).
        """
        import json as _json

        variant_edges = (node.get('variants') or {}).get('edges') or []
        variant = None
        for v_edge in variant_edges:
            v = v_edge['node']
            if not ShopifyService._rich_variant_purchasable(v):
                continue
            requires_shipping = (v.get('inventoryItem') or {}).get('requiresShipping')
            if requires_shipping is False:
                continue
            variant = v
            break
        if not variant:
            return None

        metafields = {}
        for m_edge in (node.get('metafields') or {}).get('edges') or []:
            m = m_edge['node']
            metafields[m['key']] = m['value']

        def _mf_json(key):
            raw = metafields.get(key)
            if not raw:
                return None
            try:
                return _json.loads(raw)
            except (ValueError, TypeError):
                return None

        rating = None
        score = _mf_json('untappd_score')
        if isinstance(score, dict):
            try:
                rating = float(score.get('value'))
            except (TypeError, ValueError):
                rating = None
        if rating is None and metafields.get('untappd_rating'):
            try:
                rating = float(metafields['untappd_rating'])
            except (TypeError, ValueError):
                rating = None

        untappd_link = _mf_json('untappd_link')
        untappd_url = untappd_link.get('url') if isinstance(untappd_link, dict) else None

        checkins = None
        if metafields.get('untappd_checkins'):
            try:
                checkins = int(metafields['untappd_checkins'])
            except (TypeError, ValueError):
                checkins = None

        abv = None
        raw_abv = metafields.get('alcoholpercentage')
        if raw_abv:
            try:
                abv = float(str(raw_abv).replace(',', '.'))
            except (TypeError, ValueError):
                abv = None

        product_type = (node.get('productType') or '').strip()
        style = metafields.get('soort_bier') or product_type or ''

        tags = [
            tag.strip().lower()
            for tag in (node.get('tags') or [])
            if tag and tag.strip()
        ]

        image = node.get('featuredImage') or {}
        handle = node.get('handle') or ''

        # Guest Bierhoppen funnel (2026-12-15): up to 5 images, featured
        # image first (so `image_url` == `image_urls[0]` always), then the
        # product's other images deduped in Shopify's returned order. Most
        # products only have the one featured image; this is additive and
        # every existing consumer reads `image_url` unchanged.
        image_urls = []
        featured_url = image.get('url') or ''
        if featured_url:
            image_urls.append(featured_url)
        for img_edge in (node.get('images') or {}).get('edges') or []:
            img_url = (img_edge.get('node') or {}).get('url')
            if img_url and img_url not in image_urls:
                image_urls.append(img_url)
            if len(image_urls) >= 5:
                break

        # Plain-text description, stripped and capped. The cap was 300
        # chars, but the ⓘ overlay shows this as THE product description
        # behind a deliberate extra tap — a mid-sentence cut there reads as
        # a bug (PO 2026-12-15: "hiding/cutting off info feels weird").
        # 1200 chars covers virtually every real description; the rare
        # longer one is cut at the last sentence end past 300 so it still
        # reads as complete prose. Strip a leading generated
        # "Productdetails:" block first (see
        # _strip_productdetails_boilerplate) — it just restates data
        # already shown as chips.
        # Prefer prose + bullets rebuilt from descriptionHtml (clean
        # paragraph breaks, list block excluded — it becomes
        # description_items); fall back to Shopify's flattened plain
        # description, with the legacy leading-boilerplate strip.
        html_prose, description_items = _parse_description_html(
            node.get('descriptionHtml') or ''
        )
        if html_prose is not None:
            description = html_prose
        else:
            description = (node.get('description') or '').strip()
            description = _strip_productdetails_boilerplate(description)
        if len(description) > 1200:
            cut = description[:1200]
            sentence_end = cut.rfind('. ')
            if sentence_end > 300:
                description = cut[:sentence_end + 1]
            else:
                description = cut.rstrip() + '...'

        legacy_id = node.get('legacyResourceId')
        try:
            product_id = int(legacy_id)
        except (TypeError, ValueError):
            product_id = legacy_id

        # The Shopify `vendor` field is usually the shop itself ("House Of
        # Beers"), not the actual brewery — the real brewery lives in the
        # `custom.merk` metafield (synced by the sibling Beer_recommender
        # pipeline as `merk`). Fall back to node vendor when merk is absent,
        # blank, or the placeholder "Overig" (= "other", seen live on cards
        # 2026-12-14 — a placeholder is worse than the fallback).
        merk = (metafields.get('merk') or '').strip()
        if merk.lower() == 'overig':
            merk = ''
        vendor = merk or node.get('vendor') or ''

        return {
            'id': product_id,
            'title': node.get('title') or '',
            'vendor': vendor,
            'product_type': product_type,
            'style': style,
            'tags': tags,
            'price': variant.get('price'),
            'variant_id': str(variant.get('legacyResourceId') or ''),
            'image_url': image.get('url') or '',
            'image_urls': image_urls,
            'handle': handle,
            'product_url': f"{SHOP_BASE_URL}/products/{handle}",
            'created_at': node.get('createdAt') or '',
            'abv': abv,
            'untappd_rating': rating,
            'untappd_checkins': checkins,
            'untappd_url': untappd_url,
            'country': metafields.get('land_van_herkomst') or None,
            'volume': metafields.get('inhoud') or None,
            'description': description,
            'description_items': description_items,
            'inventory': variant.get('inventoryQuantity'),
        }

    def get_active_products_rich(self) -> list:
        """
        Fetch ALL active products with the full catalog detail the
        "Bierhoppen" swipe feature needs — richer than get_active_products()
        (REST, compact dict, used by the random-beer endpoint).

        GraphQL, paginated 50/page (same page size as
        get_app_only_products()/get_presale_products()), filtered to
        `status:active`. Only products with at least one variant that is
        BOTH purchasable (mirrors get_active_products()'s REST
        `_variant_available()` check via `_rich_variant_purchasable()`
        above) AND requires shipping are included — the shipping check
        structurally excludes events/tastings/tickets and Fee lines, none
        of which are swipeable beers (see `_parse_rich_product()`).
        Metafield parsing is done by `_parse_rich_product()`, which mirrors
        `_parse_app_only_product` (the ground truth for this store's
        metafield contract).

        The safety bound below (200 pages = up to 10,000 products) is much
        larger than the small app-only/presale sets' bound of 10 pages,
        since this walks the WHOLE active catalog.

        Returns a list of dicts with a FROZEN key contract — see
        users/test_rich_products.py and recommendations/tasks.py's cache
        warm (`refresh_random_beer_products`), which another builder may be
        reading concurrently; do not rename keys here without updating both.
        Returns [] (never raises) on total fetch failure, AND on a failure
        partway through pagination (e.g. Shopify THROTTLED mid-walk) — a
        partial catalog must never be returned as if it were complete, since
        callers cache this result for 2h. Only a walk that reaches
        `pageInfo.hasNextPage: false` returns the accumulated list. Callers
        that cache this must not overwrite a good cache with an empty result
        (mirrors the existing lean-cache warm semantics).
        """
        query = """
        query activeProductsRich($cursor: String) {
            products(first: 50, after: $cursor, query: "status:active") {
                pageInfo { hasNextPage endCursor }
                edges {
                    node {
                        id
                        legacyResourceId
                        title
                        vendor
                        productType
                        handle
                        tags
                        createdAt
                        description
                        descriptionHtml
                        featuredImage { url }
                        images(first: 5) {
                            edges { node { url } }
                        }
                        variants(first: 10) {
                            edges {
                                node {
                                    id
                                    legacyResourceId
                                    price
                                    inventoryQuantity
                                    inventoryPolicy
                                    inventoryItem { tracked requiresShipping }
                                }
                            }
                        }
                        metafields(first: 30, namespace: "custom") {
                            edges { node { key value type } }
                        }
                    }
                }
            }
        }
        """

        products = []
        cursor = None
        failed = False
        for _page in range(200):  # safety bound; walks the whole active catalog
            data = None
            for attempt, pause in enumerate((0,) + RICH_WALK_RETRY_SLEEPS):
                if pause:
                    # Throttled: this walk drains Shopify's leaky bucket
                    # faster than it refills (observed in prod 2026-12-14 —
                    # two complete walk failures back-to-back). Waiting lets
                    # the bucket recover so the SAME page can be retried,
                    # instead of aborting the whole walk.
                    time.sleep(pause)
                data = self._graphql_request(query, {"cursor": cursor})
                if data:
                    break
            if not data:
                # A failed/throttled request mid-pagination leaves `products`
                # holding only PART of the active catalog. Callers (the
                # swipe cache warm) cache whatever we return here for 2h as
                # if it were the complete catalog — a partial list must
                # never be mistaken for the whole thing, so we discard it
                # below rather than returning it.
                failed = True
                logger.error(
                    "get_active_products_rich: GraphQL request failed "
                    f"mid-pagination after accumulating {len(products)} "
                    "product(s) — discarding partial catalog walk"
                )
                break
            conn = data.get('products') or {}
            for edge in conn.get('edges') or []:
                node = edge['node']
                parsed = self._parse_rich_product(node)
                if parsed:
                    products.append(parsed)
            page_info = conn.get('pageInfo') or {}
            if not page_info.get('hasNextPage'):
                break
            cursor = page_info.get('endCursor')

        if failed:
            return []

        logger.info(
            f"Fetched {len(products)} active purchasable products (rich) from Shopify"
        )
        return products

    # Every discount code the app mints carries one of these prefixes, so a
    # code on an order attributes that order to the app feature that made it.
    APP_CODE_PREFIXES = {
        'SIX-': 'sixpack',     # sixpack generator packs
        'HOB-': 'loyalty',     # loyalty reward redemptions + campaign qualification codes
        'BDAY-': 'birthday',   # birthday gift codes
        'WIN-': 'raffle',      # campaign raffle prize codes
        'GIFT-': 'deck_gift',  # Bierhoppen deck gift codes
    }

    def get_app_sales_report(self, start_date: str, end_date: str) -> Optional[dict]:
        """
        One scan of paid orders created in [start_date, end_date] (inclusive
        ISO dates) that attributes all app-driven money:

        - app_shop: order lines on an App variant (option Editie=App). The App
          variant is only purchasable through the PWA, so these lines are
          exactly the app-shop's sales. Revenue is the discounted line total
          (gross of order-level discount codes).
        - sixpack: orders redeeming a SIX- code or tagged
          attributes[source]=app-sixpack. Revenue is the order subtotal
          actually paid (after discounts, before shipping).
        - codes: per app feature (sixpack/loyalty/birthday), how many orders
          used one of its codes, the revenue on those orders and the € the
          codes discounted — i.e. what each program cost and touched.

        Scans newest-first (bounded at 10000 orders; `truncated` flags when
        the window held more, dropping only the oldest tail). Returns None
        when the order query fails, so callers can distinguish 'no sales'
        from 'no data'. Slow for big ranges — run it in a Celery task, not a
        request cycle.
        """
        from datetime import date, timedelta

        end_exclusive = (date.fromisoformat(end_date) + timedelta(days=1)).isoformat()
        order_filter = (
            f"created_at:>={start_date} AND created_at:<{end_exclusive}"
            f" AND financial_status:paid"
        )
        query = """
        query appSalesReport($cursor: String, $q: String!) {
            orders(first: 250, after: $cursor, query: $q, sortKey: CREATED_AT, reverse: true) {
                pageInfo { hasNextPage endCursor }
                edges {
                    node {
                        name
                        customAttributes { key value }
                        discountCodes
                        currentSubtotalPriceSet { shopMoney { amount } }
                        totalDiscountsSet { shopMoney { amount } }
                        lineItems(first: 50) {
                            edges {
                                node {
                                    quantity
                                    discountedTotalSet { shopMoney { amount } }
                                    variant { selectedOptions { name value } }
                                }
                            }
                        }
                    }
                }
            }
        }
        """

        app_shop = {'units': 0, 'revenue': 0.0, 'orders': set()}
        sixpack = {'orders': set(), 'revenue': 0.0}
        codes = {
            feature: {'orders': 0, 'revenue': 0.0, 'discounted': 0.0}
            for feature in self.APP_CODE_PREFIXES.values()
        }
        truncated = True
        cursor = None
        for _page in range(40):  # bounded: 10000 most recent orders max
            data = self._graphql_request(
                query,
                {"cursor": cursor, "q": order_filter},
            )
            if not data:
                return None
            conn = data.get('orders') or {}
            for edge in conn.get('edges') or []:
                node = edge['node']
                name = node.get('name')
                subtotal = float(((node.get('currentSubtotalPriceSet') or {})
                                  .get('shopMoney') or {}).get('amount') or 0)
                discounts = float(((node.get('totalDiscountsSet') or {})
                                   .get('shopMoney') or {}).get('amount') or 0)
                attrs = {
                    a['key']: a['value']
                    for a in node.get('customAttributes') or []
                }

                for li_edge in (node.get('lineItems') or {}).get('edges') or []:
                    li = li_edge['node']
                    options = {
                        o['name']: o['value']
                        for o in (li.get('variant') or {}).get('selectedOptions') or []
                    }
                    if options.get('Editie') == 'App':
                        app_shop['units'] += li.get('quantity') or 0
                        amount = ((li.get('discountedTotalSet') or {})
                                  .get('shopMoney') or {}).get('amount')
                        app_shop['revenue'] += float(amount or 0)
                        app_shop['orders'].add(name)

                order_features = set()
                for code in node.get('discountCodes') or []:
                    for prefix, feature in self.APP_CODE_PREFIXES.items():
                        if code.upper().startswith(prefix):
                            order_features.add(feature)
                for feature in order_features:
                    codes[feature]['orders'] += 1
                    codes[feature]['revenue'] += subtotal
                    codes[feature]['discounted'] += discounts

                if 'sixpack' in order_features or attrs.get('source') == 'app-sixpack':
                    sixpack['orders'].add(name)
                    sixpack['revenue'] += subtotal

            page_info = conn.get('pageInfo') or {}
            if not page_info.get('hasNextPage'):
                truncated = False
                break
            cursor = page_info.get('endCursor')

        for feature in codes.values():
            feature['revenue'] = round(feature['revenue'], 2)
            feature['discounted'] = round(feature['discounted'], 2)

        return {
            'app_shop': {
                'units': app_shop['units'],
                'revenue': round(app_shop['revenue'], 2),
                'orders': len(app_shop['orders']),
            },
            'sixpack': {
                'orders': len(sixpack['orders']),
                'revenue': round(sixpack['revenue'], 2),
            },
            'codes': codes,
            'truncated': truncated,
        }

    def create_basic_discount(
        self,
        code: str,
        title: str,
        discount_type: str,
        value: float,
        usage_limit: int = 1,
        product_ids: list = None,
        applies_once_per_customer: bool = True,
        ends_at=None,
        minimum_subtotal: float = None,
        customer_id: str = None,
        combines_with: dict = None,
    ) -> Optional[dict]:
        """
        Create a basic discount code (fixed amount or percentage off).

        Args:
            code: The discount code string
            title: Title for the discount
            discount_type: 'fixed_amount' or 'percentage'
            value: Discount value (amount or percentage 0-100)
            usage_limit: Max number of uses
            product_ids: List of product GIDs to apply to (None = all products)
            applies_once_per_customer: Limit to one use per customer
            ends_at: datetime the code expires (optional, None = never expires)
            minimum_subtotal: Minimum cart subtotal required for the code
            customer_id: Numeric Shopify customer id — locks the code to that
                one customer (None = usable by anyone holding the code)
            combines_with: Override the discount classes this code stacks with
                (defaults to COMBINES_WITH_ALL; pass {} for a code that must
                stand alone)
        """
        # Build the discount value
        if discount_type == "percentage":
            customer_gets_value = {
                "percentage": value / 100  # Convert to decimal (10% = 0.1)
            }
        else:  # fixed_amount
            customer_gets_value = {
                "discountAmount": {
                    "amount": str(value),
                    "appliesOnEachItem": False
                }
            }

        # Build items targeting
        if product_ids:
            items = {
                "products": {
                    "productsToAdd": product_ids
                }
            }
        else:
            items = {"all": True}

        query = """
        mutation discountCodeBasicCreate($basicCodeDiscount: DiscountCodeBasicInput!) {
            discountCodeBasicCreate(basicCodeDiscount: $basicCodeDiscount) {
                codeDiscountNode {
                    id
                    codeDiscount {
                        ... on DiscountCodeBasic {
                            codes(first: 1) {
                                nodes {
                                    code
                                }
                            }
                        }
                    }
                }
                userErrors {
                    code
                    field
                    message
                }
            }
        }
        """

        # A linked customer narrows the code to exactly one person; without
        # one, usage_limit bounds the exposure instead.
        if customer_id:
            customer_selection = {
                "customers": {"add": [f"gid://shopify/Customer/{customer_id}"]}
            }
        else:
            customer_selection = {"all": True}

        variables = {
            "basicCodeDiscount": {
                "title": title,
                "code": code,
                "startsAt": timezone.now().isoformat(),
                "usageLimit": usage_limit,
                "appliesOncePerCustomer": applies_once_per_customer,
                "customerSelection": customer_selection,
                "combinesWith": (
                    COMBINES_WITH_ALL if combines_with is None else combines_with
                ),
                "customerGets": {
                    "value": customer_gets_value,
                    "items": items
                }
            }
        }

        # Optional expiry
        if ends_at:
            variables["basicCodeDiscount"]["endsAt"] = ends_at.isoformat()

        # Optional minimum cart subtotal
        if minimum_subtotal is not None:
            variables["basicCodeDiscount"]["minimumRequirement"] = {
                "subtotal": {
                    "greaterThanOrEqualToSubtotal": str(minimum_subtotal)
                }
            }

        data = self._graphql_request(query, variables)
        if not data:
            return None

        result = data.get("discountCodeBasicCreate", {})
        user_errors = result.get("userErrors", [])

        if user_errors:
            logger.error(f"Discount creation errors: {user_errors}")
            return None

        discount_node = result.get("codeDiscountNode")
        if discount_node:
            logger.info(f"Created Shopify discount code: {code}")
            return {
                "discount_id": discount_node["id"],
                "code": code,
            }

        return None

    def create_free_shipping_discount(
        self,
        code: str,
        title: str,
        usage_limit: int = 1,
        applies_once_per_customer: bool = True,
        combines_with: dict = None,
    ) -> Optional[dict]:
        """
        Create a free shipping discount code.

        `combines_with` defaults to COMBINES_WITH_ALL. Note that Shopify never
        stacks two shipping discounts on one order regardless of this flag —
        the flag is what lets this code ride along with a product or order
        discount.
        """

        query = """
        mutation discountCodeFreeShippingCreate($freeShippingCodeDiscount: DiscountCodeFreeShippingInput!) {
            discountCodeFreeShippingCreate(freeShippingCodeDiscount: $freeShippingCodeDiscount) {
                codeDiscountNode {
                    id
                    codeDiscount {
                        ... on DiscountCodeFreeShipping {
                            codes(first: 1) {
                                nodes {
                                    code
                                }
                            }
                        }
                    }
                }
                userErrors {
                    code
                    field
                    message
                }
            }
        }
        """

        variables = {
            "freeShippingCodeDiscount": {
                "title": title,
                "code": code,
                "startsAt": timezone.now().isoformat(),
                "usageLimit": usage_limit,
                "appliesOncePerCustomer": applies_once_per_customer,
                "customerSelection": {"all": True},
                "combinesWith": (
                    COMBINES_WITH_ALL if combines_with is None else combines_with
                ),
                "destination": {"all": True}
            }
        }

        data = self._graphql_request(query, variables)
        if not data:
            return None

        result = data.get("discountCodeFreeShippingCreate", {})
        user_errors = result.get("userErrors", [])

        if user_errors:
            logger.error(f"Free shipping discount creation errors: {user_errors}")
            return None

        discount_node = result.get("codeDiscountNode")
        if discount_node:
            logger.info(f"Created Shopify free shipping code: {code}")
            return {
                "discount_id": discount_node["id"],
                "code": code,
            }

        return None

    def create_free_product_discount(
        self,
        code: str,
        title: str,
        product_id: str,
        usage_limit: int = 1,
        applies_once_per_customer: bool = True,
    ) -> Optional[dict]:
        """
        Create a 100% off discount for a specific product (free product).

        Args:
            code: The discount code string
            title: Title for the discount
            product_id: Shopify product GID (e.g., gid://shopify/Product/123456)
            usage_limit: Max number of uses
        """
        return self.create_basic_discount(
            code=code,
            title=title,
            discount_type="percentage",
            value=100,  # 100% off = free
            usage_limit=usage_limit,
            product_ids=[product_id],
            applies_once_per_customer=applies_once_per_customer,
        )

    def get_product_cart_variant_id(self, product_gid: str) -> Optional[str]:
        """
        Numeric variant id to use in a /cart/<variant>:1 permalink for a
        product GID. Prefers the first variant that is available for sale so a
        cart link never lands on a sold-out variant; falls back to the first
        variant. Returns None when the lookup fails or the product has none —
        callers must treat None as "no cart link", never as an error.

        Note: for app-only sale products variants[0] is the Sale variant, but
        those are never used as campaign/prize products (the App variant is
        addressed directly by /api/recommendations/app-shop/).
        """
        query = """
        query cartVariant($id: ID!) {
            product(id: $id) {
                variants(first: 20) {
                    nodes { id availableForSale }
                }
            }
        }
        """
        data = self._graphql_request(query, {"id": product_gid})
        if not data:
            return None
        product = data.get("product") or {}
        nodes = (product.get("variants") or {}).get("nodes") or []
        if not nodes:
            return None
        chosen = next((n for n in nodes if n.get("availableForSale")), nodes[0])
        # gid://shopify/ProductVariant/123 -> 123 (cart permalinks want numeric)
        return str(chosen.get("id", "")).rsplit("/", 1)[-1] or None

    def get_discount_code_usage(self, code: str) -> Optional[int]:
        """
        How many times a discount code has been used, via
        codeDiscountNodeByCode. Returns None when the lookup fails or the code
        does not exist (callers must treat None as "unknown", not "unused").

        asyncUsageCount is Shopify's eventually-consistent usage counter; for
        our usage_limit=1 codes any value > 0 means redeemed.
        """
        query = """
        query codeUsage($code: String!) {
            codeDiscountNodeByCode(code: $code) {
                codeDiscount {
                    ... on DiscountCodeBasic { asyncUsageCount }
                    ... on DiscountCodeFreeShipping { asyncUsageCount }
                    ... on DiscountCodeBxgy { asyncUsageCount }
                }
            }
        }
        """
        data = self._graphql_request(query, {"code": code})
        if not data:
            return None
        node = data.get("codeDiscountNodeByCode")
        if not node:
            return None
        usage = (node.get("codeDiscount") or {}).get("asyncUsageCount")
        return int(usage) if usage is not None else None

    def set_discount_combines_with(
        self, code: str, combines_with: dict = None
    ) -> Optional[str]:
        """
        Make an ALREADY-MINTED code combinable.

        combinesWith lives on the Shopify discount, not on our row, so codes
        issued before we started sending the field stay stuck at
        "combines with nothing" until they are updated here. Used by
        `backfill_discount_combines`.

        Returns a short status string — 'updated', 'not_found', or 'failed' —
        rather than a bool, so the backfill can report per-code. Never raises.
        """
        combines_with = COMBINES_WITH_ALL if combines_with is None else combines_with

        lookup = """
        query codeNode($code: String!) {
            codeDiscountNodeByCode(code: $code) {
                id
                codeDiscount {
                    __typename
                }
            }
        }
        """
        data = self._graphql_request(lookup, {"code": code})
        if not data:
            return 'failed'

        node = data.get("codeDiscountNodeByCode")
        if not node:
            # Deleted in the Shopify admin, or never created. Nothing to fix.
            return 'not_found'

        typename = (node.get("codeDiscount") or {}).get("__typename")
        node_id = node["id"]

        # Each discount type has its own update mutation and input key; a
        # DiscountCodeBasic cannot be updated through the free-shipping one.
        if typename == 'DiscountCodeBasic':
            mutation_name, input_key, input_type = (
                'discountCodeBasicUpdate', 'basicCodeDiscount', 'DiscountCodeBasicInput'
            )
        elif typename == 'DiscountCodeFreeShipping':
            mutation_name, input_key, input_type = (
                'discountCodeFreeShippingUpdate', 'freeShippingCodeDiscount',
                'DiscountCodeFreeShippingInput',
            )
        else:
            logger.warning(f"Cannot set combinesWith on {code}: type {typename}")
            return 'failed'

        mutation = """
        mutation update($id: ID!, $input: %s!) {
            %s(id: $id, %s: $input) {
                userErrors { code field message }
            }
        }
        """ % (input_type, mutation_name, input_key)

        result = self._graphql_request(
            mutation, {"id": node_id, "input": {"combinesWith": combines_with}}
        )
        if not result:
            return 'failed'

        user_errors = (result.get(mutation_name) or {}).get("userErrors") or []
        if user_errors:
            logger.error(f"combinesWith update failed for {code}: {user_errors}")
            return 'failed'

        logger.info(f"Updated combinesWith on discount code {code}")
        return 'updated'

    def search_products(self, query: str, limit: int = 10) -> Optional[list]:
        """
        Live product search by title (active products only), via GraphQL —
        the REST products.json title filter only does exact matches.

        Returns a list of {'id', 'gid', 'title', 'sku', 'price', 'image_url',
        'tags'} dicts (first variant's sku/price), or None when the Shopify
        call fails so callers can distinguish 'no matches' from 'no answer'.
        Used by the Campagne Studio's product picker.
        """
        graphql = """
        query searchProducts($query: String!, $first: Int!) {
          products(first: $first, query: $query) {
            edges {
              node {
                id
                title
                tags
                featuredImage { url }
                variants(first: 1) { edges { node { sku price } } }
              }
            }
          }
        }
        """
        # Strip characters that would break out of the Shopify query string.
        safe = query.replace('\\', '').replace('"', '').replace("'", '')
        data = self._graphql_request(
            graphql,
            {'query': f'status:active AND title:*{safe}*', 'first': limit},
        )
        if data is None:
            return None

        return [
            self._product_node_to_dict(edge.get('node') or {})
            for edge in ((data.get('products') or {}).get('edges') or [])
        ]

    @staticmethod
    def _product_node_to_dict(node):
        """GraphQL product node -> the picker dict shape (see search_products)."""
        gid = node.get('id') or ''
        variant_edges = ((node.get('variants') or {}).get('edges') or [])
        variant = (variant_edges[0].get('node') if variant_edges else None) or {}
        image = node.get('featuredImage') or {}
        return {
            'id': gid.rsplit('/', 1)[-1],
            'gid': gid,
            'title': node.get('title') or '',
            'sku': variant.get('sku') or '',
            'price': variant.get('price'),
            'image_url': image.get('url') or '',
            'tags': node.get('tags') or [],
        }

    def get_products_by_ids(self, product_ids: list) -> Optional[list]:
        """
        Fetch products by numeric id (any status) via GraphQL nodes, in the
        same dict shape as search_products. Ids Shopify doesn't know are
        simply absent from the result. Returns None when the call fails so
        callers can distinguish 'not found' from 'no answer'. Used by the
        Campagne Studio picker when an admin pastes product ids.
        """
        graphql = """
        query productsByIds($ids: [ID!]!) {
          nodes(ids: $ids) {
            ... on Product {
              id
              title
              tags
              featuredImage { url }
              variants(first: 1) { edges { node { sku price } } }
            }
          }
        }
        """
        gids = [f'gid://shopify/Product/{pid}' for pid in product_ids]
        data = self._graphql_request(graphql, {'ids': gids})
        if data is None:
            return None
        return [
            self._product_node_to_dict(node)
            for node in (data.get('nodes') or [])
            if node and node.get('id')
        ]

    def get_product_image(self, product_gid: str) -> Optional[str]:
        """
        Get the featured image URL for a product.

        Args:
            product_gid: Shopify product GID (e.g., gid://shopify/Product/123456)

        Returns:
            Image URL or None
        """
        query = """
        query getProductImage($id: ID!) {
            product(id: $id) {
                featuredImage {
                    url
                }
            }
        }
        """

        data = self._graphql_request(query, {"id": product_gid})
        if data and data.get("product") and data["product"].get("featuredImage"):
            return data["product"]["featuredImage"]["url"]
        return None

    def get_product_metafield(self, product_id: str, namespace: str, key: str) -> Optional[str]:
        """
        Get a specific metafield value for a product.

        Args:
            product_id: Shopify product ID (numeric, not GID)
            namespace: Metafield namespace (e.g., 'custom')
            key: Metafield key (e.g., 'estimated_delivery_date')

        Returns:
            Metafield value or None if not found
        """
        query = """
        query getProductMetafield($id: ID!, $namespace: String!, $key: String!) {
            product(id: $id) {
                metafield(namespace: $namespace, key: $key) {
                    value
                }
            }
        }
        """

        # Convert numeric ID to GID format
        gid = f"gid://shopify/Product/{product_id}"

        variables = {
            "id": gid,
            "namespace": namespace,
            "key": key
        }

        data = self._graphql_request(query, variables)
        if data and data.get("product") and data["product"].get("metafield"):
            return data["product"]["metafield"]["value"]
        return None

    def get_products_metafields(self, product_ids: list, namespace: str, key: str) -> dict:
        """
        Get a specific metafield value for multiple products in a single request.

        Args:
            product_ids: List of Shopify product IDs (numeric, not GIDs)
            namespace: Metafield namespace (e.g., 'custom')
            key: Metafield key (e.g., 'estimated_delivery_date')

        Returns:
            Dict mapping product_id to metafield value (only includes products that have the metafield)
        """
        if not product_ids:
            return {}

        # Remove duplicates and limit to 250 (Shopify's max for bulk queries)
        unique_ids = list(set(product_ids))[:250]

        # Build the query with aliases for each product
        query_parts = []
        for i, pid in enumerate(unique_ids):
            gid = f"gid://shopify/Product/{pid}"
            query_parts.append(f'''
                product_{i}: product(id: "{gid}") {{
                    id
                    metafield(namespace: "{namespace}", key: "{key}") {{
                        value
                    }}
                }}
            ''')

        query = "query { " + " ".join(query_parts) + " }"

        data = self._graphql_request(query)
        if not data:
            return {}

        result = {}
        for i, pid in enumerate(unique_ids):
            product_data = data.get(f"product_{i}")
            if product_data and product_data.get("metafield"):
                result[str(pid)] = product_data["metafield"]["value"]

        return result

    METAFIELD_CHUNK_SIZE = 250

    def get_products_metafields_bulk(self, product_ids: list, namespace: str,
                                     keys: list) -> tuple:
        """
        Several metafields for many products, chunked.

        Exists because get_products_metafields silently truncates at 250
        products (one query, Shopify's alias budget) — an orders screen
        pooling ids across orders AND drafts can exceed that, and a
        truncated fetch is indistinguishable from "no metafield", which the
        state derivation reads as "in warehouse". Chunking keeps every id;
        a chunk whose GraphQL call fails (after one retry) lands its ids in
        `unresolved_ids` so the caller can say "unknown" instead of lying.

        Returns (values, unresolved_ids):
            values: {product_id_str: {key: value}} — a key is present only
                when the product has that metafield.
            unresolved_ids: set of product_id_strs whose chunk failed twice.
        """
        values = {}
        unresolved_ids = set()
        if not product_ids:
            return values, unresolved_ids

        # Keys double as GraphQL aliases (metafield keys are identifier-shaped:
        # estimated_delivery_date, app_title). Sorted ids keep chunks
        # deterministic, which the tests rely on.
        unique_ids = sorted({str(pid) for pid in product_ids})
        for start in range(0, len(unique_ids), self.METAFIELD_CHUNK_SIZE):
            chunk = unique_ids[start:start + self.METAFIELD_CHUNK_SIZE]

            query_parts = []
            for i, pid in enumerate(chunk):
                gid = f"gid://shopify/Product/{pid}"
                metafield_parts = " ".join(
                    f'{key}: metafield(namespace: "{namespace}", '
                    f'key: "{key}") {{ value }}'
                    for key in keys
                )
                query_parts.append(
                    f'product_{i}: product(id: "{gid}") {{ id {metafield_parts} }}'
                )
            query = "query { " + " ".join(query_parts) + " }"

            data = self._graphql_request(query)
            if data is None:
                # One retry: a single throttle/blip must not blank a whole
                # chunk of the orders screen.
                data = self._graphql_request(query)
            if data is None:
                logger.error(
                    f"Metafield chunk of {len(chunk)} products failed twice; "
                    f"marking them unresolved"
                )
                unresolved_ids.update(chunk)
                continue

            for i, pid in enumerate(chunk):
                product_data = data.get(f"product_{i}")
                if not product_data:
                    continue
                product_values = {}
                for key in keys:
                    metafield = product_data.get(key)
                    if metafield and metafield.get("value") is not None:
                        product_values[key] = metafield["value"]
                if product_values:
                    values[pid] = product_values

        return values, unresolved_ids

    # ============ Customer Metafields (warehouse queue/priority) ============

    def get_customer_pickup_state(self, customer_id) -> Optional[dict]:
        """
        Read the warehouse queue metafields (`custom.queue` /
        `custom.priority`) plus the pickup snapshot (`custom.pickup_prior`,
        JSON) from a customer in one query. Shopify is the source of truth
        for all three (hob reads them from Shopify too); the pickup RSVP
        sync reads them here before deciding what to write.

        Args:
            customer_id: Shopify customer ID (numeric, not GID)

        Returns:
            {'queue': str|None, 'priority': int|None, 'pickup_prior':
            dict|None, 'pickup_date': str|None ('YYYY-MM-DD')} — each None
            when the metafield is absent (a non-integer priority or
            unparseable pickup_prior also yields None for that key).
            Returns None when the request fails OR the customer does not
            exist on Shopify; callers cannot distinguish the two and
            should treat None as "no answer", never as "no metafields".
        """
        query = """
        query getCustomerPickupState($id: ID!) {
            customer(id: $id) {
                queue: metafield(namespace: "custom", key: "queue") { value }
                priority: metafield(namespace: "custom", key: "priority") { value }
                pickupPrior: metafield(namespace: "custom", key: "pickup_prior") { value }
                pickupDate: metafield(namespace: "custom", key: "pickup_date") { value }
            }
        }
        """
        variables = {"id": f"gid://shopify/Customer/{customer_id}"}

        data = self._graphql_request(query, variables)
        if not data:
            return None
        customer = data.get("customer")
        if not customer:
            # Deleted or unknown customer id.
            return None

        queue = (customer.get("queue") or {}).get("value")
        raw_priority = (customer.get("priority") or {}).get("value")
        try:
            priority = int(raw_priority)
        except (TypeError, ValueError):
            priority = None

        raw_prior = (customer.get("pickupPrior") or {}).get("value")
        pickup_prior = None
        if raw_prior:
            try:
                parsed = json.loads(raw_prior)
                if isinstance(parsed, dict):
                    pickup_prior = parsed
                else:
                    logger.warning(
                        f"pickup_prior on customer {customer_id} is not an "
                        f"object: {raw_prior[:100]}"
                    )
            except ValueError:
                logger.warning(
                    f"Unparseable pickup_prior on customer {customer_id}: "
                    f"{raw_prior[:100]}"
                )
        pickup_date = (customer.get("pickupDate") or {}).get("value")
        return {
            "queue": queue,
            "priority": priority,
            "pickup_prior": pickup_prior,
            "pickup_date": pickup_date,
        }

    def set_customer_metafield(
        self, customer_id, key: str, value: str, mf_type: str
    ) -> Optional[dict]:
        """
        Set one `custom.*` metafield on a customer via metafieldsSet.

        Args:
            customer_id: Shopify customer ID (numeric, not GID)
            key: Metafield key (e.g., 'queue')
            value: Metafield value as a string (number_integer values are
                strings too, e.g. '80')
            mf_type: Shopify metafield type (e.g., 'single_line_text_field',
                'number_integer')

        Returns:
            The written metafield dict ({'id', 'value'}) on success, or None
            on any GraphQL error or userError.
        """
        mutation = """
        mutation setCustomerMetafield($metafields: [MetafieldsSetInput!]!) {
            metafieldsSet(metafields: $metafields) {
                metafields { id value }
                userErrors { field message }
            }
        }
        """
        variables = {
            "metafields": [{
                "ownerId": f"gid://shopify/Customer/{customer_id}",
                "namespace": "custom",
                "key": key,
                "type": mf_type,
                "value": str(value),
            }]
        }

        data = self._graphql_request(mutation, variables)
        if not data:
            return None

        result = data.get("metafieldsSet") or {}
        user_errors = result.get("userErrors") or []
        if user_errors:
            logger.error(
                f"Customer metafield set failed "
                f"(customer {customer_id}, custom.{key}): {user_errors}"
            )
            return None

        metafields = result.get("metafields") or []
        if metafields:
            logger.info(f"Set custom.{key} on customer {customer_id}")
            return metafields[0]
        return None

    def delete_customer_metafield(self, customer_id, key: str) -> bool:
        """
        Delete one `custom.*` metafield from a customer via metafieldsDelete
        (the only delete mutation in this API version — there is no singular
        metafieldDelete). Deleting a metafield that does not exist is fine:
        Shopify reports no userErrors, so this stays idempotent.

        Args:
            customer_id: Shopify customer ID (numeric, not GID)
            key: Metafield key (e.g., 'priority')

        Returns:
            True on success (including "was already absent"), False on any
            GraphQL error or userError.
        """
        mutation = """
        mutation deleteCustomerMetafield($metafields: [MetafieldIdentifierInput!]!) {
            metafieldsDelete(metafields: $metafields) {
                deletedMetafields { ownerId key }
                userErrors { field message }
            }
        }
        """
        variables = {
            "metafields": [{
                "ownerId": f"gid://shopify/Customer/{customer_id}",
                "namespace": "custom",
                "key": key,
            }]
        }

        data = self._graphql_request(mutation, variables)
        if not data:
            return False

        result = data.get("metafieldsDelete") or {}
        user_errors = result.get("userErrors") or []
        if user_errors:
            logger.error(
                f"Customer metafield delete failed "
                f"(customer {customer_id}, custom.{key}): {user_errors}"
            )
            return False

        logger.info(f"Deleted custom.{key} from customer {customer_id}")
        return True

    # ============ Prize fulfillment (livestream raffles & auctions) ============
    #
    # The app creates prize/auction products itself and attaches them to the
    # winner's draft order. Products are created with status UNLISTED and then
    # published to every sales channel: unlisted products never appear in shop
    # listings, search or collections, but their variants stay purchasable via
    # draft orders, order edits and cart permalinks — DRAFT status would break
    # all three. These mutations use input shapes introduced after the
    # service's pinned API version, so every call here passes
    # FULFILLMENT_API_VERSION explicitly.

    FULFILLMENT_API_VERSION = '2026-04'
    LIVESTREAM_PRIZE_TAG = 'livestream-prize'
    _FULFILLMENT_RETRIES = 3

    def _fulfillment_request(self, query: str, variables: dict = None) -> Optional[dict]:
        return self._graphql_request(
            query, variables,
            api_version=self.FULFILLMENT_API_VERSION,
            retries=self._FULFILLMENT_RETRIES,
        )

    @staticmethod
    def _as_gid(value, resource: str) -> str:
        """gid://shopify/<resource>/<id> from a bare numeric id or a GID."""
        value = str(value)
        if value.startswith('gid://'):
            return value
        return f'gid://shopify/{resource}/{value}'

    def _location_gid(self) -> Optional[str]:
        raw = str(getattr(settings, 'SHOPIFY_LOCATION_ID', '') or '').strip()
        if not raw:
            return None
        return self._as_gid(raw, 'Location')

    def _get_publication_ids(self) -> Optional[list]:
        """Publication GIDs of all sales channels, resolved at runtime and
        cached per service instance (never hardcode publication GIDs — they
        differ per store, which makes dev-store testing impossible).
        Returns None when the lookup fails (distinct from a store that
        genuinely has no publications)."""
        cached = getattr(self, '_publication_ids', None)
        if cached is not None:
            return cached
        query = """
        query publications {
            publications(first: 20) {
                edges { node { id name } }
            }
        }
        """
        data = self._fulfillment_request(query)
        if data is None:
            return None
        publications = [
            edge['node']['id']
            for edge in ((data.get('publications') or {}).get('edges') or [])
            if (edge.get('node') or {}).get('id')
        ]
        self._publication_ids = publications
        return publications

    def _find_prize_product(self, title: str) -> Optional[dict]:
        """Exact-title match among livestream-prize-tagged products, so a
        re-run (double-click, retried task) reuses the product instead of
        minting a duplicate. Returns the id dict, {'error': ...} when the
        search itself failed (callers must NOT create on a failed search —
        that is how duplicates happen), or None when there is no match."""
        safe = title.replace('\\', '').replace('"', '')
        query = """
        query findPrizeProduct($query: String!) {
            products(first: 5, query: $query) {
                edges {
                    node {
                        id
                        title
                        tags
                        variants(first: 1) {
                            nodes { id inventoryItem { id } }
                        }
                    }
                }
            }
        }
        """
        data = self._fulfillment_request(query, {"query": f'title:"{safe}"'})
        if data is None:
            return {'error': 'product search failed'}
        for edge in ((data.get('products') or {}).get('edges') or []):
            node = edge.get('node') or {}
            if (node.get('title') or '').strip().lower() != title.strip().lower():
                continue
            if self.LIVESTREAM_PRIZE_TAG not in (node.get('tags') or []):
                continue
            variants = (node.get('variants') or {}).get('nodes') or []
            if not variants:
                continue
            return {
                'product_gid': node['id'],
                'variant_gid': variants[0]['id'],
                'inventory_item_gid': (variants[0].get('inventoryItem') or {}).get('id'),
            }
        return None

    def create_unlisted_product(
        self,
        title: str,
        price,
        quantity: int,
        description: str = None,
        image_url: str = None,
        tags: list = None,
    ) -> Optional[dict]:
        """
        Create (or reuse) an UNLISTED prize product, fully configured:
        variant priced/taxable/tracked, inventory set absolutely at the
        configured location, published to every sales channel.

        Idempotent by exact title: an existing livestream-prize-tagged
        product with this title is reused and RE-configured (price,
        inventory, publish are all absolute/idempotent writes), so a retry
        after a half-failed earlier run self-heals instead of duplicating.
        The image is only attached on a fresh create — productCreateMedia is
        the one non-idempotent step and a duplicate image is worse than a
        missing one.

        Without SHOPIFY_LOCATION_ID the variant is left untracked and the
        inventory step is skipped (an untracked variant stays purchasable).

        Returns {'product_gid', 'variant_gid', 'inventory_item_gid',
        'reused', 'published'} or None.
        """
        existing = self._find_prize_product(title)
        if existing and existing.get('error'):
            logger.error(f"Prize product search failed for '{title}'; not creating")
            return None

        if existing:
            logger.info(f"Reusing existing prize product for '{title}'")
            ids = existing
            reused = True
        else:
            all_tags = [self.LIVESTREAM_PRIZE_TAG] + [
                t for t in (tags or []) if t and t != self.LIVESTREAM_PRIZE_TAG
            ]
            product_input = {
                "title": title,
                "status": "UNLISTED",
                "tags": all_tags,
            }
            if description:
                product_input["descriptionHtml"] = description

            mutation = """
            mutation createPrizeProduct($product: ProductCreateInput!) {
                productCreate(product: $product) {
                    product {
                        id
                        variants(first: 1) {
                            nodes { id inventoryItem { id } }
                        }
                    }
                    userErrors { field message }
                }
            }
            """
            data = self._fulfillment_request(mutation, {"product": product_input})
            if not data:
                return None
            result = data.get("productCreate") or {}
            user_errors = result.get("userErrors") or []
            if user_errors:
                logger.error(f"Prize product create failed for '{title}': {user_errors}")
                return None
            product = result.get("product") or {}
            variants = (product.get("variants") or {}).get("nodes") or []
            if not product.get("id") or not variants:
                logger.error(f"Prize product create returned no product/variant for '{title}'")
                return None
            ids = {
                'product_gid': product['id'],
                'variant_gid': variants[0]['id'],
                'inventory_item_gid': (variants[0].get('inventoryItem') or {}).get('id'),
            }
            reused = False
            logger.info(f"Created prize product '{title}' ({ids['product_gid']})")

        configured = self._configure_prize_product(ids, price, quantity)
        if configured is None:
            # Price/tracking is what makes the product correct; the orphan
            # (if freshly created) is reused and re-configured on retry.
            return None

        if not reused and image_url:
            self._attach_product_image(ids['product_gid'], image_url)

        return {**ids, 'reused': reused, 'published': configured['published']}

    def _configure_prize_product(self, ids: dict, price, quantity: int) -> Optional[dict]:
        """Variant update + absolute inventory set + publish. All three are
        idempotent, so this runs on fresh creates AND on reuse. Returns
        {'published': bool} on success (publish/inventory failures are
        logged but non-fatal — a retry heals them), None when the variant
        update failed (a prize product without its price is wrong)."""
        location_gid = self._location_gid()
        tracked = location_gid is not None

        mutation = """
        mutation updatePrizeVariant($productId: ID!, $variants: [ProductVariantsBulkInput!]!) {
            productVariantsBulkUpdate(productId: $productId, variants: $variants) {
                productVariants { id inventoryItem { id } }
                userErrors { field message }
            }
        }
        """
        variables = {
            "productId": ids['product_gid'],
            "variants": [{
                "id": ids['variant_gid'],
                "price": str(price),
                "taxable": True,
                "inventoryItem": {"tracked": tracked},
            }],
        }
        data = self._fulfillment_request(mutation, variables)
        if not data:
            return None
        result = data.get("productVariantsBulkUpdate") or {}
        if result.get("userErrors"):
            logger.error(
                f"Prize variant update failed ({ids['variant_gid']}): "
                f"{result['userErrors']}"
            )
            return None
        updated = result.get("productVariants") or []
        if updated and (updated[0].get("inventoryItem") or {}).get("id"):
            ids['inventory_item_gid'] = updated[0]['inventoryItem']['id']

        if tracked:
            if not self._set_inventory_absolute(
                ids['inventory_item_gid'], location_gid, quantity
            ):
                logger.error(
                    f"Prize inventory set failed for {ids['product_gid']} "
                    f"(continuing; retry will re-set it)"
                )
        else:
            logger.warning(
                "SHOPIFY_LOCATION_ID not configured — prize product left "
                "untracked, no inventory set"
            )

        published = self._publish_to_all_channels(ids['product_gid'])
        return {'published': published}

    def _set_inventory_absolute(self, inventory_item_gid: str,
                                location_gid: str, quantity: int) -> bool:
        """Absolute available-quantity set. @idempotent + a uuid key are
        required on this mutation from API 2026-04; omitting
        changeFromQuantity bypasses the compare-and-swap (we always own
        these products, nobody else writes their stock)."""
        mutation = """
        mutation setPrizeInventory($input: InventorySetQuantitiesInput!, $idempotencyKey: String!) {
            inventorySetQuantities(input: $input) @idempotent(key: $idempotencyKey) {
                inventoryAdjustmentGroup { reason }
                userErrors { field message }
            }
        }
        """
        variables = {
            "input": {
                "reason": "correction",
                "name": "available",
                "quantities": [{
                    "inventoryItemId": inventory_item_gid,
                    "locationId": location_gid,
                    "quantity": int(quantity),
                }],
            },
            "idempotencyKey": str(uuid.uuid4()),
        }
        data = self._fulfillment_request(mutation, variables)
        if not data:
            return False
        result = data.get("inventorySetQuantities") or {}
        if result.get("userErrors"):
            logger.error(f"inventorySetQuantities userErrors: {result['userErrors']}")
            return False
        return True

    def _publish_to_all_channels(self, product_gid: str) -> bool:
        """publishablePublish to every publication. Publishing an already-
        published product is a no-op, so this is safe to re-run."""
        publications = self._get_publication_ids()
        if publications is None:
            logger.error("Could not resolve publications; prize product not published")
            return False
        if not publications:
            logger.warning("Store reports no publications; nothing to publish to")
            return False
        mutation = """
        mutation publishPrizeProduct($id: ID!, $input: [PublicationInput!]!) {
            publishablePublish(id: $id, input: $input) {
                userErrors { field message }
            }
        }
        """
        variables = {
            "id": product_gid,
            "input": [{"publicationId": pid} for pid in publications],
        }
        data = self._fulfillment_request(mutation, variables)
        if not data:
            return False
        result = data.get("publishablePublish") or {}
        if result.get("userErrors"):
            logger.error(f"publishablePublish userErrors: {result['userErrors']}")
            return False
        logger.info(f"Published {product_gid} to {len(publications)} channels")
        return True

    def _attach_product_image(self, product_gid: str, image_url: str) -> bool:
        """URL-sourced media attach. Best effort: a prize without its photo
        is still fulfillable, so failures are logged and swallowed. NOTE:
        productCreateMedia checks mediaUserErrors, not userErrors."""
        mutation = """
        mutation attachPrizeImage($productId: ID!, $media: [CreateMediaInput!]!) {
            productCreateMedia(productId: $productId, media: $media) {
                media { alt }
                mediaUserErrors { field message }
            }
        }
        """
        variables = {
            "productId": product_gid,
            "media": [{"originalSource": image_url, "mediaContentType": "IMAGE"}],
        }
        data = self._fulfillment_request(mutation, variables)
        if not data:
            return False
        result = data.get("productCreateMedia") or {}
        if result.get("mediaUserErrors"):
            logger.error(f"productCreateMedia errors: {result['mediaUserErrors']}")
            return False
        return True

    def get_customer_draft_orders(self, customer_id) -> list:
        """
        All OPEN / INVOICE_SENT draft orders of a customer, newest first,
        shaped for the app's orders screen.

        Deliberately separate from find_open_draft_order below: that method
        is load-bearing for the livestream prize-attach router (it must
        distinguish "no draft" from "lookup failed" and only needs variant
        ids), while this one is read-only display. Here a failure returns []
        — the orders screen degrades to orders-only rather than erroring.

        Custom lines (no variant) are KEPT with product None: the rendered
        lines must sum to the draft's total, and a hand-added discount line
        is part of what the customer owes.
        """
        query = """
        query customerDrafts($query: String!) {
            draftOrders(first: 25, query: $query, reverse: true) {
                edges {
                    node {
                        id
                        name
                        status
                        createdAt
                        invoiceUrl
                        totalPriceSet { shopMoney { amount currencyCode } }
                        lineItems(first: 100) {
                            edges {
                                node {
                                    title
                                    quantity
                                    originalUnitPriceSet { shopMoney { amount } }
                                    variant { title product { id } }
                                }
                            }
                        }
                    }
                }
            }
        }
        """
        numeric_id = str(customer_id).rsplit('/', 1)[-1]
        data = self._fulfillment_request(query, {"query": f"customer_id:{numeric_id}"})
        if data is None:
            logger.error(f"Draft order list failed for customer {customer_id}")
            return []

        drafts = []
        for edge in ((data.get('draftOrders') or {}).get('edges') or []):
            node = edge.get('node') or {}
            if node.get('status') not in ('OPEN', 'INVOICE_SENT'):
                continue

            line_items = []
            for li_edge in ((node.get('lineItems') or {}).get('edges') or []):
                li = li_edge.get('node') or {}
                variant = li.get('variant') or {}
                product = variant.get('product') or {}
                product_gid = product.get('id')
                price = ((li.get('originalUnitPriceSet') or {})
                         .get('shopMoney') or {}).get('amount')
                line_items.append({
                    'title': li.get('title'),
                    'variant_title': variant.get('title'),
                    'quantity': li.get('quantity') or 0,
                    'price': price,
                    'product_id': (
                        product_gid.rsplit('/', 1)[-1] if product_gid else None
                    ),
                })

            money = ((node.get('totalPriceSet') or {}).get('shopMoney') or {})
            drafts.append({
                # gid -> numeric string, matching how hob references drafts.
                'id': str(node.get('id', '')).rsplit('/', 1)[-1],
                'name': node.get('name'),
                'status': node.get('status'),
                'created_at': node.get('createdAt'),
                'invoice_url': node.get('invoiceUrl'),
                'total_price': money.get('amount'),
                'currency': money.get('currencyCode'),
                'line_items': line_items,
            })
        return drafts

    def find_open_draft_order(self, customer_id) -> Optional[dict]:
        """
        The customer's newest OPEN or INVOICE_SENT draft order, or None when
        they have none. Returns {'error': ...} when the lookup itself failed
        — the attach router must abort then, NOT create a fresh draft (that
        is how a flaky connection turns into duplicate drafts).

        Line items with no variant (custom lines) are omitted from
        line_items but preserved by add_to_draft_order's merge.
        """
        query = """
        query openDrafts($query: String!) {
            draftOrders(first: 10, query: $query, reverse: true) {
                edges {
                    node {
                        id
                        status
                        invoiceUrl
                        lineItems(first: 100) {
                            edges {
                                node {
                                    quantity
                                    variant { id }
                                }
                            }
                        }
                    }
                }
            }
        }
        """
        numeric_id = str(customer_id).rsplit('/', 1)[-1]
        data = self._fulfillment_request(query, {"query": f"customer_id:{numeric_id}"})
        if data is None:
            return {'error': 'draft order lookup failed'}
        for edge in ((data.get('draftOrders') or {}).get('edges') or []):
            node = edge.get('node') or {}
            if node.get('status') not in ('OPEN', 'INVOICE_SENT'):
                continue
            line_items = []
            for li_edge in ((node.get('lineItems') or {}).get('edges') or []):
                li = li_edge.get('node') or {}
                variant = li.get('variant') or {}
                if variant.get('id'):
                    line_items.append({
                        'variant_gid': variant['id'],
                        'quantity': li.get('quantity') or 0,
                    })
            return {
                'draft_gid': node['id'],
                'status': node['status'],
                'invoice_url': node.get('invoiceUrl'),
                'line_items': line_items,
            }
        return None

    def create_draft_order(self, customer_id, line_items: list,
                           note: str = None, tags: list = None) -> Optional[dict]:
        """
        draftOrderCreate for a customer. line_items: [{'variant_gid',
        'quantity'}]. Line prices come from the variant itself — prize
        products are created AT the winner's price (free prize = €0 product,
        auction win = the winning bid), so no appliedDiscount juggling here.

        Returns {'draft_gid', 'invoice_url'} or None. Creating the draft
        sends nothing to the customer; send_draft_invoice does that.
        """
        mutation = """
        mutation createPrizeDraft($input: DraftOrderInput!) {
            draftOrderCreate(input: $input) {
                draftOrder { id invoiceUrl status }
                userErrors { field message }
            }
        }
        """
        draft_input = {
            "customerId": self._as_gid(customer_id, 'Customer'),
            "lineItems": [
                {"variantId": li['variant_gid'], "quantity": int(li['quantity'])}
                for li in line_items
            ],
            "allowDiscountCodesInCheckout": True,
        }
        if note:
            draft_input["note"] = note
        if tags:
            draft_input["tags"] = tags

        data = self._fulfillment_request(mutation, {"input": draft_input})
        if not data:
            return None
        result = data.get("draftOrderCreate") or {}
        if result.get("userErrors"):
            logger.error(f"draftOrderCreate failed: {result['userErrors']}")
            return None
        draft = result.get("draftOrder") or {}
        if not draft.get("id"):
            return None
        logger.info(f"Created draft order {draft['id']} for customer {customer_id}")
        return {'draft_gid': draft['id'], 'invoice_url': draft.get('invoiceUrl')}

    def add_to_draft_order(self, draft_gid: str, variant_gid: str,
                           quantity: int = 1) -> Optional[dict]:
        """
        Add a variant to an existing draft order.

        draftOrderUpdate REPLACES the whole line-item list, so this reads
        the current lines first and writes back the merge: the variant's
        quantity is bumped when it is already on the draft, custom lines
        (no variant) are carried over by title/price so they survive the
        replacement. Returns {'draft_gid'} or None.
        """
        query = """
        query draftLines($id: ID!) {
            node(id: $id) {
                ... on DraftOrder {
                    id
                    status
                    lineItems(first: 100) {
                        edges {
                            node {
                                quantity
                                title
                                originalUnitPriceSet { shopMoney { amount } }
                                variant { id }
                            }
                        }
                    }
                }
            }
        }
        """
        data = self._fulfillment_request(query, {"id": draft_gid})
        if not data or not data.get('node'):
            logger.error(f"Could not read draft order {draft_gid}")
            return None

        merged = []
        found = False
        for li_edge in ((data['node'].get('lineItems') or {}).get('edges') or []):
            li = li_edge.get('node') or {}
            variant = li.get('variant') or {}
            if variant.get('id'):
                qty = li.get('quantity') or 0
                if variant['id'] == variant_gid:
                    qty += quantity
                    found = True
                merged.append({"variantId": variant['id'], "quantity": qty})
            else:
                # Custom line: must be re-sent or the update drops it.
                amount = ((li.get('originalUnitPriceSet') or {})
                          .get('shopMoney') or {}).get('amount') or '0'
                merged.append({
                    "title": li.get('title') or 'Custom item',
                    "originalUnitPrice": str(amount),
                    "quantity": li.get('quantity') or 1,
                })
        if not found:
            merged.append({"variantId": variant_gid, "quantity": int(quantity)})

        mutation = """
        mutation updatePrizeDraft($id: ID!, $input: DraftOrderInput!) {
            draftOrderUpdate(id: $id, input: $input) {
                draftOrder { id invoiceUrl }
                userErrors { field message }
            }
        }
        """
        data = self._fulfillment_request(
            mutation, {"id": draft_gid, "input": {"lineItems": merged}}
        )
        if not data:
            return None
        result = data.get("draftOrderUpdate") or {}
        if result.get("userErrors"):
            logger.error(f"draftOrderUpdate failed for {draft_gid}: {result['userErrors']}")
            return None
        draft = result.get("draftOrder") or {}
        logger.info(f"Added {variant_gid} x{quantity} to draft {draft_gid}")
        return {'draft_gid': draft.get('id') or draft_gid,
                'invoice_url': draft.get('invoiceUrl')}

    def edit_order_add_variant(self, order_gid: str, variant_gid: str,
                               quantity: int = 1) -> dict:
        """
        Add a variant to an already-placed (paid) order via the Order
        Editing API: orderEditBegin -> add/set quantity -> orderEditCommit
        with notifyCustomer false.

        When the variant is already a line on the order its quantity is
        bumped (orderEditSetQuantity) instead of adding a duplicate line.
        Every step checks transport errors and userErrors; a mid-flow
        failure returns {'error', 'calculated_order_gid'} — the uncommitted
        calculated order is harmless but its id is logged for debugging.
        Success: {'order_gid', 'action': 'added'|'quantity_set'}.
        """
        begin = """
        mutation beginEdit($id: ID!) {
            orderEditBegin(id: $id) {
                calculatedOrder {
                    id
                    lineItems(first: 100) {
                        edges {
                            node {
                                id
                                quantity
                                variant { id }
                            }
                        }
                    }
                }
                userErrors { field message }
            }
        }
        """
        data = self._fulfillment_request(begin, {"id": self._as_gid(order_gid, 'Order')})
        result = (data or {}).get("orderEditBegin") or {}
        if not data or result.get("userErrors") or not result.get("calculatedOrder"):
            logger.error(
                f"orderEditBegin failed for {order_gid}: "
                f"{result.get('userErrors') if data else 'request failed'}"
            )
            return {'error': 'orderEditBegin failed'}
        calculated = result["calculatedOrder"]
        calc_gid = calculated["id"]

        existing = None
        for li_edge in ((calculated.get('lineItems') or {}).get('edges') or []):
            li = li_edge.get('node') or {}
            if (li.get('variant') or {}).get('id') == variant_gid:
                existing = li
                break

        if existing:
            action = 'quantity_set'
            mutation = """
            mutation setQty($id: ID!, $lineItemId: ID!, $quantity: Int!) {
                orderEditSetQuantity(id: $id, lineItemId: $lineItemId, quantity: $quantity) {
                    calculatedOrder { id }
                    userErrors { field message }
                }
            }
            """
            variables = {
                "id": calc_gid,
                "lineItemId": existing['id'],
                "quantity": (existing.get('quantity') or 0) + int(quantity),
            }
            key = "orderEditSetQuantity"
        else:
            action = 'added'
            mutation = """
            mutation addVariant($id: ID!, $variantId: ID!, $quantity: Int!) {
                orderEditAddVariant(id: $id, variantId: $variantId, quantity: $quantity) {
                    calculatedOrder { id }
                    userErrors { field message }
                }
            }
            """
            variables = {"id": calc_gid, "variantId": variant_gid,
                         "quantity": int(quantity)}
            key = "orderEditAddVariant"

        data = self._fulfillment_request(mutation, variables)
        step = (data or {}).get(key) or {}
        if not data or step.get("userErrors"):
            logger.error(
                f"{key} failed (calculated order {calc_gid}): "
                f"{step.get('userErrors') if data else 'request failed'}"
            )
            return {'error': f'{key} failed', 'calculated_order_gid': calc_gid}

        commit = """
        mutation commitEdit($id: ID!) {
            orderEditCommit(id: $id, notifyCustomer: false) {
                order { id }
                userErrors { field message }
            }
        }
        """
        data = self._fulfillment_request(commit, {"id": calc_gid})
        result = (data or {}).get("orderEditCommit") or {}
        if not data or result.get("userErrors") or not result.get("order"):
            logger.error(
                f"orderEditCommit failed (calculated order {calc_gid}): "
                f"{result.get('userErrors') if data else 'request failed'}"
            )
            return {'error': 'orderEditCommit failed', 'calculated_order_gid': calc_gid}

        order = result["order"]
        logger.info(f"Order edit committed: {variant_gid} x{quantity} on {order['id']}")
        return {'order_gid': order['id'], 'action': action}

    def send_draft_invoice(self, draft_gid: str, custom_message: str = None) -> Optional[dict]:
        """draftOrderInvoiceSend — emails the customer the pay link for
        their draft (how auction winners pay). Returns {'draft_gid',
        'invoice_url'} or None."""
        mutation = """
        mutation sendPrizeInvoice($id: ID!, $email: EmailInput) {
            draftOrderInvoiceSend(id: $id, email: $email) {
                draftOrder { id invoiceUrl }
                userErrors { field message }
            }
        }
        """
        variables = {"id": draft_gid}
        if custom_message:
            variables["email"] = {"customMessage": custom_message}

        data = self._fulfillment_request(mutation, variables)
        if not data:
            return None
        result = data.get("draftOrderInvoiceSend") or {}
        if result.get("userErrors"):
            logger.error(f"draftOrderInvoiceSend failed for {draft_gid}: "
                         f"{result['userErrors']}")
            return None
        draft = result.get("draftOrder") or {}
        logger.info(f"Sent invoice for draft {draft_gid}")
        return {'draft_gid': draft.get('id') or draft_gid,
                'invoice_url': draft.get('invoiceUrl')}

    def get_draft_order_payment_state(self, draft_gid: str) -> Optional[dict]:
        """
        Payment state of a prize draft order: the draft's status plus the
        real order it converted into (Shopify links it as `order` once the
        customer completes checkout). Same signal hob's draft-order payment
        sync reads, so both systems agree on paid/unpaid.

        Returns None when the REQUEST failed (caller must skip, not
        conclude anything), {'found': False} when the draft no longer
        exists (deleted in Shopify admin), or:
        {'found': True, 'status': 'OPEN'|'INVOICE_SENT'|'COMPLETED',
         'order': None | {'order_gid', 'name', 'financial_status',
                          'created_at'}}
        """
        query = """
        query draftPaymentState($id: ID!) {
            node(id: $id) {
                ... on DraftOrder {
                    id
                    status
                    order { id name displayFinancialStatus createdAt }
                }
            }
        }
        """
        data = self._fulfillment_request(query, {"id": draft_gid})
        if data is None:
            return None
        node = data.get('node') or {}
        if not node.get('id'):
            return {'found': False}
        order = node.get('order') or None
        if order:
            order = {
                'order_gid': order.get('id') or '',
                'name': order.get('name') or '',
                'financial_status': order.get('displayFinancialStatus') or '',
                'created_at': order.get('createdAt'),
            }
        return {'found': True, 'status': node.get('status'), 'order': order}

    def attach_variant_to_customer(self, customer_id, variant_gid: str,
                                   quantity: int = 1, tags: list = None) -> dict:
        """
        Router: put a prize variant on the customer's open draft order, or
        create a new draft when they have none. (Editing already-PAID orders
        stays a separate, explicit edit_order_add_variant call — silently
        growing a paid order is never the default.)

        `tags` are applied only when a NEW draft is created (merging into an
        existing draft keeps whatever tags it has — it is not ours alone).

        Returns {'action': 'draft_updated'|'draft_created', 'draft_gid',
        'invoice_url'} or {'error': ...}. Aborts when the draft lookup
        failed rather than risking a duplicate draft.
        """
        found = self.find_open_draft_order(customer_id)
        if found and found.get('error'):
            return {'error': found['error']}

        if found:
            updated = self.add_to_draft_order(found['draft_gid'], variant_gid, quantity)
            if not updated:
                return {'error': 'failed to update draft order'}
            return {
                'action': 'draft_updated',
                'draft_gid': updated['draft_gid'],
                'invoice_url': updated.get('invoice_url') or found.get('invoice_url'),
            }

        created = self.create_draft_order(
            customer_id,
            [{'variant_gid': variant_gid, 'quantity': quantity}],
            tags=tags,
        )
        if not created:
            return {'error': 'failed to create draft order'}
        return {
            'action': 'draft_created',
            'draft_gid': created['draft_gid'],
            'invoice_url': created.get('invoice_url'),
        }
