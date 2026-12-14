import { forwardRef, useImperativeHandle, useRef } from 'react';
import {
  Animated,
  Easing,
  Image,
  PanResponder,
  Platform,
  Pressable,
  Share,
  StyleSheet,
  Text,
  useWindowDimensions,
  View,
} from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import * as Haptics from 'expo-haptics';
import { t } from '../i18n';
import { colors, spacing, borderRadius, fonts } from '../theme/colors';
import { SwipeCard, SwipeVerdict } from '../api/swipe';
import { IMAGE_WIDTH, shopifyImage } from '../utils/shopifyImage';

/**
 * Bierhoppen card + stack visuals.
 *
 * This is a PWA first: the three buttons under the stack are the primary
 * control and always work with a mouse or a finger. The drag gesture is a
 * first-class path to the same animation.
 *
 * NOTE ON THE ANIMATION STACK: this project has neither
 * react-native-gesture-handler nor react-native-reanimated installed (and
 * adding dependencies is out of scope here), so the gesture runs on RN
 * Animated + PanResponder. react-native-web emulates pointer events from
 * mouse events in its responder system, so one PanResponder drives touch and
 * desktop mouse drag alike. Only `transform` and `opacity` are animated, and
 * every value derives from a single Animated.ValueXY — no per-frame React
 * state, no layout properties. The native driver is deliberately off: an
 * Animated.event fed by PanResponder cannot run natively, and
 * react-native-web has no native driver at all.
 */

/** Horizontal travel (px) after which a release commits the verdict. */
const SWIPE_THRESHOLD = 110;
/** A fast flick commits from closer in — this is the velocity gate (px/ms). */
const FLICK_VELOCITY = 0.7;
const FLICK_MIN_TRAVEL = 25;
/** Travel at which glow + stamp reach full strength — well before the
 *  threshold, so the member sees the verdict before committing to it. */
const FEEDBACK_RANGE = 70;
/** Travel over which the card behind grows to full size. */
const REVEAL_DISTANCE = 160;
/**
 * Minimum horizontal drag before the card takes over the gesture. Matches the
 * `activeOffsetX: [-15, 15]` convention: below this a touch is still a tap or
 * a vertical move.
 */
const ACTIVATE_OFFSET = 15;
/** Fly-off bounds; the actual duration is velocity-aware (see `commit`). */
const EXIT_DURATION_MIN = 120;
const EXIT_DURATION_MAX = 320;
const BUTTON_EXIT_DURATION = 210;

/**
 * Light confirmation when a verdict commits. Same guard as the UI kit's
 * Button: haptics are a native-only affordance and never throw into the
 * animation.
 */
function tapHaptic(): void {
  if (Platform.OS === 'web') return;
  Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light).catch(() => {});
}

/**
 * "6.50" → "€6.50". Returns an empty string for a missing price (a card
 * rebuilt from a snapshot has none) so callers can simply skip the element —
 * never "€0.00", which would read as free.
 */
export function priceLabel(price: string | null | undefined): string {
  if (price == null || price === '') return '';
  const value = Number(price);
  if (!isFinite(value)) return '';
  return `€${value.toFixed(2)}`;
}

/** "15234" → "15.2k"; small numbers stay exact. */
export function formatCheckins(count: number): string {
  if (count < 1000) return String(count);
  const thousands = count / 1000;
  return `${thousands >= 100 ? Math.round(thousands) : thousands.toFixed(1)}k`;
}

/**
 * Whether a share affordance makes sense here. On web the Web Share API is
 * not everywhere (desktop Firefox, older browsers) — hide the button rather
 * than offer one that does nothing.
 */
export function canShareBeer(): boolean {
  if (Platform.OS !== 'web') return true;
  return typeof navigator !== 'undefined' && typeof (navigator as any).share === 'function';
}

/** Share a beer's shop page. A cancelled share is not an error. */
export async function shareBeer(title: string, url: string): Promise<void> {
  try {
    if (Platform.OS === 'web') {
      const nav = navigator as any;
      if (nav?.share) await nav.share({ title, text: title, url });
      return;
    }
    await Share.share({ title, message: `${title}\n${url}`, url });
  } catch {
    // Dismissed by the user, or the browser refused — nothing to report.
  }
}

