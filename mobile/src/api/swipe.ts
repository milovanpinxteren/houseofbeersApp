import { apiFetch } from './client';

/**
 * Bierhoppen — the daily beer swipe deck.
 *
 * The member gets a fresh, server-generated stack of beers each day and
 * swipes like / dislike / skip. Likes are stored and browsable on the liked
 * page; nothing here awards points (v1 keeps the swipe data honest).
 *
 * Response shapes below mirror the frozen backend contract under
 * `/api/recommendations/swipe/` — do not rename fields.
 */

export type SwipeVerdict = 'like' | 'dislike' | 'skip';

/** One beer as served in the deck. Nullable fields are genuinely optional. */
export interface SwipeCard {
  product_id: string;
  variant_id: string;
  title: string;
  vendor: string;
  style: string;
  abv: number | null;
  untappd_rating: number | null;
  untappd_checkins: number | null;
  /** Decimal string, e.g. "6.50". Null on a card rebuilt from a snapshot. */
  price: string | null;
  image_url: string;
  /**
   * 1-5 photo URLs, featured first. Optional/absent on older cached
   * payloads — callers should use `cardImages()` from `BierhoppenCard`
   * (falls back to `[image_url]`) rather than reading this directly.
   */
  image_urls?: string[];
  /** May be an empty string. */
  description: string;
  /**
   * Plain-text bullet items parsed from the description's <ul> (the
   * "Productdetails" block) — the ⓘ overlay renders these as a native
   * list under the prose. Optional on older cached payloads.
   */
  description_items?: string[];
  product_url: string;
  /**
   * Single-beer cart permalink (carries the app-bierhoppen source attribute).
   * Null when the product vanished from the catalog and the card was rebuilt
   * from a stored snapshot — rare, and only for `liked_today` entries, but
   * every cart action must guard for it.
   */
  cart_url: string | null;
  is_favorite: boolean;
  country: string | null;
  volume: string | null;
  /**
   * CLIENT-ONLY marker. Set exclusively by `giftToStackCard` below on the
   * synthetic card the Bierhoppen screen splices into the stack to
   * represent an offered gift — never present on a real card from the
   * backend. Every renderer that needs to tell a gift card from a beer card
   * checks this field.
   */
  _gift?: DeckGift;
}

/**
 * A Bierhoppen deck gift — the FROZEN shape returned both on the deck GET
 * response (`gift`) and `POST /recommendations/swipe/gift/respond/`. See
 * `backend/recommendations/views_swipe.py` `_serialize_gift`. `null` means
 * no gift was offered in today's deck.
 */
export type GiftType = 'points' | 'discount_code' | 'free_product';
export type GiftStatus = 'offered' | 'claimed' | 'declined' | 'depleted';

export interface DeckGiftClaim {
  points_awarded: number | null;
  discount_code: string | null;
  cart_url: string | null;
  expires_at: string | null;
}

export interface DeckGift {
  gift_id: number;
  title: string;
  body: string;
  gift_type: GiftType;
  /** Only set when `gift_type === 'points'`. */
  points: number | null;
  terms_url: string | null;
  /** Where among the remaining cards the gift should sit, 0-based. */
  position: number;
  status: GiftStatus;
  /** Set once `status === 'claimed'`. */
  claim: DeckGiftClaim | null;
}

/**
 * Wrap a gift offer as a `SwipeCard`-shaped stub so it can ride the exact
 * same stack/gesture machinery (drag, fling, verdict flash) as a real beer
 * card. `_gift` is the discriminator every renderer checks; every other
 * field is a harmless placeholder that is never read once `_gift` is set.
 */
export function giftToStackCard(gift: DeckGift): SwipeCard {
  return {
    product_id: `gift-${gift.gift_id}`,
    variant_id: '',
    title: gift.title,
    vendor: '',
    style: '',
    abv: null,
    untappd_rating: null,
    untappd_checkins: null,
    price: null,
    image_url: '',
    image_urls: [],
    description: gift.body,
    description_items: [],
    product_url: '',
    cart_url: null,
    is_favorite: false,
    country: null,
    volume: null,
    _gift: gift,
  };
}

/** Today's deck. `enabled: false` means the kill switch is on. */
export interface SwipeDeck {
  enabled: true;
  /** ISO date of the deck, e.g. '2026-12-15'. */
  date: string;
  deck_size: number;
  swiped_today: number;
  remaining: number;
  completed: boolean;
  /** The cards still to swipe, in deck order. */
  cards: SwipeCard[];
  /** What the member liked today — the recap list. */
  liked_today: SwipeCard[];
  /**
   * Today's gift offer, if any. Optional: absent entirely on older cached
   * deck payloads written before gifts existed — treat as no gift.
   */
  gift?: DeckGift | null;
}

export interface SwipeDeckDisabled {
  enabled: false;
}

