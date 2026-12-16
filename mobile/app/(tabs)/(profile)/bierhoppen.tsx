import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ActivityIndicator,
  Animated,
  Image,
  LayoutChangeEvent,
  Linking,
  Modal,
  Pressable,
  StyleSheet,
  Text,
  useWindowDimensions,
  View,
} from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { LinearGradient } from 'expo-linear-gradient';
import * as Clipboard from 'expo-clipboard';
import { useRouter } from 'expo-router';
import { useFocusEffect } from '@react-navigation/native';
import { useLanguage } from '../../../src/context/LanguageContext';
import { t } from '../../../src/i18n';
import { colors, spacing, borderRadius, fonts, type } from '../../../src/theme/colors';
import {
  Button,
  Card,
  EmptyState,
  Screen,
  Skeleton,
  useToast,
} from '../../../src/components/ui';
import {
  BierhoppenCardStack,
  BierhoppenStackHandle,
  canShareBeer,
  priceLabel,
  shareBeer,
} from '../../../src/components/BierhoppenCard';
import { ApiError } from '../../../src/api/client';
import {
  DeckGift,
  getCachedDeck,
  getLikedCartLink,
  getSwipeDeck,
  giftToStackCard,
  isDeckEnabled,
  patchCachedDeck,
  recordSwipe,
  respondGift,
  SwipeCard,
  SwipeDeck,
  SwipeVerdict,
} from '../../../src/api/swipe';
import { addFavorite, getFavorites, removeFavorite } from '../../../src/api/recommendations';
import { IMAGE_WIDTH, shopifyImage } from '../../../src/utils/shopifyImage';

/**
 * Bierhoppen — the daily swipe deck.
 *
 * Swipes are optimistic: the card leaves the stack straight away and the POST
 * runs in the background; a failure puts the card back on top with a toast.
 * When the deck runs out the same screen becomes the recap of today's likes.
 *
 * Opening from the Ontdek entry card is spinner-free: that card already
 * fetched today's deck, so we paint from the module cache in `api/swipe` and
 * revalidate in the background, reconciling only when the server disagrees.
 * A cold open (deep link, reload) still gets the skeleton.
 */

/** Card images kept warm ahead of the one on screen. */
const PREFETCH_AHEAD = 4;

/**
 * What the gift reveal modal shows. `null` = closed. The claim response
 * tells us which of `points`/`code`/`depleted` applies; `loading` covers
 * the gap between the swipe committing and that response landing.
 */
type GiftRevealState =
  | { kind: 'loading' }
  | { kind: 'points'; points: number }
  | { kind: 'code'; code: string; expiresAt: string | null; cartUrl: string | null }
  | { kind: 'depleted' }
  | null;

/** Same beers in the same order — i.e. nothing worth re-rendering. */
function sameCards(a: SwipeCard[], b: SwipeCard[]): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (a[i].product_id !== b[i].product_id) return false;
  }
  return true;
}