interface CardActionProps {
  isFavorite: boolean;
  favoriteBusy?: boolean;
  onToggleFavorite: () => void;
  onOrder: () => void;
  onShare: () => void;
  /** False when the beer has no cart permalink — the button is then hidden. */
  canOrder?: boolean;
}

/** Small, unobtrusive action row at the foot of a card. */
function CardActions({
  isFavorite,
  favoriteBusy,
  onToggleFavorite,
  onOrder,
  onShare,
  canOrder = true,
}: CardActionProps) {
  return (
    <View style={styles.actionRow}>
      <Pressable
        onPress={onToggleFavorite}
        disabled={favoriteBusy}
        hitSlop={8}
        accessibilityLabel={t(isFavorite ? 'swipe.unfavorite' : 'swipe.favorite')}
        style={({ pressed }) => [
          styles.actionChip,
          pressed && styles.actionChipPressed,
          favoriteBusy && styles.actionChipBusy,
        ]}
      >
        <Ionicons
          name={isFavorite ? 'heart' : 'heart-outline'}
          size={16}
          color={isFavorite ? colors.secondary : colors.textMuted}
        />
        <Text style={styles.actionChipText}>{t('swipe.favorite')}</Text>
      </Pressable>

      {canShareBeer() && (
        <Pressable
          onPress={onShare}
          hitSlop={8}
          accessibilityLabel={t('swipe.share')}
          style={({ pressed }) => [styles.actionChip, pressed && styles.actionChipPressed]}
        >
          <Ionicons name="share-social-outline" size={16} color={colors.textMuted} />
          <Text style={styles.actionChipText}>{t('swipe.share')}</Text>
        </Pressable>
      )}

      {canOrder && (
        <Pressable
          onPress={onOrder}
          hitSlop={8}
          accessibilityLabel={t('swipe.order')}
          style={({ pressed }) => [
            styles.actionChip,
            styles.actionChipPrimary,
            pressed && styles.actionChipPressed,
          ]}
        >
          <Ionicons name="cart-outline" size={16} color={colors.primary} />
          <Text style={[styles.actionChipText, styles.actionChipTextPrimary]}>
            {t('swipe.order')}
          </Text>
        </Pressable>
      )}
    </View>
  );
}

function Chip({ label }: { label: string }) {
  return (
    <View style={styles.chip}>
      <Text style={styles.chipText} numberOfLines={1}>
        {label}
      </Text>
    </View>
  );
}

/**
 * The card face: image, title, brewery, meta chips, price and a short
 * description. Used as the top card and (static, dimmed) as the peek behind
 * it, so it takes no interaction state of its own beyond the action row.
 */
export function BierhoppenCard({
  card,
  actions,
}: {
  card: SwipeCard;
  actions?: CardActionProps;
}) {
  const rating = card.untappd_rating;

  return (
    <View style={styles.face}>
      {card.image_url ? (
        <Image
          source={{ uri: shopifyImage(card.image_url, IMAGE_WIDTH.card) }}
          style={styles.image}
          resizeMode="cover"
        />
      ) : (
        <View style={[styles.image, styles.imagePlaceholder]}>
          <Ionicons name="beer-outline" size={44} color={colors.textMuted} />
        </View>
      )}

      <View style={styles.body}>
        <Text style={styles.title} numberOfLines={2}>
          {card.title}
        </Text>
        {!!card.vendor && (
          <Text style={styles.vendor} numberOfLines={1}>
            {card.vendor}
          </Text>
        )}

        <View style={styles.chipRow}>
          {!!card.style && <Chip label={card.style} />}
          {card.abv != null && <Chip label={`${card.abv}%`} />}
          {!!card.volume && <Chip label={card.volume} />}
          {!!card.country && <Chip label={card.country} />}
        </View>

        <View style={styles.statRow}>
          {!!priceLabel(card.price) && (
            <Text style={styles.price}>{priceLabel(card.price)}</Text>
          )}
          {rating != null && (
            <View style={styles.rating}>
              <Ionicons name="star" size={13} color={colors.primary} />
              <Text style={styles.ratingText}>{rating.toFixed(2)}</Text>
              {card.untappd_checkins != null && (
                <Text style={styles.checkins}>
                  {t('swipe.checkins', { count: formatCheckins(card.untappd_checkins) })}
                </Text>
              )}
            </View>
          )}
        </View>

        {!!card.description && (
          <Text style={styles.description} numberOfLines={3}>
            {card.description}
          </Text>
        )}

        <View style={styles.spacer} />

        {actions && <CardActions {...actions} />}
      </View>
    </View>
  );
}