export type SwipeDeckResponse = SwipeDeck | SwipeDeckDisabled;

/** Narrowing helper: every caller hides its UI entirely when this is false. */
export function isDeckEnabled(deck: SwipeDeckResponse): deck is SwipeDeck {
  return deck.enabled === true;
}

export interface SwipeResult {
  recorded: boolean;
  remaining: number;
  completed: boolean;
}

/** A stored like. Same fields as a card, minus the description. */
export interface LikedBeer {
  product_id: string;
  variant_id: string;
  title: string;
  vendor: string;
  style: string;
  abv: number | null;
  untappd_rating: number | null;
  untappd_checkins: number | null;
  price: string | null;
  image_url: string;
  product_url: string;
  country: string | null;
  volume: string | null;
  liked_at: string;
  /** Still in stock and orderable; false rows render dimmed, no cart action. */
  buyable: boolean;
  cart_url: string | null;
  is_favorite: boolean;
}

export interface LikedBeersResponse {
  count: number;
  beers: LikedBeer[];
}

export interface SwipeCartResponse {
  cart_url: string;
}

/**
 * Last successful deck response, kept in module scope so opening the swipe
 * screen from the Ontdek entry card (which already fetched the deck on focus)
 * paints real cards with no spinner. The screen renders this immediately and
 * revalidates in the background.
 *
 * Deliberately in memory only: a persisted deck would need its own
 * invalidation story, and a page reload hitting the skeleton once is fine.
 */
let deckCache: { deck: SwipeDeck; fetchedAt: number } | null = null;

/** Local calendar date as YYYY-MM-DD, to compare against the deck's date. */
function todayIso(): string {
  const now = new Date();
  const month = String(now.getMonth() + 1).padStart(2, '0');
  const day = String(now.getDate()).padStart(2, '0');
  return `${now.getFullYear()}-${month}-${day}`;
}

/**
 * The cached deck, if it is still today's. A device/server date mismatch (or
 * a day rollover) simply misses the cache, which costs one skeleton — never a
 * wrong deck.
 */
export function getCachedDeck(): SwipeDeck | null {
  if (!deckCache) return null;
  if (deckCache.deck.date !== todayIso()) return null;
  return deckCache.deck;
}

/**
 * Keep the cache in step with an optimistic change the UI already made, so
 * re-entering the screen mid-deck does not flash a card the member just
 * handled.
 */
export function patchCachedDeck(update: (deck: SwipeDeck) => SwipeDeck): void {
  if (!deckCache) return;
  deckCache = { deck: update(deckCache.deck), fetchedAt: deckCache.fetchedAt };
}

/** Today's deck; generated and persisted server-side on the first call. */
export async function getSwipeDeck(): Promise<SwipeDeckResponse> {
  const response = await apiFetch<SwipeDeckResponse>('/recommendations/swipe/deck/');
  if (isDeckEnabled(response)) {
    deckCache = { deck: response, fetchedAt: Date.now() };
  } else {
    deckCache = null;
  }
  return response;
}

/** Record a verdict for one card. Safe to re-post the same card. */
export async function recordSwipe(
  productId: string,
  verdict: SwipeVerdict
): Promise<SwipeResult> {
  return apiFetch<SwipeResult>('/recommendations/swipe/', {
    method: 'POST',
    body: JSON.stringify({ product_id: productId, verdict }),
  });
}

/**
 * Claim or decline today's gift offer. A 502 (`ApiError.status === 502`,
 * body `{error: 'mint_failed'}`) means the Shopify code mint failed — the
 * award stays `offered` server-side so the member may retry; callers branch
 * on `err.status` rather than parsing the body. A 404 means there was no
 * offer to respond to.
 */
export async function respondGift(
  giftId: number,
  verdict: 'claim' | 'decline'
): Promise<{ gift: DeckGift }> {
  return apiFetch<{ gift: DeckGift }>('/recommendations/swipe/gift/respond/', {
    method: 'POST',
    body: JSON.stringify({ gift_id: giftId, verdict }),
  });
}

/** All liked beers, newest first. */
export async function getLikedBeers(): Promise<LikedBeersResponse> {
  return apiFetch<LikedBeersResponse>('/recommendations/swipe/liked/');
}

/** One multi-variant cart permalink for the selected liked beers. */
export async function getLikedCartLink(productIds: string[]): Promise<SwipeCartResponse> {
  return apiFetch<SwipeCartResponse>('/recommendations/swipe/liked/cart/', {
    method: 'POST',
    body: JSON.stringify({ product_ids: productIds }),
  });
}

/** Remove a like. The beer may return to the deck after the skip cooldown. */
export async function unlikeBeer(productId: string): Promise<{ removed: boolean }> {
  return apiFetch<{ removed: boolean }>(
    `/recommendations/swipe/liked/${encodeURIComponent(productId)}/`,
    { method: 'DELETE' }
  );
}