export default function BierhoppenScreen() {
  const router = useRouter();
  const { language } = useLanguage();
  const { showToast } = useToast();
  const stackRef = useRef<BierhoppenStackHandle>(null);

  // Real vertical space left for the stack (web only — see the sizing
  // comment in BierhoppenCard.tsx). The wrapper's own layout height is NOT
  // trusted on its own: a non-stretching ancestor collapses it to content
  // height and locks the card at its minimum (seen live 2026-12-15 on the
  // guest flow). We take the larger of the flex measurement and the
  // viewport-derived space (wrapper top → viewport bottom minus the tab
  // bar + margin), so whichever chain is honest wins.
  const { height: windowHeight } = useWindowDimensions();
  const stackWrapRef = useRef<View>(null);
  const [availableHeight, setAvailableHeight] = useState<number | undefined>(undefined);
  // Conservative tab-bar + margin allowance for the FALLBACK path only.
  const STACK_BOTTOM_INSET = 110;
  // Above this, the flex chain is clearly stretching (not collapsed to
  // content) and its measurement is authoritative — unlike the viewport
  // estimate it knows exactly where the tab bar starts. A plain max()
  // here let the viewport guess overshoot and push the card BEHIND the
  // tab bar (PO 2026-12-15).
  const FLEX_TRUSTED_MIN = 360;
  function handleStackWrapLayout(e: LayoutChangeEvent) {
    const layoutHeight = e.nativeEvent.layout.height;
    if (layoutHeight >= FLEX_TRUSTED_MIN) {
      setAvailableHeight(layoutHeight);
      return;
    }
    stackWrapRef.current?.measureInWindow((_x, y) => {
      const viewportDerived = windowHeight - y - STACK_BOTTOM_INSET;
      const avail = Math.max(layoutHeight, viewportDerived);
      if (avail > 0) setAvailableHeight(avail);
    });
  }

  // Today's deck as the Ontdek entry card last saw it. Seeding state from it
  // is what makes opening the deck spinner-free; null on a cold open.
  const [cached] = useState(() => getCachedDeck());

  const [loading, setLoading] = useState(cached === null);
  /** Kill switch is on, or the deck could not be loaded — same quiet state. */
  const [unavailable, setUnavailable] = useState(false);
  const [cards, setCards] = useState<SwipeCard[]>(cached?.cards ?? []);
  const [likedToday, setLikedToday] = useState<SwipeCard[]>(cached?.liked_today ?? []);
  const [deckSize, setDeckSize] = useState(cached?.deck_size ?? 0);
  const [swipedToday, setSwipedToday] = useState(cached?.swiped_today ?? 0);
  const [selected, setSelected] = useState<Set<string>>(
    () => new Set((cached?.liked_today ?? []).map((card) => card.product_id))
  );
  const [cartBusy, setCartBusy] = useState(false);
  /** beer_id → favorite row id (needed to delete; the card only knows a flag). */
  const [favoriteIds, setFavoriteIds] = useState<Map<string, number>>(new Map());
  const [busyFavorites, setBusyFavorites] = useState<Set<string>>(new Set());

  // Today's gift offer (null = none). Kept entirely separate from `cards` —
  // the beer deck's progress teller/remaining/swiped_today and recordSwipe
  // must never know the gift card exists; it is spliced into the rendered
  // stack only, via `displayCards` below.
  const [giftOffer, setGiftOffer] = useState<DeckGift | null>(cached?.gift ?? null);
  // Optimistic "already handled this session" flag: flipped the instant the
  // member swipes the gift card, before the respond POST resolves, so the
  // card never flashes back into the stack for one re-render. Reset to
  // false only when a claim's mint fails — see claimGift below.
  const [giftHidden, setGiftHidden] = useState(false);
  const [giftReveal, setGiftReveal] = useState<GiftRevealState>(null);

  // Number of swipe POSTs still in flight. A focus refresh while one is open
  // would serve stale server state and resurrect a card the member just
  // handled, so the refresh waits.
  const pending = useRef(0);
  // Once the member has touched the recap checkboxes, a background refresh
  // must not re-tick what they unticked.
  const selectionTouched = useRef(false);
  const prefetched = useRef(new Set<string>());
  /** Whether there is already a deck on screen (cache hit or earlier fetch). */
  const hasDeck = useRef(cached !== null);

  /**
   * Fold a deck response into screen state. `reconcile` marks a background
   * revalidation: it leaves the visible stack untouched unless the server
   * genuinely disagrees, so a refresh never interrupts an animation.
   */
  const applyDeck = useCallback((deck: SwipeDeck, reconcile: boolean) => {
    hasDeck.current = true;
    setUnavailable(false);
    setDeckSize(deck.deck_size);
    setSwipedToday(deck.swiped_today);
    setCards((current) =>
      reconcile && sameCards(current, deck.cards) ? current : deck.cards
    );
    // Server truth first, then anything liked in this session that the
    // server has not echoed back yet.
    setLikedToday((session) => {
      const merged = [...deck.liked_today];
      const seen = new Set(merged.map((card) => card.product_id));
      for (const card of session) {
        if (!seen.has(card.product_id)) merged.push(card);
      }
      return merged;
    });
    if (!selectionTouched.current) {
      setSelected(new Set(deck.liked_today.map((card) => card.product_id)));
    }
    setGiftOffer(deck.gift ?? null);
  }, []);

  // The stack actually renders this: the beer deck plus the gift offer
  // spliced in at its position (clamped to however many beer cards are
  // actually left, so a late-arriving position never falls off the end).
  // `cards` itself — and everything derived from it (remaining,
  // swiped_today, recordSwipe) — never changes because of this.
  const displayCards = useMemo(() => {
    if (!giftOffer || giftOffer.status !== 'offered' || giftHidden) return cards;
    // `position` is an index into the FULL deck, but `cards` holds only the
    // remaining (unswiped) ones — without subtracting the already-swiped
    // count the gift keeps "running away" ahead of the shrinking stack and
    // only ever surfaces as the very last card.
    const swipedSoFar = Math.max(deckSize - cards.length, 0);
    const index = Math.min(Math.max(giftOffer.position - swipedSoFar, 0), cards.length);
    const next = cards.slice();
    next.splice(index, 0, giftToStackCard(giftOffer));
    return next;
  }, [cards, giftOffer, giftHidden, deckSize]);

  const loadFavorites = useCallback(async () => {
    try {
      const { favorites } = await getFavorites();
      setFavoriteIds(new Map(favorites.map((fav) => [fav.beer_id, fav.id])));
    } catch (err) {
      console.log('[Bierhoppen] Favorites load error:', err);
    }
  }, []);

  const loadDeck = useCallback(
    async (reconcile: boolean) => {
      try {
        const deck = await getSwipeDeck();
        if (!isDeckEnabled(deck)) {
          setUnavailable(true);
          return;
        }
        applyDeck(deck, reconcile);
      } catch (err) {
        console.log('[Bierhoppen] Deck load error:', err);
        // A failed revalidation leaves the cached deck on screen; only a cold
        // open (nothing to show) falls back to the empty state.
        if (!reconcile) setUnavailable(true);
      } finally {
        setLoading(false);
      }
    },
    [applyDeck]
  );

  useFocusEffect(
    useCallback(() => {
      loadFavorites();
      // Already showing something → this is a silent revalidation; nothing on
      // screen yet → a failure must surface as the empty state.
      if (pending.current === 0) loadDeck(hasDeck.current);
    }, [loadDeck, loadFavorites])
  );

  // Keep the next few card images warm at exactly the width the card renders,
  // so a card sliding in never shows a blank image.
  useEffect(() => {
    for (const card of cards.slice(0, PREFETCH_AHEAD)) {
      if (!card.image_url) continue;
      const uri = shopifyImage(card.image_url, IMAGE_WIDTH.card);
      if (prefetched.current.has(uri)) continue;
      prefetched.current.add(uri);
      Image.prefetch(uri).catch(() => {});
    }
  }, [cards]);

  function handleVerdict(card: SwipeCard, verdict: SwipeVerdict) {
    if (card._gift) {
      handleGiftVerdict(card._gift, verdict);
      return;
    }
    setCards((prev) => prev.filter((item) => item.product_id !== card.product_id));
    setSwipedToday((count) => count + 1);
    if (verdict === 'like') {
      setLikedToday((prev) =>
        prev.some((item) => item.product_id === card.product_id) ? prev : [...prev, card]
      );
      setSelected((prev) => new Set(prev).add(card.product_id));
    }

    // Keep the shared cache in step, so re-entering the screen (or the Ontdek
    // card's count) never shows a card that has just been handled.
    patchCachedDeck((deck) => {
      const remainingCards = deck.cards.filter(
        (item) => item.product_id !== card.product_id
      );
      const liked =
        verdict === 'like' && !deck.liked_today.some((i) => i.product_id === card.product_id)
          ? [...deck.liked_today, card]
          : deck.liked_today;
      return {
        ...deck,
        cards: remainingCards,
        liked_today: liked,
        swiped_today: deck.swiped_today + 1,
        remaining: Math.max(0, deck.remaining - 1),
        completed: remainingCards.length === 0,
      };
    });

    pending.current += 1;
    recordSwipe(card.product_id, verdict)
      .catch((err) => {
        console.log('[Bierhoppen] Swipe error:', err);
        // Put it back on top so the member can try again.
        setCards((prev) =>
          prev.some((item) => item.product_id === card.product_id) ? prev : [card, ...prev]
        );
        setSwipedToday((count) => Math.max(0, count - 1));
        if (verdict === 'like') {
          setLikedToday((prev) => prev.filter((item) => item.product_id !== card.product_id));
          setSelected((prev) => {
            const next = new Set(prev);
            next.delete(card.product_id);
            return next;
          });
        }
        patchCachedDeck((deck) => ({
          ...deck,
          cards: deck.cards.some((item) => item.product_id === card.product_id)
            ? deck.cards
            : [card, ...deck.cards],
          liked_today:
            verdict === 'like'
              ? deck.liked_today.filter((item) => item.product_id !== card.product_id)
              : deck.liked_today,
          swiped_today: Math.max(0, deck.swiped_today - 1),
          remaining: deck.remaining + 1,
          completed: false,
        }));
        showToast(t('swipe.swipeFailed'), 'error');
      })
      .finally(() => {
        pending.current = Math.max(0, pending.current - 1);
      });
  }

  /**
   * Right/like = claim, left/dislike = decline — the exact same verdicts a
   * beer card gets, reusing the stack's gesture machinery untouched. `skip`
   * is unreachable here (the skip button is hidden for a gift card) but is
   * folded into decline defensively so the card can never get stuck.
   */
  function handleGiftVerdict(gift: DeckGift, verdict: SwipeVerdict) {
    // Hide immediately — the card has already flown off screen by the time
    // this fires, this just keeps it from reappearing on the next render.
    setGiftHidden(true);
    if (verdict === 'like') {
      claimGift(gift);
    } else {
      declineGift(gift);
    }
  }

  function declineGift(gift: DeckGift) {
    // Fire-and-forget: the card is already gone and stays gone even if this
    // fails — a background deck reconcile will pick up whatever the server
    // ends up deciding, and a decline is low-stakes enough not to retry.
    respondGift(gift.gift_id, 'decline')
      .then(({ gift: resolved }) => {
        setGiftOffer(resolved);
        patchCachedDeck((deck) => ({ ...deck, gift: resolved }));
      })
      .catch((err) => {
        console.log('[Bierhoppen] Gift decline error:', err);
      });
  }

  async function claimGift(gift: DeckGift) {
    setGiftReveal({ kind: 'loading' });
    try {
      const { gift: resolved } = await respondGift(gift.gift_id, 'claim');
      setGiftOffer(resolved);
      patchCachedDeck((deck) => ({ ...deck, gift: resolved }));
      if (resolved.status === 'depleted') {
        setGiftReveal({ kind: 'depleted' });
      } else if (resolved.claim?.discount_code) {
        setGiftReveal({
          kind: 'code',
          code: resolved.claim.discount_code,
          expiresAt: resolved.claim.expires_at,
          cartUrl: resolved.claim.cart_url,
        });
      } else if (resolved.claim?.points_awarded) {
        setGiftReveal({ kind: 'points', points: resolved.claim.points_awarded });
      } else {
        // Claimed with nothing to show it for — shouldn't happen per the
        // contract, but never leave the loading modal hanging regardless.
        setGiftReveal(null);
      }
    } catch (err) {
      console.log('[Bierhoppen] Gift claim error:', err);
      setGiftReveal(null);
      // The award stays 'offered' server-side on a failed mint (502) or any
      // other failure, so give the card back rather than lose the gift for
      // the day — `giftOffer` was never changed, only `giftHidden` needs
      // clearing for it to reappear via `displayCards`.
      setGiftHidden(false);
      const mintFailed = err instanceof ApiError && err.status === 502;
      showToast(t(mintFailed ? 'swipe.giftMintFailed' : 'swipe.giftClaimFailed'), 'error');
    }
  }

  async function toggleFavorite(card: SwipeCard) {
    const beerId = card.product_id;
    if (busyFavorites.has(beerId)) return;
    setBusyFavorites((ids) => new Set(ids).add(beerId));
    try {
      const existingId = favoriteIds.get(beerId);
      if (existingId != null) {
        await removeFavorite(existingId);
        setFavoriteIds((map) => {
          const next = new Map(map);
          next.delete(beerId);
          return next;
        });
      } else {
        const { favorite } = await addFavorite({
          beer_id: beerId,
          variant_id: card.variant_id || undefined,
          title: card.title,
          vendor: card.vendor,
          price: card.price ? Number(card.price) : null,
          image_url: card.image_url,
          product_url: card.product_url,
          untappd_rating: card.untappd_rating,
          abv: card.abv,
          style: card.style,
        });
        setFavoriteIds((map) => new Map(map).set(beerId, favorite.id));
      }
    } catch (err) {
      console.log('[Bierhoppen] Favorite toggle error:', err);
      showToast(t('common.genericError'), 'error');
    } finally {
      setBusyFavorites((ids) => {
        const next = new Set(ids);
        next.delete(beerId);
        return next;
      });
    }
  }

  function openCart(url: string | null) {
    // A snapshot card for a product that left the catalog has no permalink;
    // the button is hidden in that case, so this is belt and braces.
    if (!url) return;
    Linking.openURL(url).catch((err) => console.log('[Bierhoppen] Open cart error:', err));
  }

  function toggleSelected(productId: string) {
    selectionTouched.current = true;
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(productId)) next.delete(productId);
      else next.add(productId);
      return next;
    });
  }

  async function fillCart() {
    // Only cards with a permalink can go in a cart; the backend filters the
    // same way, so matching here keeps the button honest instead of erroring.
    const ids = likedToday
      .filter((card) => card.cart_url && selected.has(card.product_id))
      .map((card) => card.product_id);
    if (ids.length === 0 || cartBusy) return;
    setCartBusy(true);
    try {
      const { cart_url } = await getLikedCartLink(ids);
      openCart(cart_url);
    } catch (err) {
      console.log('[Bierhoppen] Cart link error:', err);
      showToast(t('swipe.cartFailed'), 'error');
    } finally {
      setCartBusy(false);
    }
  }

  function goToLiked() {
    router.push('/(tabs)/(profile)/bierhoppen-liked' as any);
  }

  // ---- Loading ------------------------------------------------------------

  if (loading) {
    return (
      <Screen scroll={false} maxContentWidth={520}>
        <View style={styles.loadingWrap}>
          <Skeleton height={14} width="40%" />
          <Skeleton height={260} radius={borderRadius.lg} style={styles.loadingImage} />
          <Skeleton height={20} width="70%" style={styles.loadingLine} />
          <Skeleton height={14} width="45%" style={styles.loadingLine} />
          <Skeleton height={14} width="85%" style={styles.loadingLine} />
          <View style={styles.loadingControls}>
            <Skeleton height={62} width={62} radius={31} />
            <Skeleton height={44} width={120} radius={borderRadius.pill} />
            <Skeleton height={62} width={62} radius={31} />
          </View>
        </View>
      </Screen>
    );
  }

  // ---- Disabled / unreachable --------------------------------------------

  if (unavailable) {
    return (
      <Screen maxContentWidth={520}>
        <EmptyState
          icon="beer-outline"
          title={t('swipe.unavailableTitle')}
          message={t('swipe.unavailableBody')}
          actionLabel={t('swipe.likedLink')}
          onAction={goToLiked}
        />
      </Screen>
    );
  }

  // ---- Recap (deck finished) ---------------------------------------------
  // Gated on `displayCards`, not `cards`: a gift offered at (or past) the
  // very end of the deck must still get its own turn in the stack before
  // the recap shows, even once every beer card is gone.

  if (displayCards.length === 0) {
    const hasLikes = likedToday.length > 0;
    const selectedCount = likedToday.filter(
      (card) => card.cart_url && selected.has(card.product_id)
    ).length;

    return (
      <Screen maxContentWidth={520}>
        <View style={styles.recapHead}>
          <View style={styles.recapIcon}>
            <Ionicons name="checkmark" size={26} color={colors.primary} />
          </View>
          <Text style={styles.recapTitle}>{t('swipe.doneTitle')}</Text>
          <Text style={styles.recapBody}>
            {hasLikes
              ? t('swipe.doneBody', { count: likedToday.length })
              : t('swipe.doneNoLikes')}
          </Text>
        </View>

        {hasLikes && (
          <>
            {likedToday.map((card) => {
              const picked = selected.has(card.product_id);
              const favorited = favoriteIds.has(card.product_id) || card.is_favorite;
              const favoriteBusy = busyFavorites.has(card.product_id);
              return (
                <Card key={card.product_id} style={styles.recapRow} padded={false}>
                  <View style={styles.recapRowInner}>
                    {/* Selection toggle lives in its own Pressable, separate
                        from the favorite button below — nesting Pressables
                        here would double-trigger on react-native-web (same
                        reason bierhoppen-liked.tsx keeps its row actions
                        outside the row's own Pressable). */}
                    <Pressable
                      onPress={() => toggleSelected(card.product_id)}
                      style={({ pressed }) => [
                        styles.recapSelectArea,
                        pressed && { opacity: 0.85 },
                      ]}
                    >
                      <View style={[styles.checkbox, picked && styles.checkboxOn]}>
                        {picked && (
                          <Ionicons name="checkmark" size={14} color={colors.background} />
                        )}
                      </View>
                      {card.image_url ? (
                        <Image
                          source={{ uri: shopifyImage(card.image_url, IMAGE_WIDTH.thumb) }}
                          style={styles.recapThumb}
                          resizeMode="cover"
                        />
                      ) : (
                        <View style={[styles.recapThumb, styles.recapThumbEmpty]}>
                          <Ionicons name="beer-outline" size={18} color={colors.textMuted} />
                        </View>
                      )}
                      <View style={styles.recapText}>
                        <Text style={styles.recapName} numberOfLines={2}>
                          {card.title}
                        </Text>
                        {!!card.vendor && (
                          <Text style={styles.recapVendor} numberOfLines={1}>
                            {card.vendor}
                          </Text>
                        )}
                      </View>
                    </Pressable>
                    <View style={styles.recapRight}>
                      <Text style={styles.recapPrice}>{priceLabel(card.price)}</Text>
                      <Pressable
                        onPress={() => toggleFavorite(card)}
                        disabled={favoriteBusy}
                        hitSlop={8}
                        accessibilityLabel={t('swipe.favorite')}
                        style={({ pressed }) => [
                          styles.recapHeartBtn,
                          pressed && { opacity: 0.6 },
                          favoriteBusy && { opacity: 0.4 },
                        ]}
                      >
                        <Ionicons
                          name={favorited ? 'heart' : 'heart-outline'}
                          size={16}
                          color={favorited ? colors.secondary : colors.textMuted}
                        />
                      </Pressable>
                    </View>
                  </View>
                </Card>
              );
            })}

            <Button
              label={t('swipe.fillCart')}
              icon="cart"
              onPress={fillCart}
              loading={cartBusy}
              disabled={selectedCount === 0}
              style={styles.recapButton}
            />
            <Text style={styles.recapNote}>{t('swipe.fillCartNote')}</Text>
          </>
        )}

        <Pressable
          onPress={goToLiked}
          style={({ pressed }) => [styles.likedLink, pressed && { opacity: 0.7 }]}
        >
          <Ionicons name="heart-outline" size={15} color={colors.primary} />
          <Text style={styles.likedLinkText}>{t('swipe.likedLink')}</Text>
          <Ionicons name="chevron-forward" size={14} color={colors.primary} />
        </Pressable>

        <Text style={styles.tomorrow}>{t('swipe.seeYouTomorrow')}</Text>
        <GiftRevealModal state={giftReveal} onClose={() => setGiftReveal(null)} language={language} />
      </Screen>
    );
  }

  // ---- The deck -----------------------------------------------------------

  // The card on screen is the next one up, so position is 1-based.
  const position = swipedToday + 1;
  const total = Math.max(deckSize, position);

  return (
    <Screen scroll={false} maxContentWidth={520}>
      {/* Same warm gradient band the guest funnel got (PO 2026-12-15:
          members too) — lifts the top of the page out of the flat
          near-black; purely decorative, full-bleed past the column. */}
      <LinearGradient
        colors={['#2a2118', 'rgba(12, 10, 8, 0)']}
        style={styles.headerGradient}
        pointerEvents="none"
      />
      <View style={styles.topRow}>
        <Text style={styles.progress}>
          {t('swipe.progress', { position, total })}
        </Text>
        <Pressable
          onPress={goToLiked}
          hitSlop={8}
          style={({ pressed }) => [styles.topLink, pressed && { opacity: 0.7 }]}
        >
          <Ionicons name="heart-outline" size={14} color={colors.primary} />
          <Text style={styles.topLinkText}>{t('swipe.likedShort')}</Text>
        </Pressable>
      </View>

      <View ref={stackWrapRef} style={styles.stackWrap} onLayout={handleStackWrapLayout}>
        <BierhoppenCardStack
          ref={stackRef}
          cards={displayCards}
          onVerdict={handleVerdict}
          favoriteIds={new Set(favoriteIds.keys())}
          busyFavoriteIds={busyFavorites}
          onToggleFavorite={toggleFavorite}
          onOrder={(card) => openCart(card.cart_url)}
          onShare={(card) => {
            if (!canShareBeer()) return;
            shareBeer(card.title, card.product_url);
          }}
          availableHeight={availableHeight}
        />
      </View>

      {/* The controls live ON the card now (floating over the photo). The
          drag hint only shows before the member's very first swipe of the
          day — after that the line's space goes to the photo. */}
      {swipedToday === 0 && <Text style={styles.hint}>{t('swipe.hint')}</Text>}
      <GiftRevealModal state={giftReveal} onClose={() => setGiftReveal(null)} language={language} />
    </Screen>
  );
}