export interface BierhoppenStackHandle {
  /** Animate the top card away and report the verdict. No-op while busy. */
  swipe: (verdict: SwipeVerdict) => void;
}

interface StackProps {
  /** Remaining cards, top card first. */
  cards: SwipeCard[];
  /** Fired once the exit animation finishes (the POST is the screen's job). */
  onVerdict: (card: SwipeCard, verdict: SwipeVerdict) => void;
  favoriteIds: Set<string>;
  busyFavoriteIds: Set<string>;
  onToggleFavorite: (card: SwipeCard) => void;
  onOrder: (card: SwipeCard) => void;
  onShare: (card: SwipeCard) => void;
}

/**
 * The draggable stack: the top card plus the next one peeking behind it.
 * Exposes `swipe(verdict)` so the buttons under the deck drive the exact
 * same animation path as a drag release.
 */
export const BierhoppenCardStack = forwardRef<BierhoppenStackHandle, StackProps>(
  function BierhoppenCardStack(props, ref) {
    const { width } = useWindowDimensions();
    const pan = useRef(new Animated.ValueXY({ x: 0, y: 0 })).current;
    const fade = useRef(new Animated.Value(1)).current;
    const animating = useRef(false);

    // PanResponder is created once, so its handlers must never close over
    // render-scoped values: everything they need is read from here.
    const latest = useRef({ props, exitX: 0 });
    latest.current = { props, exitX: Math.max(width, 420) * 1.15 };

    function reset() {
      pan.setValue({ x: 0, y: 0 });
      fade.setValue(1);
      animating.current = false;
    }

    function commit(
      verdict: SwipeVerdict,
      toX: number,
      toY: number,
      duration = BUTTON_EXIT_DURATION
    ) {
      const card = latest.current.props.cards[0];
      if (!card || animating.current) return;
      animating.current = true;
      if (verdict !== 'skip') tapHaptic();
      Animated.parallel([
        Animated.timing(pan, {
          toValue: { x: toX, y: toY },
          duration,
          easing: Easing.out(Easing.quad),
          useNativeDriver: false,
        }),
        Animated.timing(fade, {
          toValue: 0,
          duration,
          easing: Easing.out(Easing.quad),
          useNativeDriver: false,
        }),
      ]).start(({ finished }) => {
        // Always reset, so an interrupted animation can never leave the deck
        // stuck mid-flight; only report the verdict if the card really left.
        reset();
        if (finished) latest.current.props.onVerdict(card, verdict);
      });
    }
    const commitRef = useRef(commit);
    commitRef.current = commit;

    /**
     * Fly-off time that respects how hard the card was thrown: a flick leaves
     * fast, a slow push past the threshold drifts out.
     */
    function exitDuration(travelLeft: number, velocity: number): number {
      const speed = Math.max(Math.abs(velocity) * 1000, 900); // px/s floor
      const ms = (Math.abs(travelLeft) / speed) * 1000;
      return Math.min(EXIT_DURATION_MAX, Math.max(EXIT_DURATION_MIN, ms));
    }

    function springBack() {
      // friction below ~6 gives the slight overshoot that makes a rejected
      // drag feel elastic rather than snapped.
      Animated.spring(pan, {
        toValue: { x: 0, y: 0 },
        friction: 5,
        tension: 65,
        useNativeDriver: false,
      }).start();
    }
    const springBackRef = useRef(springBack);
    springBackRef.current = springBack;

    const responder = useRef(
      PanResponder.create({
        // Taps must reach the action buttons, so never grab on touch start.
        onStartShouldSetPanResponder: () => false,
        onStartShouldSetPanResponderCapture: () => false,
        // Capture as well as bubble: without the capture variant a drag that
        // begins on one of the card's own buttons would never reach us,
        // because that Pressable is already the responder.
        onMoveShouldSetPanResponderCapture: (_e, g) => shouldDrag(g.dx, g.dy),
        onMoveShouldSetPanResponder: (_e, g) => shouldDrag(g.dx, g.dy),
        onPanResponderGrant: () => {
          pan.setValue({ x: 0, y: 0 });
        },
        onPanResponderMove: Animated.event([null, { dx: pan.x, dy: pan.y }], {
          useNativeDriver: false,
        }),
        onPanResponderRelease: (_e, g) => {
          const { exitX } = latest.current;
          // Either far enough, or thrown hard enough — a flick should not
          // need to cross the full distance.
          const flickedRight = g.vx > FLICK_VELOCITY && g.dx > FLICK_MIN_TRAVEL;
          const flickedLeft = g.vx < -FLICK_VELOCITY && g.dx < -FLICK_MIN_TRAVEL;
          if (g.dx > SWIPE_THRESHOLD || flickedRight) {
            commitRef.current('like', exitX, g.dy, exitDuration(exitX - g.dx, g.vx));
          } else if (g.dx < -SWIPE_THRESHOLD || flickedLeft) {
            commitRef.current('dislike', -exitX, g.dy, exitDuration(-exitX - g.dx, g.vx));
          } else {
            springBackRef.current();
          }
        },
        onPanResponderTerminate: () => springBackRef.current(),
        onPanResponderTerminationRequest: () => false,
      })
    ).current;

    function shouldDrag(dx: number, dy: number): boolean {
      if (animating.current) return false;
      if (!latest.current.props.cards.length) return false;
      // Horizontal-dominant and past the activation offset, so a vertical
      // move never gets hijacked by the card.
      return Math.abs(dx) > ACTIVATE_OFFSET && Math.abs(dx) > Math.abs(dy);
    }

    useImperativeHandle(ref, () => ({
      swipe: (verdict: SwipeVerdict) => {
        if (animating.current) return;
        const { exitX } = latest.current;
        // Buttons take exactly the same path as a drag release, so tapping
        // never feels like the cheap route.
        if (verdict === 'like') commitRef.current('like', exitX, -40);
        else if (verdict === 'dislike') commitRef.current('dislike', -exitX, -40);
        // Skip has no direction: it lifts out of the stack.
        else commitRef.current('skip', 0, -420);
      },
    }));

    const [top, next] = props.cards;
    if (!top) return null;

    const rotate = pan.x.interpolate({
      inputRange: [-REVEAL_DISTANCE * 1.5, 0, REVEAL_DISTANCE * 1.5],
      outputRange: ['-12deg', '0deg', '12deg'],
      extrapolate: 'clamp',
    });
    const likeOpacity = pan.x.interpolate({
      inputRange: [0, FEEDBACK_RANGE],
      outputRange: [0, 1],
      extrapolate: 'clamp',
    });
    const nopeOpacity = pan.x.interpolate({
      inputRange: [-FEEDBACK_RANGE, 0],
      outputRange: [1, 0],
      extrapolate: 'clamp',
    });

    // How far the top card has travelled, 0→1, in either direction and on
    // either axis (skip lifts upward). The card behind is interpolated
    // against THIS, so it grows into place exactly as the top card leaves
    // instead of popping in afterwards.
    const revealX = pan.x.interpolate({
      inputRange: [-REVEAL_DISTANCE, 0, REVEAL_DISTANCE],
      outputRange: [1, 0, 1],
      extrapolate: 'clamp',
    });
    const revealY = pan.y.interpolate({
      inputRange: [-REVEAL_DISTANCE, 0, REVEAL_DISTANCE],
      outputRange: [1, 0, 1],
      extrapolate: 'clamp',
    });
    const reveal = Animated.add(revealX, revealY);
    const peekScale = reveal.interpolate({
      inputRange: [0, 1],
      outputRange: [0.95, 1],
      extrapolate: 'clamp',
    });
    const peekTranslate = reveal.interpolate({
      inputRange: [0, 1],
      outputRange: [14, 0],
      extrapolate: 'clamp',
    });
    const peekOpacity = reveal.interpolate({
      inputRange: [0, 1],
      outputRange: [0.5, 1],
      extrapolate: 'clamp',
    });

    return (
      <View style={[styles.stack, styles.webNoOverscroll]}>
        {next && (
          <Animated.View
            style={[
              styles.cardWrap,
              {
                opacity: peekOpacity,
                transform: [{ scale: peekScale }, { translateY: peekTranslate }],
              },
            ]}
            pointerEvents="none"
          >
            <BierhoppenCard card={next} />
          </Animated.View>
        )}

        <Animated.View
          {...responder.panHandlers}
          style={[
            styles.cardWrap,
            styles.webNoSelect,
            {
              opacity: fade,
              transform: [
                { translateX: pan.x },
                { translateY: pan.y },
                { rotate },
              ],
            },
          ]}
        >
          <BierhoppenCard
            card={top}
            actions={{
              isFavorite: props.favoriteIds.has(top.product_id) || top.is_favorite,
              favoriteBusy: props.busyFavoriteIds.has(top.product_id),
              onToggleFavorite: () => props.onToggleFavorite(top),
              onOrder: () => props.onOrder(top),
              onShare: () => props.onShare(top),
              canOrder: !!top.cart_url,
            }}
          />

          {/* Drag feedback: a wash of colour plus a corner stamp. */}
          <Animated.View
            pointerEvents="none"
            style={[styles.glow, styles.glowLike, { opacity: likeOpacity }]}
          />
          <Animated.View
            pointerEvents="none"
            style={[styles.glow, styles.glowNope, { opacity: nopeOpacity }]}
          />
          <Animated.View
            pointerEvents="none"
            style={[styles.stamp, styles.stampLike, { opacity: likeOpacity }]}
          >
            <Text style={[styles.stampText, styles.stampTextLike]}>
              {t('swipe.stampLike')}
            </Text>
          </Animated.View>
          <Animated.View
            pointerEvents="none"
            style={[styles.stamp, styles.stampNope, { opacity: nopeOpacity }]}
          >
            <Text style={[styles.stampText, styles.stampTextNope]}>
              {t('swipe.stampNope')}
            </Text>
          </Animated.View>
        </Animated.View>
      </View>
    );
  }
);

