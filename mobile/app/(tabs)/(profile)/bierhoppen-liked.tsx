import { useCallback, useState } from 'react';
import { Image, Linking, Pressable, StyleSheet, Text, View } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { useRouter } from 'expo-router';
import { useFocusEffect } from '@react-navigation/native';
import { useLanguage } from '../../../src/context/LanguageContext';
import { t } from '../../../src/i18n';
import { colors, spacing, borderRadius, fonts, type } from '../../../src/theme/colors';
import {
  Badge,
  Button,
  Card,
  EmptyState,
  Screen,
  SkeletonCard,
  useToast,
} from '../../../src/components/ui';
import {
  canShareBeer,
  formatCheckins,
  priceLabel,
  shareBeer,
} from '../../../src/components/BierhoppenCard';
import {
  getLikedBeers,
  getLikedCartLink,
  LikedBeer,
  unlikeBeer,
} from '../../../src/api/swipe';
import { addFavorite, getFavorites, removeFavorite } from '../../../src/api/recommendations';
import { IMAGE_WIDTH, shopifyImage } from '../../../src/utils/shopifyImage';

/**
 * "Mijn gelikete bieren" — everything the member liked while Bierhoppen-ing.
 *
 * Unlike is confirmed inline rather than with Alert.alert: react-native-web
 * ships Alert as a no-op, and this app is a PWA first — a dialog that does
 * nothing on the primary platform is not a confirmation.
 */