/**
 * The post-claim reveal. A plain RN `Modal` (same idiom as the image
 * overlay on the Loyalty screen) with a small spring/fade pop on open —
 * deliberately not the livestream raffle's confetti reel, this is a single
 * gift, not a draw. `onClose` only ever matters for the 'points'/'code'/
 * 'depleted' branches; 'loading' has no dismiss (the request is already in
 * flight).
 */
function GiftRevealModal({
  state,
  onClose,
  language,
}: {
  state: GiftRevealState;
  onClose: () => void;
  language: string;
}) {
  const scale = useRef(new Animated.Value(0.85)).current;
  const opacity = useRef(new Animated.Value(0)).current;
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!state) return;
    scale.setValue(0.85);
    opacity.setValue(0);
    Animated.parallel([
      Animated.spring(scale, { toValue: 1, friction: 7, tension: 80, useNativeDriver: true }),
      Animated.timing(opacity, { toValue: 1, duration: 200, useNativeDriver: true }),
    ]).start();
  }, [state?.kind, opacity, scale]);

  if (!state) return null;

  async function copyCode(code: string) {
    await Clipboard.setStringAsync(code);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  }

  function openCartUrl(url: string) {
    Linking.openURL(url).catch((err) => console.log('[Bierhoppen] Gift cart link error:', err));
  }

  function formatExpiry(iso: string): string {
    const locale = language === 'nl' ? 'nl-NL' : 'en-US';
    return new Date(iso).toLocaleDateString(locale, { year: 'numeric', month: 'short', day: 'numeric' });
  }

  return (
    <Modal visible transparent animationType="fade" onRequestClose={onClose}>
      <View style={modalStyles.backdrop}>
        <Animated.View style={[modalStyles.card, { opacity, transform: [{ scale }] }]}>
          {state.kind === 'loading' && (
            <>
              <ActivityIndicator size="large" color={colors.primary} />
              <Text style={modalStyles.loadingText}>{t('swipe.giftLoading')}</Text>
            </>
          )}

          {state.kind === 'points' && (
            <>
              <View style={modalStyles.iconWrap}>
                <Ionicons name="gift" size={40} color={colors.primary} />
              </View>
              <Text style={modalStyles.title}>
                {t('swipe.giftRevealPointsTitle', { count: state.points })}
              </Text>
              <Text style={modalStyles.body}>{t('swipe.giftRevealPointsBody')}</Text>
              <Button
                label={t('swipe.giftRevealClose')}
                onPress={onClose}
                style={modalStyles.closeButton}
              />
            </>
          )}

          {state.kind === 'code' && (
            <>
              <View style={modalStyles.iconWrap}>
                <Ionicons name="gift" size={40} color={colors.primary} />
              </View>
              <Text style={modalStyles.title}>{t('swipe.giftRevealCodeTitle')}</Text>
              <Pressable
                style={modalStyles.codeBox}
                onPress={() => copyCode(state.code)}
                accessibilityLabel={t('loyalty.tapToCopy')}
              >
                <Text style={modalStyles.code}>{state.code}</Text>
                <Text style={modalStyles.copyHint}>
                  {copied ? t('loyalty.copiedToClipboard') : t('loyalty.tapToCopy')}
                </Text>
              </Pressable>
              {!!state.expiresAt && (
                <Text style={modalStyles.expiry}>
                  {t('loyalty.expires')}: {formatExpiry(state.expiresAt)}
                </Text>
              )}
              {!!state.cartUrl && (
                <Button
                  label={t('swipe.giftRedeem')}
                  icon="cart"
                  onPress={() => openCartUrl(state.cartUrl!)}
                  style={modalStyles.closeButton}
                />
              )}
              <Text style={modalStyles.note}>{t('swipe.giftRevealCodeNote')}</Text>
              <Pressable onPress={onClose} hitSlop={8} style={modalStyles.dismiss}>
                <Text style={modalStyles.dismissText}>{t('swipe.giftRevealClose')}</Text>
              </Pressable>
            </>
          )}

          {state.kind === 'depleted' && (
            <>
              <View style={modalStyles.iconWrap}>
                <Ionicons name="heart-dislike-outline" size={36} color={colors.textMuted} />
              </View>
              <Text style={modalStyles.title}>{t('swipe.giftRevealDepletedTitle')}</Text>
              <Text style={modalStyles.body}>{t('swipe.giftRevealDepletedBody')}</Text>
              <Button
                label={t('swipe.giftRevealClose')}
                onPress={onClose}
                style={modalStyles.closeButton}
              />
            </>
          )}
        </Animated.View>
      </View>
    </Modal>
  );
}