/** The three controls under the deck. Buttons are the primary interface. */
export function BierhoppenControls({
  onDislike,
  onSkip,
  onLike,
  disabled,
}: {
  onDislike: () => void;
  onSkip: () => void;
  onLike: () => void;
  disabled?: boolean;
}) {
  return (
    <View style={styles.controls}>
      <Pressable
        onPress={onDislike}
        disabled={disabled}
        accessibilityLabel={t('swipe.dislike')}
        style={({ pressed }) => [
          styles.control,
          styles.controlDislike,
          pressed && styles.controlPressed,
          disabled && styles.controlDisabled,
        ]}
      >
        <Ionicons name="close" size={28} color={colors.error} />
      </Pressable>

      <Pressable
        onPress={onSkip}
        disabled={disabled}
        accessibilityLabel={t('swipe.skip')}
        style={({ pressed }) => [
          styles.skipControl,
          pressed && styles.controlPressed,
          disabled && styles.controlDisabled,
        ]}
      >
        <Text style={styles.skipText}>{t('swipe.skip')}</Text>
      </Pressable>

      <Pressable
        onPress={onLike}
        disabled={disabled}
        accessibilityLabel={t('swipe.like')}
        style={({ pressed }) => [
          styles.control,
          styles.controlLike,
          pressed && styles.controlPressed,
          disabled && styles.controlDisabled,
        ]}
      >
        <Ionicons name="heart" size={26} color={colors.success} />
      </Pressable>
    </View>
  );
}

