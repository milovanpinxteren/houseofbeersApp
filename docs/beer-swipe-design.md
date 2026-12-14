# Bierhoppen — Design (v1)

Status: **approved by PO, in build** · Author: architect session · Date: 2026-12-14
Name locked: **Bierhoppen** (PO choice; "biertinder" only as descriptive promo copy,
never as the feature name — Tinder is a Match Group trademark).
PO additions 2026-12-14: learning must be v1 (see D1); Home promo stays until
Milo says otherwise; likes never return to the deck; Bierhoppen REPLACES the
"Verras me" entry on the Ontdek tab.

## 1. Product summary

A Tinder-style daily swipe deck over the in-stock webshop catalog. Members get
a fresh stack of ~15 beers per day, swipe **like / dislike / skip**, and the
app learns their taste. Likes are stored and browsable in a "liked beers"
subpage; from a card or the liked list the member can favorite, order (cart
link), or share a beer. No loyalty points in v1 (keeps swipe data honest);
streak/points is a designed-for v2 hook.

PO decisions locked 2026-12-14:
- Deck pool: full in-stock catalog, ordering recommendation-driven, with a
  deliberate cold-start lineup to learn fast.
- Signals: like / dislike / skip (skip = "ken ik niet / geen mening").
- Like = lightweight signal, stored; actions (favorite/cart/share) are
  explicit; liked beers visible in a subpage.
- Daily deck of 15, **size easily editable** (admin setting, not code).
- Rich card: photo, name, brewery, style, ABV, Untappd rating, price,
  short description.
- Dislike cooldown ~6 months (configurable); skip cooldown ~2 weeks.
- Home: Ontdek is the permanent home; Home screen gets a **temporary promo
  card**.
- No points in v1.

## 2. What we already have (verified 2026-12-14)

- Active catalog cached in Redis 2h (`recommendations:shopify_active_products:v2`),
  warmed hourly by `refresh_random_beer_products` (`recommendations/tasks.py:13`)
  via `ShopifyService.get_active_products()` (`users/services/shopify.py:362`).
  Lean fields only: id, title, product_type, tags, price, variant_id,
  image_url, handle, created_at. **No ABV/Untappd/description** (those are
  metafields; the app-shop GraphQL fetch parses them, the REST catalog fetch
  does not).
- `Favorite` model (`recommendations/models.py:24`) is the snapshot template:
  beer_id, variant_id, title, vendor, price, image_url, product_url,
  untappd_rating, abv, style. Unique (user, beer_id).
- Multi-variant cart permalinks exist (favorites cart + selected-cart
  endpoints, `recommendations/views.py:584`, `:1173`).
- Recommendation scoring lives in the **external Recommender API** (sibling
  pipeline); this repo proxies it. Taste profiles are computed there from
  Untappd check-ins or Shopify order history — **not stored locally**.

## 3. Architecture decisions

### D1 — Learning is v1: two layers, one source of truth
Recon of `C:\Code\Beer_recommender` (2026-12-14): pure heuristic content
scoring (no ML), local `Beer` table synced nightly from Shopify, NO per-user
storage (only a TTL-overwritten profile cache keyed on email/username), and a
clean additive seam — `score_beer()` sums independent `_score_*` components,
and the sixpack `locked`/`exclude` lists are an existing "client passes
per-user state inline, service stays stateless" precedent.

Architecture:
1. **This app owns the signals.** `BeerSwipe` rows are the raw data. A
   nightly Celery task distills them into a stored `UserTasteProfile`
   (style affinities, ABV pref, brewery affinity) — the reusable asset for
   future push targeting and analytics. Deck ordering computes affinity
   LIVE from swipes (cheap single query), so in-deck learning is instant.
2. **The recommender learns statelessly per request.** `/api/recommendations/`
   and `/api/sixpack/` accept an optional
   `feedback: {liked_ids, disliked_ids, skipped_ids}` (Shopify product ids,
   capped 1000/list). Our proxy (`recommendations/services.py`) attaches the
   caller's swipe ids on every call. Engine: new explicit-feedback scoring
   component (±25), disliked products hard-excluded, liked/disliked ids also
   feed `_check_if_tried` (replacing flaky substring matching). No user data
   stored in the recommender; no identity-sync problem; general
   recommendations + sixpack improve from the first swipe.