const modalStyles = StyleSheet.create({
  backdrop: {
    flex: 1,
    backgroundColor: 'rgba(12, 10, 8, 0.7)',
    alignItems: 'center',
    justifyContent: 'center',
    padding: spacing.lg,
  },
  card: {
    width: '100%',
    maxWidth: 360,
    backgroundColor: colors.surfaceHigh,
    borderRadius: borderRadius.xl,
    borderWidth: 1,
    borderColor: colors.borderStrong,
    padding: spacing.lg,
    alignItems: 'center',
    gap: spacing.sm,
  },
  iconWrap: {
    width: 72,
    height: 72,
    borderRadius: 36,
    backgroundColor: colors.primary + '1a',
    borderWidth: 1,
    borderColor: colors.primary + '40',
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: spacing.xs,
  },
  loadingText: {
    fontFamily: fonts.serif,
    fontSize: 15,
    color: colors.textMuted,
    marginTop: spacing.sm,
  },
  title: {
    ...type.title,
    textAlign: 'center',
  },
  body: {
    fontFamily: fonts.serif,
    fontSize: 15,
    lineHeight: 22,
    color: colors.textMuted,
    textAlign: 'center',
  },
  closeButton: {
    marginTop: spacing.sm,
    alignSelf: 'stretch',
  },
  codeBox: {
    alignSelf: 'stretch',
    backgroundColor: colors.primary + '15',
    borderRadius: borderRadius.sm,
    padding: spacing.md,
    alignItems: 'center',
    gap: 4,
  },
  code: {
    fontSize: 20,
    fontWeight: '700',
    letterSpacing: 1,
    color: colors.primary,
    fontFamily: 'monospace',
  },
  copyHint: {
    fontSize: 11,
    color: colors.textMuted,
  },
  expiry: {
    fontSize: 12,
    color: colors.warning,
  },
  note: {
    fontSize: 12,
    lineHeight: 17,
    color: colors.textMuted,
    textAlign: 'center',
    marginTop: spacing.xs,
  },
  dismiss: {
    paddingVertical: spacing.sm,
  },
  dismissText: {
    fontFamily: fonts.heading,
    fontSize: 13,
    letterSpacing: 0.5,
    textTransform: 'uppercase',
    color: colors.textMuted,
  },
});