const styles = StyleSheet.create({
  stack: {
    flex: 1,
    // Low enough that the smallest supported viewport (iPhone SE, header +
    // controls + hint) still fits without the non-scrolling screen clipping.
    minHeight: 300,
  },
  cardWrap: {
    ...StyleSheet.absoluteFillObject,
    borderRadius: borderRadius.lg,
    overflow: 'hidden',
    backgroundColor: colors.surface,
  },
  face: {
    flex: 1,
    backgroundColor: colors.surface,
  },
  image: {
    width: '100%',
    height: '55%',
    // The letterbox behind a non-square photo is a recessed surface, never
    // black — same warm scale as the rest of the app.
    backgroundColor: colors.surfaceLow,
  },
  imagePlaceholder: {
    alignItems: 'center',
    justifyContent: 'center',
  },
  body: {
    flex: 1,
    padding: spacing.md,
  },
  title: {
    fontFamily: fonts.heading,
    fontSize: 20,
    lineHeight: 25,
    letterSpacing: 0.4,
    color: colors.text,
  },
  vendor: {
    fontFamily: fonts.serif,
    fontSize: 15,
    color: colors.textMuted,
    marginTop: 1,
  },
  chipRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 6,
    marginTop: spacing.sm,
  },
  chip: {
    backgroundColor: colors.surfaceHigh,
    borderRadius: 10,
    paddingHorizontal: 9,
    paddingVertical: 4,
    maxWidth: 170,
  },
  chipText: {
    fontSize: 12,
    color: colors.textMuted,
  },
  statRow: {
    flexDirection: 'row',
    alignItems: 'baseline',
    justifyContent: 'space-between',
    gap: spacing.sm,
    marginTop: spacing.sm,
  },
  price: {
    fontFamily: fonts.headingBold,
    fontSize: 22,
    letterSpacing: 0.4,
    color: colors.primary,
  },
  rating: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
  },
  ratingText: {
    fontFamily: fonts.heading,
    fontSize: 14,
    color: colors.text,
  },
  checkins: {
    fontSize: 12,
    color: colors.textMuted,
  },
  description: {
    fontFamily: fonts.serif,
    fontSize: 15,
    lineHeight: 21,
    color: colors.textMuted,
    marginTop: spacing.sm,
  },
  spacer: {
    flex: 1,
    minHeight: spacing.sm,
  },
  actionRow: {
    flexDirection: 'row',
    gap: spacing.sm,
    marginTop: spacing.sm,
  },
  actionChip: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 5,
    backgroundColor: colors.surfaceHigh,
    borderRadius: borderRadius.pill,
    paddingHorizontal: 11,
    paddingVertical: 7,
  },
  actionChipPrimary: {
    backgroundColor: colors.primary + '1A',
  },
  actionChipPressed: {
    opacity: 0.7,
  },
  actionChipBusy: {
    opacity: 0.5,
  },
  actionChipText: {
    fontFamily: fonts.heading,
    fontSize: 11,
    letterSpacing: 0.6,
    textTransform: 'uppercase',
    color: colors.textMuted,
  },
  actionChipTextPrimary: {
    color: colors.primary,
  },
  glow: {
    ...StyleSheet.absoluteFillObject,
  },
  glowLike: {
    backgroundColor: colors.success + '26',
  },
  glowNope: {
    backgroundColor: colors.error + '26',
  },
  stamp: {
    position: 'absolute',
    top: spacing.md,
    borderWidth: 3,
    borderRadius: borderRadius.sm,
    paddingHorizontal: 10,
    paddingVertical: 4,
    backgroundColor: 'rgba(12, 10, 8, 0.45)',
  },
  stampLike: {
    left: spacing.md,
    borderColor: colors.success,
    transform: [{ rotate: '-12deg' }],
  },
  stampNope: {
    right: spacing.md,
    borderColor: colors.error,
    transform: [{ rotate: '12deg' }],
  },
  stampText: {
    fontFamily: fonts.headingBold,
    fontSize: 22,
    letterSpacing: 2,
    textTransform: 'uppercase',
  },
  stampTextLike: {
    color: colors.success,
  },
  stampTextNope: {
    color: colors.error,
  },
  controls: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: spacing.md,
    paddingTop: spacing.md,
  },
  control: {
    width: 62,
    height: 62,
    borderRadius: 31,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: colors.surfaceHigh,
    borderWidth: 1,
    ...(Platform.OS === 'web' ? ({ cursor: 'pointer' } as any) : {}),
  },
  controlDislike: {
    borderColor: colors.error + '55',
  },
  controlLike: {
    borderColor: colors.success + '55',
  },
  skipControl: {
    paddingHorizontal: spacing.md,
    paddingVertical: 13,
    borderRadius: borderRadius.pill,
    backgroundColor: colors.surface,
    ...(Platform.OS === 'web' ? ({ cursor: 'pointer' } as any) : {}),
  },
  skipText: {
    fontFamily: fonts.heading,
    fontSize: 12,
    letterSpacing: 0.8,
    textTransform: 'uppercase',
    color: colors.textMuted,
  },
  controlPressed: {
    opacity: 0.75,
    transform: [{ scale: 0.96 }],
  },
  controlDisabled: {
    opacity: 0.4,
  },
  // Dragging must not start a text selection or an HTML image drag, and a
  // horizontal drag must not become an iOS Safari rubber-band / pull-to-
  // refresh: the deck screen does not scroll, so the card owns all touches.
  webNoSelect: {
    ...(Platform.OS === 'web'
      ? ({ userSelect: 'none', cursor: 'grab', touchAction: 'none' } as any)
      : {}),
  } as any,
  webNoOverscroll: {
    ...(Platform.OS === 'web'
      ? ({ overscrollBehavior: 'none', touchAction: 'none' } as any)
      : {}),
  } as any,
});