Why not sync profiles INTO the recommender: second source of truth, an
email-vs-username identity mismatch that repo already struggles with, and
push targeting needs the profile HERE anyway.

### D2 — New rich catalog cache, old lean cache untouched
New `ShopifyService.get_active_products_rich()`: GraphQL paginated fetch of
ACTIVE purchasable products including metafields (`custom.soort_bier`, ABV,
Untappd rating/check-ins/url, country, volume) + truncated description
(~300 chars) — same parsing idiom as `_parse_app_only_product`
(`users/services/shopify.py:1252`). Cached under a NEW key
(`recommendations:shopify_active_products_rich:v1`), warmed by the same
hourly Celery task. The existing lean cache and its consumers (random beer,
sixpack pricing) are not touched. Never cache an empty list (same failure
semantics as the lean cache).

### D3 — Server-generated, persisted daily deck
The deck for (user, date) is generated server-side on first GET and
persisted, so a refresh/reopen never reshuffles and "nog 7 vandaag" is
stable. Only product ids + position are stored; card data is hydrated from
the rich cache at GET time. A product that dropped out of the cache
(sold out overnight) is silently dropped from the response.

### D4 — Config via admin singleton, not code
`SwipeSettings` singleton (same idiom as `BirthdayRewardConfig`):
`deck_size` (default 15), `dislike_cooldown_days` (180),
`skip_cooldown_days` (14), `enabled` (kill switch). Milo edits in Django
admin; no deploy needed.

### D5 — One row per (user, product), latest verdict wins
Re-swiping after a cooldown **updates** the existing row (verdict +
timestamps, `times_swiped` counter) rather than appending history. Last
verdict is what matters for deck exclusion and the liked list; the analytics
event stream keeps the raw history if we ever need it.

## 4. Backend design

All inside the existing `recommendations` app (it is the discovery domain).

### Models (`recommendations/models.py` or a new `models_swipe.py`)

**`SwipeSettings`** — singleton, admin-editable (see D4).

**`BeerSwipe`**
- `user` FK, `product_id` (Shopify product id, string) — unique together
- `verdict`: `like` / `dislike` / `skip`
- Snapshot fields mirroring `Favorite`: `variant_id`, `title`, `vendor`,
  `price`, `image_url`, `product_url`, `untappd_rating`, `abv`, `style`
  (so the liked list renders with zero Shopify calls, and the data stays
  meaningful if the product is ever deleted)
- `deck_date` (date the card was served), `created_at`, `updated_at`,
  `times_swiped` (int, default 1)
- Index on (user, verdict), (user, updated_at)

**`SwipeDeck`**
- `user` FK + `date` — unique together
- `items`: JSON list of `{product_id, position}` (ids only, see D3)
- `completed_at` (null until the last card is swiped)
- `created_at`

### Deck composition (`recommendations/services_swipe.py`)

Candidate pool = rich cache, minus:
- liked ever (we know the answer; it lives in the liked list)
- disliked within `dislike_cooldown_days`; after cooldown it MAY return
- skipped within `skip_cooldown_days`
- current favorites (already a known like)

Scoring per candidate (all local, no external calls in the request path):
1. **Style affinity** from the user's own swipes: Laplace-smoothed like-rate
   per style (`(likes+1)/(likes+dislikes+2)`), neutral 0.5 when unseen.
2. **Quality prior**: normalized Untappd rating (missing rating → median).
3. **Novelty boost** for recent `created_at` (new arrivals).

Deck assembly (proportions derived from `deck_size`, defaults for 15):
- ~60% exploit: highest affinity × quality
- ~25% explore: styles with fewest observations for this user (this is what
  makes the learning deliberate instead of accidental)
- ~15% wildcard: new arrivals / deterministic-random
- Deterministic shuffle seeded on (user_id, date) so order is stable but
  doesn't look sorted by score; no two consecutive cards from the same style
  where avoidable.

**Cold start** (no swipes yet): diversity sampler — pick the highest-Untappd
beer from each of `deck_size` distinct styles (weighted toward the shop's
biggest styles). Goal of deck one: cover the style space, not guess
preferences we don't have. Optional prior: a best-effort, cached call to the
existing taste-profile service (Untappd/order based) to seed style affinity
for members who have history — failure falls back silently to the sampler.

