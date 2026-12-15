import { apiFetch } from './client';
import { SwipeCard, SwipeVerdict } from './swipe';

/**
 * Bierhoppen — the public GUEST funnel (`/bierhoppen` for a visitor with no
 * account). A short-lived `token` identifies the anonymous session; it
 * travels in every follow-up request instead of a JWT (there is none).
 *
 * Response shapes below mirror the FROZEN backend contract under
 * `/api/recommendations/guest/` — do not rename fields.
 */

/** Today's guest deck. `enabled: false` means the kill switch is on. */
export interface GuestDeck {
  enabled: true;
  token: string;
  deck_size: number;
  /**
   * Guest cards: `is_favorite` always false (guests have no favorites).
   * `cart_url` is a real additive cart link (`…/cart/add?…source=web-
   * bierhoppen`) when the backend can resolve one, but may still be null —
   * an older cached session, or a product that left the catalog — so every
   * caller must guard for it (the action rail's `canOrder: !!cart_url`
   * already does).
   */
  cards: SwipeCard[];
}

export interface GuestDeckDisabled {
  enabled: false;
}

export type GuestDeckResponse = GuestDeck | GuestDeckDisabled;

/** Narrowing helper, same idiom as `isDeckEnabled` in `api/swipe`. */
export function isGuestDeckEnabled(deck: GuestDeckResponse): deck is GuestDeck {
  return deck.enabled === true;
}

export interface GuestSwipeResult {
  recorded: boolean;
  remaining: number;
  completed: boolean;
}

/** One beer in a built pack. */
export interface GuestPackBeer {
  product_id: string;
  variant_id: string;
  title: string;
  vendor: string;
  style: string;
  /** Decimal string, e.g. "6.50" — same convention as `SwipeCard.price`. */
  price: string | null;
  image_url: string;
  untappd_rating: number | null;
  abv: number | null;
  /** Why the recommender picked this beer — used to re-lock it on an edit. */
  role: 'safe' | 'adjacent' | 'wildcard';
}

export interface GuestPackResult {
  beers: GuestPackBeer[];
  pack_value: number;
  within_budget: boolean;
  budget: number;
  /** Null in the edge case where no recommended beer carries a variant id. */
  cart_url: string | null;
}

/** `error` codes the pack endpoint can return in a 400/503 body. */
export type GuestPackErrorCode =
  | 'not_enough_swipes'
  | 'not_enough_beers'
  | 'recommender_unavailable'
  | 'invalid_request';

/** One beer to keep fixed in the pack across a rebuild (swap/remove/re-spin). */
export interface GuestPackLockedBeer {
  product_id: string;
  role: GuestPackBeer['role'];
}

export interface GuestPackOptions {
  /** Beers to keep exactly as-is; count must be ≤ the requested `count`. */
  locked?: GuestPackLockedBeer[];
  /** Product ids to never recommend again this session (max 200). */
  exclude?: string[];
}

export interface GuestClaimResult {
  claimed: true;
  swipes_imported: number;
}

/** `enabled: true` result of `more/` — new cards only, appended client-side. */
export interface GuestMoreCardsResult {
  enabled: true;
  cards: SwipeCard[];
  deck_size: number;
}

export type GuestMoreCardsResponse = GuestMoreCardsResult | GuestDeckDisabled;

/** Narrowing helper, same idiom as `isGuestDeckEnabled`. */
export function isGuestMoreCardsEnabled(
  response: GuestMoreCardsResponse
): response is GuestMoreCardsResult {
  return response.enabled === true;
}

/** `error` codes the `more/` endpoint can return in a 400 body. */
export type GuestMoreCardsErrorCode = 'deck_limit' | 'unknown_token' | 'session_claimed';

/**
 * Start (or restart) a guest session. `campaign` is an optional attribution
 * tag for a future flyer/QR link; omit it for the plain `/bierhoppen` entry.
 */
export async function startGuestSession(campaign?: string): Promise<GuestDeckResponse> {
  return apiFetch<GuestDeckResponse>('/recommendations/guest/start/', {
    method: 'POST',
    body: JSON.stringify(campaign ? { campaign } : {}),
  });
}

/** Record one verdict. Safe to re-post the same card for the same token. */
export async function recordGuestSwipe(
  token: string,
  productId: string,
  verdict: SwipeVerdict
): Promise<GuestSwipeResult> {
  return apiFetch<GuestSwipeResult>('/recommendations/guest/swipe/', {
    method: 'POST',
    body: JSON.stringify({ token, product_id: productId, verdict }),
  });
}

/**
 * Build a pack from the session's recorded swipes. Throws `ApiError` with
 * `body.error` set to a `GuestPackErrorCode` on 400 (not enough swipes/beers
 * for the budget, or an invalid `locked`/`exclude` payload) or 503
 * (recommender temporarily unavailable).
 *
 * `opts.locked`/`opts.exclude` drive the result-stage editor (swap one beer,
 * remove one, or re-spin the whole pack) — omit both for the initial build.
 */
export async function buildGuestPack(
  token: string,
  count: number,
  budget: number,
  opts?: GuestPackOptions
): Promise<GuestPackResult> {
  return apiFetch<GuestPackResult>('/recommendations/guest/pack/', {
    method: 'POST',
    body: JSON.stringify({
      token,
      count,
      budget,
      ...(opts?.locked ? { locked: opts.locked } : {}),
      ...(opts?.exclude ? { exclude: opts.exclude } : {}),
    }),
  });
}

/**
 * Import a guest session's swipes into the now-authenticated member's taste
 * profile. Requires a JWT (sent automatically by `apiFetch` once logged in).
 */
export async function claimGuestSession(token: string): Promise<GuestClaimResult> {
  return apiFetch<GuestClaimResult>('/recommendations/guest/claim/', {
    method: 'POST',
    body: JSON.stringify({ token }),
  });
}

/**
 * Deal another batch of cards onto an exhausted (or nearly-exhausted) deck.
 * Resolves `enabled: false` on the kill switch; throws `ApiError` with
 * `body.error` set to a `GuestMoreCardsErrorCode` on 400 (deck at its 60-card
 * cap, or an unknown/claimed token).
 */
export async function dealMoreCards(token: string): Promise<GuestMoreCardsResponse> {
  return apiFetch<GuestMoreCardsResponse>('/recommendations/guest/more/', {
    method: 'POST',
    body: JSON.stringify({ token }),
  });
}

/**
 * Fire-and-forget analytics ping for "visitor tapped the order button".
 * Best-effort by design: swallows every failure (including a 404 if this
 * endpoint hasn't deployed yet) rather than ever surfacing to the visitor.
 */
export async function markCartOpened(token: string): Promise<void> {
  try {
    await apiFetch('/recommendations/guest/cart-open/', {
      method: 'POST',
      body: JSON.stringify({ token }),
    });
  } catch (err) {
    console.log('[Guest] cart-open ping failed (ignored):', err);
  }
}