export default function BierhoppenLikedScreen() {
  const router = useRouter();
  const { language } = useLanguage();
  const { showToast } = useToast();

  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [beers, setBeers] = useState<LikedBeer[]>([]);
  const [refreshing, setRefreshing] = useState(false);
  const [selectMode, setSelectMode] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [confirmingId, setConfirmingId] = useState<string | null>(null);
  const [cartBusy, setCartBusy] = useState(false);
  /** beer_id → favorite row id (the delete endpoint needs the row id). */
  const [favoriteIds, setFavoriteIds] = useState<Map<string, number>>(new Map());
  const [busyFavorites, setBusyFavorites] = useState<Set<string>>(new Set());
  const [olderExpanded, setOlderExpanded] = useState(false);

  const load = useCallback(async () => {
    const [likedResult, favoritesResult] = await Promise.allSettled([
      getLikedBeers(),
      getFavorites(),
    ]);
    if (likedResult.status === 'fulfilled') {
      setBeers(likedResult.value.beers);
      setFailed(false);
    } else {
      console.log('[Bierhoppen] Liked load error:', likedResult.reason);
      setFailed(true);
    }
    if (favoritesResult.status === 'fulfilled') {
      setFavoriteIds(
        new Map(favoritesResult.value.favorites.map((fav) => [fav.beer_id, fav.id]))
      );
    }
    setLoading(false);
  }, []);

  useFocusEffect(
    useCallback(() => {
      load();
    }, [load])
  );

  async function handleRefresh() {
    setRefreshing(true);
    await load();
    setRefreshing(false);
  }

  function exitSelectMode() {
    setSelectMode(false);
    setSelected(new Set());
  }

  function toggleSelected(productId: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(productId)) next.delete(productId);
      else next.add(productId);
      return next;
    });
  }

  function startSelecting(beer: LikedBeer) {
    if (!beer.buyable) return;
    setConfirmingId(null);
    setSelectMode(true);
    setSelected(new Set([beer.product_id]));
  }

  async function toggleFavorite(beer: LikedBeer) {
    const beerId = beer.product_id;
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
          variant_id: beer.variant_id || undefined,
          title: beer.title,
          vendor: beer.vendor,
          price: beer.price ? Number(beer.price) : null,
          image_url: beer.image_url,
          product_url: beer.product_url,
          untappd_rating: beer.untappd_rating,
          abv: beer.abv,
          style: beer.style,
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

  async function confirmUnlike(beer: LikedBeer) {
    setConfirmingId(null);
    const snapshot = beers;
    setBeers((prev) => prev.filter((item) => item.product_id !== beer.product_id));
    setSelected((prev) => {
      const next = new Set(prev);
      next.delete(beer.product_id);
      return next;
    });
    try {
      await unlikeBeer(beer.product_id);
      showToast(t('swipe.unliked'), 'success');
    } catch (err) {
      console.log('[Bierhoppen] Unlike error:', err);
      setBeers(snapshot);
      showToast(t('common.genericError'), 'error');
    }
  }

  function openUrl(url: string) {
    Linking.openURL(url).catch((err) => console.log('[Bierhoppen] Open url error:', err));
  }

  async function fillCart() {
    const ids = beers
      .filter((beer) => beer.buyable && selected.has(beer.product_id))
      .map((beer) => beer.product_id);
    if (ids.length === 0 || cartBusy) return;
    setCartBusy(true);
    try {
      const { cart_url } = await getLikedCartLink(ids);
      openUrl(cart_url);
      exitSelectMode();
    } catch (err) {
      console.log('[Bierhoppen] Cart link error:', err);
      showToast(t('swipe.cartFailed'), 'error');
    } finally {
      setCartBusy(false);
    }
  }

  /** Local calendar date as YYYY-MM-DD, same idiom as todayIso() in api/swipe.ts. */
  function localDateIso(isoDateTime: string): string {
    const d = new Date(isoDateTime);
    const month = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${d.getFullYear()}-${month}-${day}`;
  }

  /** "Stout · 10.5% · 3.92 ★ (15.2k)" — whatever of it we actually have. */
  function metaLine(beer: LikedBeer): string {
    const parts: string[] = [];
    if (beer.style) parts.push(beer.style);
    if (beer.abv != null) parts.push(`${beer.abv}%`);
    if (beer.untappd_rating != null) {
      const checkins =
        beer.untappd_checkins != null ? ` (${formatCheckins(beer.untappd_checkins)})` : '';
      parts.push(`${beer.untappd_rating.toFixed(2)} ★${checkins}`);
    }
    return parts.join('  ·  ');
  }

  if (loading) {
    return (
      <Screen>
        <View style={styles.loadingWrap}>
          <SkeletonCard />
          <SkeletonCard />
          <SkeletonCard />
        </View>
      </Screen>
    );
  }

  if (failed) {
    return (
      <Screen refreshing={refreshing} onRefresh={handleRefresh}>
        <EmptyState
          icon="cloud-offline-outline"
          title={t('swipe.likedErrorTitle')}
          message={t('swipe.likedErrorBody')}
          actionLabel={t('common.retry')}
          onAction={handleRefresh}
        />
      </Screen>
    );
  }

  if (beers.length === 0) {
    return (
      <Screen refreshing={refreshing} onRefresh={handleRefresh}>
        <EmptyState
          icon="heart-outline"
          title={t('swipe.likedEmptyTitle')}
          message={t('swipe.likedEmptyBody')}
          actionLabel={t('swipe.likedEmptyCta')}
          onAction={() => router.push('/(tabs)/(profile)/bierhoppen' as any)}
        />
      </Screen>
    );
  }

  const selectedCount = beers.filter(
    (beer) => beer.buyable && selected.has(beer.product_id)
  ).length;
  const anyBuyable = beers.some((beer) => beer.buyable);

  // Newest-first list: the first beer's local calendar date is the most
  // recent swipe-session date. Everything else collapses under a toggle.
  const recentDate = beers.length > 0 ? localDateIso(beers[0].liked_at) : null;
  const recent = recentDate ? beers.filter((beer) => localDateIso(beer.liked_at) === recentDate) : beers;
  const older = recentDate ? beers.filter((beer) => localDateIso(beer.liked_at) !== recentDate) : [];

  function renderRow(beer: LikedBeer) {
    const picked = selected.has(beer.product_id);
    const favorited = favoriteIds.has(beer.product_id) || beer.is_favorite;
    const confirming = confirmingId === beer.product_id;

    return (
      <Card key={beer.product_id} style={styles.row} padded={false}>
        <Pressable
          onPress={() => {
            if (selectMode) {
              if (beer.buyable) toggleSelected(beer.product_id);
              return;
            }
            openUrl(beer.product_url);
          }}
          onLongPress={() => startSelecting(beer)}
          delayLongPress={350}
          style={({ pressed }) => [styles.rowInner, pressed && { opacity: 0.85 }]}
        >
          {selectMode && (
            <View
              style={[
                styles.checkbox,
                picked && styles.checkboxOn,
                !beer.buyable && styles.checkboxOff,
              ]}
            >
              {picked && <Ionicons name="checkmark" size={13} color={colors.background} />}
            </View>
          )}

          {beer.image_url ? (
            <Image
              source={{ uri: shopifyImage(beer.image_url, IMAGE_WIDTH.thumb) }}
              style={[styles.thumb, !beer.buyable && styles.dimmed]}
              resizeMode="cover"
            />
          ) : (
            <View style={[styles.thumb, styles.thumbPlaceholder]}>
              <Ionicons name="beer-outline" size={22} color={colors.textMuted} />
            </View>
          )}

          <View style={[styles.rowText, !beer.buyable && styles.dimmed]}>
            <Text style={styles.rowTitle} numberOfLines={2}>
              {beer.title}
            </Text>
            {!!beer.vendor && (
              <Text style={styles.rowVendor} numberOfLines={1}>
                {beer.vendor}
              </Text>
            )}
            {!!metaLine(beer) && (
              <Text style={styles.rowMeta} numberOfLines={1}>
                {metaLine(beer)}
              </Text>
            )}
          </View>

          <View style={styles.rowRight}>
            <Text style={[styles.rowPrice, !beer.buyable && styles.rowPriceMuted]}>
              {priceLabel(beer.price)}
            </Text>
            {!beer.buyable && <Badge value={t('swipe.soldOut')} color={colors.textMuted} soft />}
          </View>
        </Pressable>

        {!selectMode && (
          <View style={styles.rowActions}>
            <IconAction
              icon={favorited ? 'heart' : 'heart-outline'}
              color={favorited ? colors.secondary : colors.textMuted}
              label={t('swipe.favorite')}
              disabled={busyFavorites.has(beer.product_id)}
              onPress={() => toggleFavorite(beer)}
            />
            {canShareBeer() && (
              <IconAction
                icon="share-social-outline"
                label={t('swipe.share')}
                onPress={() => shareBeer(beer.title, beer.product_url)}
              />
            )}
            {beer.buyable && beer.cart_url && (
              <IconAction
                icon="cart-outline"
                color={colors.primary}
                label={t('swipe.order')}
                onPress={() => openUrl(beer.cart_url as string)}
              />
            )}
            <View style={styles.rowActionsSpacer} />
            <IconAction
              icon="close-circle-outline"
              label={t('swipe.unlike')}
              onPress={() => setConfirmingId(confirming ? null : beer.product_id)}
            />
          </View>
        )}

        {confirming && (
          <View style={styles.confirmBar}>
            <Text style={styles.confirmText}>{t('swipe.unlikeConfirm')}</Text>
            <Pressable
              onPress={() => setConfirmingId(null)}
              hitSlop={6}
              style={({ pressed }) => [styles.confirmBtn, pressed && { opacity: 0.7 }]}
            >
              <Text style={styles.confirmCancel}>{t('common.cancel')}</Text>
            </Pressable>
            <Pressable
              onPress={() => confirmUnlike(beer)}
              hitSlop={6}
              style={({ pressed }) => [styles.confirmBtn, pressed && { opacity: 0.7 }]}
            >
              <Text style={styles.confirmYes}>{t('swipe.unlike')}</Text>
            </Pressable>
          </View>
        )}
      </Card>
    );
  }

  return (
    <Screen
      refreshing={refreshing}
      onRefresh={handleRefresh}
      maxContentWidth={640}
      footer={
        selectMode ? (
          <Button
            label={t('swipe.fillCartCount', { count: selectedCount })}
            icon="cart"
            onPress={fillCart}
            loading={cartBusy}
            disabled={selectedCount === 0}
          />
        ) : undefined
      }
    >
      <View style={styles.head}>
        <Text style={styles.count}>{t('swipe.likedCount', { count: beers.length })}</Text>
        {anyBuyable && (
          <Pressable
            onPress={() => (selectMode ? exitSelectMode() : setSelectMode(true))}
            hitSlop={8}
            style={({ pressed }) => [styles.headAction, pressed && { opacity: 0.7 }]}
          >
            <Text style={styles.headActionText}>
              {selectMode ? t('common.done') : t('common.select')}
            </Text>
          </Pressable>
        )}
      </View>

      {recent.map(renderRow)}

      {older.length > 0 && (
        <Pressable
          onPress={() => setOlderExpanded((prev) => !prev)}
          style={({ pressed }) => [styles.olderToggle, pressed && { opacity: 0.7 }]}
        >
          <Text style={styles.olderToggleText}>
            {t('swipe.likedOlder', { count: older.length })}
          </Text>
          <Ionicons
            name={olderExpanded ? 'chevron-up' : 'chevron-down'}
            size={16}
            color={colors.textMuted}
          />
        </Pressable>
      )}

      {olderExpanded && older.map(renderRow)}
    </Screen>
  );
}

function IconAction({
  icon,
  label,
  color = colors.textMuted,
  disabled,
  onPress,
}: {
  icon: keyof typeof Ionicons.glyphMap;
  label: string;
  color?: string;
  disabled?: boolean;
  onPress: () => void;
}) {
  return (
    <Pressable
      onPress={onPress}
      disabled={disabled}
      hitSlop={8}
      accessibilityLabel={label}
      style={({ pressed }) => [
        styles.iconAction,
        pressed && { opacity: 0.6 },
        disabled && { opacity: 0.4 },
      ]}
    >
      <Ionicons name={icon} size={18} color={color} />
    </Pressable>
  );
}

const styles = StyleSheet.create({
  loadingWrap: {
    paddingTop: spacing.md,
  },
  head: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingTop: spacing.md,
    paddingBottom: spacing.sm,
  },
  count: {
    ...type.label,
  },
  headAction: {
    paddingHorizontal: spacing.xs,
  },
  headActionText: {
    fontFamily: fonts.heading,
    fontSize: 12,
    letterSpacing: 0.6,
    textTransform: 'uppercase',
    color: colors.primary,
  },
  row: {
    marginBottom: spacing.sm,
  },
  rowInner: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.sm,
    padding: spacing.sm + spacing.xs,
  },
  checkbox: {
    width: 20,
    height: 20,
    borderRadius: 6,
    borderWidth: 1,
    borderColor: colors.borderStrong,
    alignItems: 'center',
    justifyContent: 'center',
  },
  checkboxOn: {
    backgroundColor: colors.primary,
    borderColor: colors.primary,
  },
  checkboxOff: {
    opacity: 0.3,
  },
  thumb: {
    width: 56,
    height: 56,
    borderRadius: borderRadius.md,
    backgroundColor: colors.surfaceLow,
  },
  thumbPlaceholder: {
    alignItems: 'center',
    justifyContent: 'center',
  },
  dimmed: {
    opacity: 0.5,
  },
  rowText: {
    flex: 1,
  },
  rowTitle: {
    fontFamily: fonts.heading,
    fontSize: 15,
    lineHeight: 20,
    letterSpacing: 0.3,
    color: colors.text,
  },
  rowVendor: {
    fontSize: 12,
    color: colors.textMuted,
    marginTop: 1,
  },
  rowMeta: {
    fontSize: 11,
    color: colors.textMuted,
    marginTop: 3,
  },
  rowRight: {
    alignItems: 'flex-end',
    gap: 4,
  },
  rowPrice: {
    fontFamily: fonts.heading,
    fontSize: 15,
    color: colors.primary,
  },
  rowPriceMuted: {
    color: colors.textMuted,
    textDecorationLine: 'line-through',
  },
  rowActions: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.xs,
    paddingHorizontal: spacing.sm + spacing.xs,
    paddingBottom: spacing.sm,
  },
  rowActionsSpacer: {
    flex: 1,
  },
  iconAction: {
    width: 32,
    height: 32,
    borderRadius: 16,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: colors.surfaceHigh,
  },
  confirmBar: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.sm,
    backgroundColor: colors.surfaceHigh,
    paddingHorizontal: spacing.sm + spacing.xs,
    paddingVertical: spacing.sm,
  },
  confirmText: {
    flex: 1,
    fontFamily: fonts.serif,
    fontSize: 15,
    color: colors.text,
  },
  confirmBtn: {
    paddingHorizontal: spacing.xs,
  },
  confirmCancel: {
    fontFamily: fonts.heading,
    fontSize: 12,
    letterSpacing: 0.6,
    textTransform: 'uppercase',
    color: colors.textMuted,
  },
  confirmYes: {
    fontFamily: fonts.heading,
    fontSize: 12,
    letterSpacing: 0.6,
    textTransform: 'uppercase',
    color: colors.error,
  },
  olderToggle: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: spacing.xs,
    minHeight: 44,
    marginBottom: spacing.sm,
  },
  olderToggleText: {
    ...type.label,
    color: colors.textMuted,
  },
});