const styles = StyleSheet.create({
  loadingWrap: {
    flex: 1,
    paddingTop: spacing.md,
  },
  // Measures the real space left for the stack (see handleStackWrapLayout
  // above) — flex: 1 so it claims exactly the leftover column height.
  stackWrap: {
    flex: 1,
  },
  loadingImage: {
    marginTop: spacing.md,
  },
  loadingLine: {
    marginTop: spacing.sm,
  },
  loadingControls: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: spacing.md,
    marginTop: spacing.lg,
  },
  topRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingTop: spacing.sm,
    paddingBottom: spacing.sm,
  },
  headerGradient: {
    position: 'absolute',
    top: 0,
    // Far past the content column on both sides → reads full-bleed on
    // desktop too (same treatment as the guest funnel's header band).
    left: -1000,
    right: -1000,
    height: 150,
  },
  progress: {
    ...type.label,
  },
  topLink: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
  },
  topLinkText: {
    fontFamily: fonts.heading,
    fontSize: 12,
    letterSpacing: 0.6,
    textTransform: 'uppercase',
    color: colors.primary,
  },
  hint: {
    fontFamily: fonts.serif,
    fontSize: 14,
    textAlign: 'center',
    color: colors.textMuted,
    paddingTop: spacing.sm,
    paddingBottom: spacing.xs,
  },
  recapHead: {
    alignItems: 'center',
    paddingTop: spacing.lg,
    paddingBottom: spacing.md,
  },
  recapIcon: {
    width: 56,
    height: 56,
    borderRadius: 28,
    backgroundColor: colors.primary + '14',
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: spacing.sm,
  },
  recapTitle: {
    ...type.title,
    textAlign: 'center',
  },
  recapBody: {
    fontFamily: fonts.serif,
    fontSize: 15,
    lineHeight: 22,
    color: colors.textMuted,
    textAlign: 'center',
    marginTop: spacing.xs,
    maxWidth: 320,
  },
  recapRow: {
    marginBottom: spacing.sm,
  },
  recapRowInner: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.sm,
    padding: spacing.md,
  },
  recapSelectArea: {
    flex: 1,
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.sm,
  },
  recapRight: {
    alignItems: 'flex-end',
    gap: 4,
  },
  recapHeartBtn: {
    width: 30,
    height: 30,
    borderRadius: 15,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: colors.surfaceHigh,
  },
  checkbox: {
    width: 22,
    height: 22,
    borderRadius: 7,
    borderWidth: 1,
    borderColor: colors.borderStrong,
    alignItems: 'center',
    justifyContent: 'center',
  },
  checkboxOn: {
    backgroundColor: colors.primary,
    borderColor: colors.primary,
  },
  recapThumb: {
    width: 44,
    height: 44,
    borderRadius: borderRadius.sm,
    backgroundColor: colors.surfaceLow,
  },
  recapThumbEmpty: {
    alignItems: 'center',
    justifyContent: 'center',
  },
  recapText: {
    flex: 1,
  },
  recapName: {
    fontFamily: fonts.heading,
    fontSize: 15,
    lineHeight: 20,
    letterSpacing: 0.3,
    color: colors.text,
  },
  recapVendor: {
    fontSize: 12,
    color: colors.textMuted,
    marginTop: 1,
  },
  recapPrice: {
    fontFamily: fonts.heading,
    fontSize: 15,
    color: colors.primary,
  },
  recapButton: {
    marginTop: spacing.sm,
  },
  recapNote: {
    fontSize: 12,
    lineHeight: 17,
    color: colors.textMuted,
    textAlign: 'center',
    marginTop: spacing.xs,
  },
  likedLink: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: 5,
    paddingVertical: spacing.md,
  },
  likedLinkText: {
    fontFamily: fonts.heading,
    fontSize: 13,
    letterSpacing: 0.5,
    textTransform: 'uppercase',
    color: colors.primary,
  },
  tomorrow: {
    fontFamily: fonts.serifItalic,
    fontSize: 16,
    color: colors.textMuted,
    textAlign: 'center',
    paddingBottom: spacing.lg,
  },
});