### API (mounted under `/api/recommendations/swipe/`)

| Method | Endpoint | Does |
|---|---|---|
| GET | `swipe/deck/` | Today's deck: `{date, deck_size, cards: [...remaining rich cards...], swiped_today, completed}`. Generates + persists on first call. `enabled=False` → `{enabled: false}` and the app hides every entry point. |
| POST | `swipe/` | `{product_id, verdict}` → records swipe (update-or-create per D5), returns `{remaining, completed}`. Idempotent: re-posting the same card same day just re-returns state. Rejects product ids not in today's deck (keeps data clean). |
| GET | `swipe/liked/` | Liked beers, newest first, paginated; each with `buyable` flag (still in rich cache & purchasable) and per-beer `cart_url`. |
| POST | `swipe/liked/cart/` | `{product_ids: [...]}` → one multi-variant cart permalink (same builder as favorites selected-cart). |
| DELETE | `swipe/liked/<product_id>/` | "Unlike": removes the like (row flips to verdict `skip` with current timestamp — beer may return to the deck after skip cooldown). |

Analytics events (existing events pattern, cf. `pickup_rsvp`): `swipe`
(with verdict + deck position), `swipe_deck_completed`, `swipe_liked_cart`.

### Explicitly NOT in v1
- No push/daily reminder notification (push reach ~14%, fatigue risk; decide
  after seeing organic retention).
