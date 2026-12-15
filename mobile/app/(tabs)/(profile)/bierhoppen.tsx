import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Image,
  LayoutChangeEvent,
  Linking,
  Pressable,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import { Ionicons } from '@expo/vector-icons';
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
import {
  getCachedDeck,
  getLikedCartLink,
  getSwipeDeck,
  isDeckEnabled,
  patchCachedDeck,
  recordSwipe,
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
  // comment in BierhoppenCard.tsx), measured by the wrapper View around the
  // stack below. Undefined until that View's first layout pass.
  const [availableHeight, setAvailableHeight] = useState<number | undefined>(undefined);
  function handleStackWrapLayout(e: LayoutChangeEvent) {
    setAvailableHeight(e.nativeEvent.layout.height);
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
  }, []);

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

  if (cards.length === 0) {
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
              return (
                <Card
                  key={card.product_id}
                  onPress={() => toggleSelected(card.product_id)}
                  style={styles.recapRow}
                  padded={false}
                >
                  <View style={styles.recapRowInner}>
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
                    <Text style={styles.recapPrice}>{priceLabel(card.price)}</Text>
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
      </Screen>
    );
  }

  // ---- The deck -----------------------------------------------------------

  // The card on screen is the next one up, so position is 1-based.
  const position = swipedToday + 1;
  const total = Math.max(deckSize, position);

  return (
    <Screen scroll={false} maxContentWidth={520}>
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

      <View style={styles.stackWrap} onLayout={handleStackWrapLayout}>
        <BierhoppenCardStack
          ref={stackRef}
          cards={cards}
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
    </Screen>
  );
}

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