- No points/streak (PO decision; completion analytics tell us if it's needed).
- No recommender-API feedback loop (v2, cross-repo).
- No beat task — deck generation is lazy (first GET of the day); only the
  existing hourly cache warm gets the richer fetch.

## 5. Mobile design

### Entry points
- **Ontdek tab**: `SwipeSection` card near the top (below AppShopSection):
  "Nog X bieren vandaag" with a stack-of-cards visual; completed state shows
  "Klaar voor vandaag — morgen 15 nieuwe" + link to liked list. Renders
  nothing when API says `enabled: false`.
- **Home**: temporary promo variant of the same component ("Nieuw: swipe
  je door ons bierassortiment"), deliberately quiet (Home stays calm);
  hardcoded for launch, removed in a later Netlify deploy once established.
- **Liked list**: reachable from the swipe screen header, the end-of-deck
  screen, and the Ontdek section.

### Swipe screen (`app/(tabs)/(profile)/swipe.tsx`, sub-stack, tab bar visible)
- Card: image (top ~55%), title, vendor, style chip, ABV, Untappd rating
  (+ check-ins), price, 2–3 line description. Brand styling (Oswald headings,
  dark surfaces, beige accents).
- Gestures: drag right = like, left = dislike (reanimated spring-off, color
  glow feedback). **Three explicit buttons under the card are the primary
  control**: ✗ (nee) / → (ken ik niet) / ♥ (ja) — this is a PWA; buttons must
  be first-class, gestures are the garnish. Skip has no gesture, button only.
- Action row on the card (secondary, small): favorite (heart-outline →
  existing favorites API), share (Web Share API / native share with
  `product_url`), bestellen (opens the beer's `cart_url` permalink — same
  behavior as AppShopSection today).
- Optimistic UI: card flies off immediately, POST in background, silent
  retry once; a failed swipe re-inserts the card with a toast.
- End-of-deck screen: recap grid of today's likes with multi-select →
  "Zet in winkelwagen" (one permalink), link to liked list, "Tot morgen!".

### Liked beers subpage (`app/(tabs)/(profile)/liked-beers.tsx`)
- Rich rows (image, name, style, price, Untappd), newest first; `buyable:
  false` rows dimmed (uitverkocht).
- Per-row: favorite / share / unlike (swipe-row or overflow).
- Multi-select mode → one cart permalink for the selection.
- Empty state nudges to the swipe deck.

### Plumbing
- API layer: `mobile/src/api/swipe.ts` (typed, response shapes above).
- i18n: `swipe.*` namespace in `en.ts` + `nl.ts` (Dutch-first copy).
- Deep link `/swipe` (redirect stub into the sub-stack, same idiom as
  `/raffle/[id]`) — target for the Home promo and future pushes.

## 6. v2 hooks (designed for, not built)
- Ship swipe data to the Recommender API (per-user liked/disliked style +
  product lists) so real recommendations learn from swipes — cross-repo.
- Streak counter and/or small finish-the-deck points bonus (needs
  anti-farming: minimum per-card dwell time).
- Themed rounds ("IPA-dag", "Nieuw binnen").
- Daily reminder push (opt-in category).

## 7. Risks & mitigations
- **Rich GraphQL fetch cost/latency**: hourly, paginated, ~hundreds of
  products — same order of work as the existing app-shop fetch. Never cache
  empty; lean cache remains the fallback for other features.
- **Pool exhaustion for heavy users**: at 15/day a few-hundred-beer catalog
  lasts weeks; cooldown returns + new arrivals + skip re-entry keep the deck
  alive. If the pool genuinely runs dry, the deck shortens and the end screen
  says so ("alles gezien — morgen weer nieuwe kans").
- **Cart permalinks replace the whole webshop cart** (known Shopify
  behavior): consistent with AppShop/favorites today, accepted; recap screen
  wording says "winkelwagen vullen" not "toevoegen".
- **Taste-data pollution**: skip option + no points + deck-membership
  validation on POST keep verdicts meaningful.

## 8. Build plan (dispatches, after PO sign-off)
1. **Sonnet** — backend: models + migration + admin + deck service + API +
   tests (`test_swipe.py`).
2. **Sonnet** — ShopifyService rich catalog fetch + cache warm extension +
   tests (isolated from dispatch 1 by the cache-key contract).
3. **Sonnet** — mobile: swipe screen + deck UX + end screen + api layer +
   i18n.
4. **Sonnet** — mobile: liked-beers subpage + Ontdek/Home entry cards +
   deep link.
5. **Haiku** — verification pass: local run-through against written pass/fail
   criteria (deck determinism, cooldown exclusions, PWA button flow, i18n
   completeness).

Architect reviews every diff; commit after review; **no deploy without
Milo's explicit OK** (standing rule).

## 9. Resolved PO questions (2026-12-14)
1. Name: **Bierhoppen**. Route `/bierhoppen`, cart source attribute
   `app-bierhoppen`.
2. Home promo: stays until Milo says so (removal = later Netlify deploy).
3. Liked beers never return to the deck (they live in the liked list).
4. Bierhoppen replaces "Verras me" on Ontdek.

## 10. v2 sketch: anonymous Bierhoppen as marketing funnel (PO request 2026-12-14, NOT built)

Goal: people without an account (or orders) swipe via a public link; funnel
ends in signup that preserves their swipes. Design constraints v1 already
satisfies — nothing to rework later:

- **`GuestSession`** (v2 model): opaque random token (no PII), `created_at`,
  `campaign_code`/`referrer` for marketing attribution, `claimed_by` FK null.
  v2 adds a nullable `guest` FK to `BeerSwipe`/`SwipeEvent` (additive
  migration; user FK becomes nullable) + `claim_guest_session(user, token)`
  that re-assigns rows on signup → new member starts with a warm taste
  profile.
- Guest swipes stay segregated until claimed: never sent as recommender
  feedback, never in member analytics — bot noise can't pollute taste data.
- Security: server-minted opaque tokens only, per-IP + per-session rate
  limits on swipe endpoints, ONE capped guest deck (not daily — also funnel
  scarcity), no PII before signup.
- Surface decision deferred: public route inside the PWA (bypass the auth
  gate via a guest layout — preferred: one codebase, user is already in the
  app at signup time) vs. a standalone marketing page on the same API.
- v1 code rule that protects this: services take an explicit subject
  parameter (`user`), never read `request.user` internally.

## 11. Ops note for Milo (from recommender recon, decide separately)
Beer_recommender has real exposure worth fixing sometime: `POST
/api/sync/trigger/` is unauthenticated and runs a full Shopify sync inline in
a web worker; `/api/profile/<username>/` can trigger live Untappd API builds
(100 calls/hour global budget) unauthenticated; the sixpack `X-Recommender-Key`
check FAILS OPEN when the env var is unset — and it's not in app.json, so it
is likely unset in production. Not in Bierhoppen scope; flagging it.
