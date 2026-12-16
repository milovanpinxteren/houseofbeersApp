import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from 'react';
import {
  Animated,
  Easing,
  GestureResponderEvent,
  Image,
  LayoutChangeEvent,
  Linking,
  PanResponder,
  Platform,
  Pressable,
  ScrollView,
  Share,
  StyleSheet,
  Text,
  useWindowDimensions,
  View,
} from 'react-native';
import { LinearGradient } from 'expo-linear-gradient';
import { Ionicons } from '@expo/vector-icons';
import * as Haptics from 'expo-haptics';
import { t } from '../i18n';
import { colors, spacing, borderRadius, fonts } from '../theme/colors';
import { DeckGift, SwipeCard, SwipeVerdict } from '../api/swipe';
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
 * WEB ONLY height override for the card stack. The base layout (below) gives
 * the stack `flex: 1` plus a `minHeight` floor so it fills whatever vertical
 * space the surrounding chrome (nav header, tab bar, the guest funnel's own
 * progress/exit row) leaves — that is exactly the bug on a short desktop
 * browser window: the floor only stops the card shrinking too far, nothing
 * stops it GROWING to fill nearly the whole window when the chrome above it
 * is short, which pushes the card's own bottom-anchored verdict-button row
 * toward (or past) the fold with no scroll affordance to reach it. Native
 * keeps the original pure-flex sizing untouched — RN's own layout there is
 * reliably bounded and the smallest supported device was already tuned
 * against `minHeight` alone (see the comment on `styles.stack`).
 *
 * We used to derive the height from a flat "chrome reserve" subtracted from
 * the window height. On a tall, narrow mobile-web viewport that guessed low
 * — the card ended up small and floating above a half-empty screen, photo
 * squeezed into the top third. Both consumer screens (the guest swipe stage
 * and the member deck screen) now wrap the stack in a `flex: 1` View that
 * measures its OWN height via `onLayout` (i.e. the real remaining space
 * after the header/progress row above and the hint line below) and hand it
 * down as `availableHeight`. The stack then simply uses as much of that
 * space as it can:
 *
 *   height = max(FLOOR, min(availableHeight, stackWidth * ASPECT_CAP))
 *
 * `stackWidth` is the stack's own measured width (falling back to the
 * window width capped at the screen's `maxContentWidth`, 520, before the
 * first layout pass). The aspect cap keeps a wide desktop window from
 * stretching the card absurdly tall; on a phone-shaped viewport
 * `availableHeight` is almost always the binding constraint, so the photo
 * gets nearly the whole screen back. `availableHeight` is not known on the
 * very first render (the measuring View hasn't laid out yet) — rather than
 * flash at height 0, that one frame falls back to the old window-math
 * (reserve + ceiling), which is close enough for an instant before the real
 * measurement arrives.
 */
const WEB_STACK_MIN_HEIGHT = 300;
const WEB_STACK_ASPECT_CAP = 1.55;
const WEB_STACK_MAX_CONTENT_WIDTH = 520;
/** Pre-measurement fallback only (see above) — not used once `availableHeight` arrives. */
const WEB_STACK_FALLBACK_CHROME_RESERVE = 240;
const WEB_STACK_FALLBACK_MAX_HEIGHT = 680;

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

/**
 * Tap-to-cycle photo zones: a tap right of this fraction of the card's
 * width advances to the next image, left of it goes back — the Tinder/IG
 * Stories split (right side bigger, since "next" is the common gesture).
 */
const IMAGE_TAP_SPLIT = 0.4;
/** Above this travel (px) a touch is a drag, not a tap. Matches the drag
 *  activation offset so the two thresholds never disagree. */
const TAP_MAX_MOVEMENT = ACTIVATE_OFFSET;
/** Above this duration (ms) a touch is a long-press, not a tap. */
const TAP_MAX_DURATION_MS = 400;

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

/**
 * A card's photos, featured first. `image_urls` is the multi-photo field;
 * `image_url` is the single-photo fallback for older cached payloads or a
 * card with exactly one photo. Never returns a mix of the two.
 */
export function cardImages(card: SwipeCard): string[] {
  if (card.image_urls && card.image_urls.length > 0) return card.image_urls;
  return card.image_url ? [card.image_url] : [];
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
  /**
   * Hides just the favorite icon from the rail — share/order stay put. Used
   * for the guest funnel, which has no favorites list for an anonymous
   * visitor but still offers share + order.
   */
  hideFavorite?: boolean;
}

/**
 * Icon-only action circle (Bewaar/Deel/Bestellen) — compact enough to share
 * one row with price + rating, keeping the text block short so the photo
 * stays the hero. The label lives on accessibilityLabel.
 */
function IconAction({
  icon,
  label,
  onPress,
  disabled,
  tint,
}: {
  icon: string;
  label: string;
  onPress: () => void;
  disabled?: boolean;
  tint?: string;
}) {
  return (
    <Pressable
      onPress={onPress}
      disabled={disabled}
      hitSlop={6}
      accessibilityLabel={label}
      style={({ pressed }) => [
        styles.iconAction,
        pressed && { opacity: 0.7 },
        disabled && { opacity: 0.5 },
      ]}
    >
      <Ionicons name={icon as any} size={18} color={tint || 'rgba(245, 239, 228, 0.9)'} />
    </Pressable>
  );
}

/**
 * The gift card's face — deliberately NOT photo-based: a warm brand-accent
 * panel (gift icon + title + body in the editorial serif), no price,
 * rating, photo carousel, or ⓘ/favorite/share/order affordances. Rendered
 * INSTEAD of the normal beer face whenever `card._gift` is set (see
 * `BierhoppenCard` below) — the stack's drag/fling/flash machinery and the
 * floating controls are completely untouched, only the face differs.
 */
function GiftFace({ gift }: { gift: DeckGift }) {
  return (
    <View style={styles.giftFace}>
      <LinearGradient
        colors={[colors.surfaceHigh, colors.surface]}
        style={StyleSheet.absoluteFill}
        pointerEvents="none"
      />
      <View style={styles.giftContent}>
        <View style={styles.giftIconWrap}>
          <Ionicons name="gift-outline" size={48} color={colors.primary} />
        </View>
        <Text style={styles.giftTitle}>{gift.title}</Text>
        {!!gift.body && <Text style={styles.giftBody}>{gift.body}</Text>}
        {!!gift.terms_url && (
          <Pressable
            onPress={() =>
              Linking.openURL(gift.terms_url!).catch((err) =>
                console.log('[Bierhoppen] Gift terms link error:', err)
              )
            }
            hitSlop={10}
            style={({ pressed }) => [styles.giftTermsLink, pressed && { opacity: 0.7 }]}
          >
            <Text style={styles.giftTermsLinkText}>{t('swipe.giftTerms')}</Text>
          </Pressable>
        )}
      </View>
    </View>
  );
}

/**
 * The card face: the product photo full-bleed as the BACKGROUND, a warm
 * near-black gradient scrim over the lower half, and all content anchored to
 * the bottom over that scrim (Tinder idiom). The description is NOT on the
 * face — it lives behind the ⓘ button (`onInfo`), which the stack renders as
 * a bottom-sheet overlay. Used as the top card and (static, dimmed) as the
 * peek behind it; the peek passes neither actions nor onInfo.
 *
 * A gift card (`card._gift` set) renders `GiftFace` instead — same
 * component, same stack, so the drag/fling/flash gesture never has to know
 * the difference.
 */
export function BierhoppenCard({
  card,
  actions,
  onInfo,
  overlayHint,
  contentOpacity,
}: {
  card: SwipeCard;
  actions?: CardActionProps;
  /** Opens the description overlay. Omit (peek card) to hide the ⓘ. */
  onInfo?: () => void;
  /**
   * Press-and-hold "peek at the label": the stack drives this Animated
   * value to ~0 while the card is held so the title/meta block and its
   * scrim stop covering the bottle label, and back to 1 on release. The
   * peek card never receives it.
   */
  contentOpacity?: Animated.Value;
  /**
   * Optional translucent pill over the lower photo area, above the
   * title/text block — the guest funnel's "swipe at least 5" hint used to
   * live in a header line; it now lives here instead so the header can
   * stay slim. The stack only ever passes this to the TOP card (the peek
   * card behind never receives it), and it is omitted entirely once the
   * hint no longer applies — there is no replacement text, the pill just
   * disappears.
   */
  overlayHint?: string;
}) {
  if (card._gift) {
    return <GiftFace gift={card._gift} />;
  }

  const rating = card.untappd_rating;
  const images = cardImages(card);
  // Only the top/interactive card (the one with onInfo wired up) cycles
  // photos by tap — the peek card behind is static and dimmed anyway.
  const interactive = !!onInfo;

  const [imageIndex, setImageIndex] = useState(0);
  // A fresh card (new product_id) always starts on its featured photo —
  // never on whatever index the PREVIOUS card was showing.
  useEffect(() => {
    setImageIndex(0);
  }, [card.product_id]);

  const touchStart = useRef<{ x: number; y: number; t: number } | null>(null);

  function handleTouchStart(e: GestureResponderEvent) {
    const { pageX, pageY } = e.nativeEvent;
    touchStart.current = { x: pageX, y: pageY, t: Date.now() };
  }

  function handleTouchCancel() {
    touchStart.current = null;
  }

  function handleTouchEnd(direction: 'prev' | 'next', e: GestureResponderEvent) {
    const start = touchStart.current;
    touchStart.current = null;
    if (!start) return;
    const { pageX, pageY } = e.nativeEvent;
    const dx = pageX - start.x;
    const dy = pageY - start.y;
    const dt = Date.now() - start.t;
    // A real drag/long-press is not a tap — the PanResponder on the
    // container handles those (and, past the activation offset, steals the
    // gesture before it ever reaches here).
    if (Math.abs(dx) > TAP_MAX_MOVEMENT || Math.abs(dy) > TAP_MAX_MOVEMENT) return;
    if (dt > TAP_MAX_DURATION_MS) return;
    setImageIndex((i) => {
      if (direction === 'prev') return Math.max(0, i - 1);
      return Math.min(images.length - 1, i + 1);
    });
  }

  const activeImage = images[imageIndex] ?? images[0];

  return (
    <View style={styles.face}>
      {activeImage ? (
        <Image
          source={{ uri: shopifyImage(activeImage, IMAGE_WIDTH.card) }}
          style={StyleSheet.absoluteFill}
          resizeMode="cover"
        />
      ) : (
        <View style={[StyleSheet.absoluteFill, styles.imagePlaceholder]}>
          <Ionicons name="beer-outline" size={44} color={colors.textMuted} />
        </View>
      )}

      {/* Micro-scrim up top so the LEKKER/NEE stamps stay readable on a
          bright photo; the big scrim below carries all the text. Both are
          the brand's warm near-black (#0c0a08), never pure black. */}
      <LinearGradient
        colors={['rgba(12,10,8,0.45)', 'rgba(12,10,8,0)']}
        style={styles.topScrim}
        pointerEvents="none"
      />
      {/* Scrim + text fade together on press-and-hold (contentOpacity, set
          by the stack): the title/meta often sits exactly over the bottle
          label, and holding the card is the natural "let me see the label"
          gesture. */}
      <Animated.View
        style={[StyleSheet.absoluteFill, { opacity: contentOpacity ?? 1 }]}
        pointerEvents="none"
      >
        <LinearGradient
          colors={['rgba(12,10,8,0)', 'rgba(12,10,8,0.62)', 'rgba(12,10,8,0.96)']}
          locations={[0, 0.4, 1]}
          style={styles.bottomScrim}
          pointerEvents="none"
        />
      </Animated.View>

      {/* Tap-to-cycle hit area: TWO fixed zones (left = prev, right = next)
          via flex, not a single zone with coordinate math — on
          react-native-web, synthesized touch events leave
          `nativeEvent.locationX` unreliable/undefined, so a ratio computed
          from it is NaN and always resolves to "next". Each zone's
          direction is baked into its handler via a closure instead. Plain
          touch handlers, NOT a Pressable/Touchable: a Touchable here would
          negotiate its own responder and compete with the stack's
          PanResponder for the drag gesture; plain onTouchStart/onTouchEnd
          just observe the same touch stream the PanResponder already
          arbitrates (onStartShouldSetPanResponder is false there, so taps
          always reach this layer, and a real drag past the activation
          offset gets captured away before a tap would ever fire). Sits
          below the ⓘ / rail / controls (no zIndex, they have one) so those
          keep first claim on their own small hit areas. */}
      {interactive && images.length > 1 && (
        <View style={styles.tapZones}>
          <View
            style={{ flex: IMAGE_TAP_SPLIT }}
            onTouchStart={handleTouchStart}
            onTouchEnd={(e) => handleTouchEnd('prev', e)}
            onTouchCancel={handleTouchCancel}
          />
          <View
            style={{ flex: 1 - IMAGE_TAP_SPLIT }}
            onTouchStart={handleTouchStart}
            onTouchEnd={(e) => handleTouchEnd('next', e)}
            onTouchCancel={handleTouchCancel}
          />
        </View>
      )}

      {/* Tinder-style segment indicator — one thin bar per photo, the
          active one lit. Purely decorative (pointerEvents none) and inset
          from the right so it never visually fights the ⓘ button. */}
      {images.length > 1 && (
        <View style={styles.segmentRow} pointerEvents="none">
          {images.map((uri, index) => (
            <View
              key={uri + index}
              style={[styles.segmentBar, index === imageIndex && styles.segmentBarActive]}
            />
          ))}
        </View>
      )}

      {/* ⓘ in the card's top-right corner (Milo), clear of the content block;
          the NOPE stamp is nudged down so the two never collide. */}
      {(!!card.description || (card.description_items?.length ?? 0) > 0) && onInfo && (
        <Pressable
          onPress={onInfo}
          hitSlop={10}
          accessibilityLabel={t('swipe.infoLabel')}
          style={({ pressed }) => [styles.infoButton, pressed && { opacity: 0.7 }]}
        >
          <Ionicons name="information" size={17} color={colors.text} />
        </Pressable>
      )}

      {/* Swipe-count hint pill (guest funnel only) — lower photo area,
          clear of the title/text block beneath it. Never intercepts
          touches; disappears outright once `overlayHint` is omitted. */}
      {!!overlayHint && (
        <Animated.View
          style={[styles.overlayHintWrap, { opacity: contentOpacity ?? 1 }]}
          pointerEvents="none"
        >
          <View style={styles.overlayHintPill}>
            <Text style={styles.overlayHintText}>{overlayHint}</Text>
          </View>
        </Animated.View>
      )}

      {/* Compact content block: title plus ONE combined line — meta text
          flex-shrinks with an ellipsis while price and rating stay pinned
          on the right, so they never truncate at 390px. */}
      <Animated.View
        style={[styles.content, { opacity: contentOpacity ?? 1 }]}
        pointerEvents="box-none"
      >
        <Text style={styles.title} numberOfLines={2}>
          {card.title}
        </Text>
        {/* The meta facts are what a member judges a beer on — they WRAP,
            never ellipsize (Milo, round 5). Titles may clamp; facts not. */}
        <Text style={styles.metaLine}>
          {[
            card.vendor,
            card.style,
            card.abv != null ? `${card.abv}%` : null,
            card.volume,
            card.country,
          ]
            .filter(Boolean)
            .join(' · ')}
        </Text>
        <View style={styles.priceRow}>
          {!!priceLabel(card.price) && (
            <Text style={styles.price}>{priceLabel(card.price)}</Text>
          )}
          {rating != null && (
            <View style={styles.rating}>
              <Ionicons name="star" size={12} color={colors.primary} />
              <Text style={styles.ratingText}>{rating.toFixed(2)}</Text>
            </View>
          )}
        </View>
      </Animated.View>

      {/* Reels-style action rail on the card's right edge — between the ⓘ
          up top and the swipe controls down below, over the photo. */}
      {actions && (
        <View style={styles.rail} pointerEvents="box-none">
          {!actions.hideFavorite && (
            <IconAction
              icon={actions.isFavorite ? 'heart' : 'heart-outline'}
              label={t(actions.isFavorite ? 'swipe.unfavorite' : 'swipe.favorite')}
              onPress={actions.onToggleFavorite}
              disabled={actions.favoriteBusy}
              tint={actions.isFavorite ? colors.secondary : undefined}
            />
          )}
          {canShareBeer() && (
            <IconAction
              icon="share-social-outline"
              label={t('swipe.share')}
              onPress={actions.onShare}
            />
          )}
          {actions.canOrder !== false && (
            <IconAction
              icon="cart-outline"
              label={t('swipe.order')}
              onPress={actions.onOrder}
              tint={colors.primary}
            />
          )}
        </View>
      )}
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
  /**
   * Hides the favorite/share/order action rail entirely. Kept for backward
   * compatibility — the guest funnel now uses `hideFavorite` below instead,
   * since it DOES have share + order (see `hideFavorite`). The callbacks
   * stay required props either way; this is purely additive and the member
   * screen (which never sets either flag) is unaffected.
   */
  hideActions?: boolean;
  /**
   * Hides just the favorite button from the rail while keeping share/order
   * live — the guest funnel's shape: no favorites list for an anonymous
   * visitor, but a beer can still be shared and (when `cart_url` is set)
   * ordered straight from the card.
   */
  hideFavorite?: boolean;
  /**
   * WEB ONLY. The real vertical space the host screen has left for the
   * stack, measured by the host via `onLayout` on a `flex: 1` wrapper
   * around this component (see the sizing comment above). Omit while that
   * measurement is not yet available — the stack falls back to the old
   * window-math for that one frame rather than flashing to height 0.
   */
  availableHeight?: number;
  /**
   * Translucent hint pill over the TOP card's lower photo area — see the
   * prop of the same name on `BierhoppenCard`. Omit for no pill (the
   * member deck screen never sets this, so it is pixel-identical).
   */
  overlayHint?: string;
}

/**
 * The draggable stack: the top card plus the next one peeking behind it.
 * Exposes `swipe(verdict)` so the buttons under the deck drive the exact
 * same animation path as a drag release.
 */
export const BierhoppenCardStack = forwardRef<BierhoppenStackHandle, StackProps>(
  function BierhoppenCardStack(props, ref) {
    const { width, height } = useWindowDimensions();
    // The stack's own measured width (web only) — preferred over the window
    // width because the host screen's ContentColumn already caps it at
    // maxContentWidth on desktop. Null until the first layout pass.
    const [measuredWidth, setMeasuredWidth] = useState<number | null>(null);
    function handleStackLayout(e: LayoutChangeEvent) {
      if (Platform.OS !== 'web') return;
      const w = e.nativeEvent.layout.width;
      if (w > 0) setMeasuredWidth(w);
    }
    // See WEB_STACK_* above — only web gets an explicit, measured height;
    // native keeps relying on flex:1 + minHeight alone.
    // The aspect cap exists ONLY to keep a wide desktop window from
    // stretching the card absurdly tall. On a PORTRAIT viewport (phone web)
    // it must NOT bind: width*1.55 lands well short of a tall screen,
    // leaving the bottom half empty — there the card runs down to its
    // small bottom margin instead (PO feedback 2026-12-15).
    const isPortraitViewport = height > width;
    const webStackHeight =
      props.availableHeight != null
        ? Math.max(
            WEB_STACK_MIN_HEIGHT,
            isPortraitViewport
              ? props.availableHeight
              : Math.min(
                  props.availableHeight,
                  (measuredWidth ?? Math.min(width, WEB_STACK_MAX_CONTENT_WIDTH)) *
                    WEB_STACK_ASPECT_CAP
                )
          )
        : clamp(
            height - WEB_STACK_FALLBACK_CHROME_RESERVE,
            WEB_STACK_MIN_HEIGHT,
            WEB_STACK_FALLBACK_MAX_HEIGHT
          );
    // GOTCHA (found live 2026-12-15): `flex: 0` + `height` is NOT enough on
    // react-native-web — it compiles to CSS `flex: 0 1 0%`, and on the
    // column axis flex-basis 0% BEATS the height property, so a collapsed
    // parent squashed the card to its 300px floor no matter what height we
    // computed (inline style said 599px, rendered box was 300px). The
    // explicit flexBasis (plus shrink 0) is what actually makes the
    // computed height stick.
    const stackSizeStyle =
      Platform.OS === 'web'
        ? {
            flexGrow: 0,
            flexShrink: 0,
            flexBasis: webStackHeight,
            height: webStackHeight,
          }
        : null;
    const pan = useRef(new Animated.ValueXY({ x: 0, y: 0 })).current;
    const fade = useRef(new Animated.Value(1)).current;
    const animating = useRef(false);

    // Post-commit verdict flash (item 4): a second, lingering colour wash
    // that starts once a swipe actually commits (drag release OR a button
    // tap) and fades out over ~450ms, independent of the exit animation —
    // it lives on the STACK container, not the exiting card, so it stays in
    // place while the card flies off and the next one slides up. One shared
    // Animated.Value, reset on every commit so a rapid second swipe simply
    // restarts the flash instead of queuing. Deliberately subtle (PO:
    // "too flashy, less screaming") — peak opacity 0.10, and a slow
    // breathe-in/breathe-out envelope (~260ms up, ~950ms down).
    const flash = useRef(new Animated.Value(0)).current;
    const [flashColor, setFlashColor] = useState<string>(colors.success);

    // Press-and-hold "peek at the label" (PO 2026-12-15): after a short
    // hold threshold (so ordinary taps never flicker the text), the top
    // card's title/meta block + scrim fade to near-zero until release —
    // the text often sits exactly over the bottle label. Driven here on
    // the container's plain touch handlers (NOT the PanResponder: grant
    // only fires once a real drag passes the activation offset, while a
    // motionless hold must fade too).
    const holdFade = useRef(new Animated.Value(1)).current;
    const holdTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
    const HOLD_FADE_DELAY_MS = 150;
    function handleHoldStart() {
      // Peek-at-the-label exists to reveal the bottle label under the
      // title/meta block — a gift card has neither, so holding it does
      // nothing (spec: disable hold-to-peek for gift cards).
      if (latest.current.props.cards[0]?._gift) return;
      if (holdTimer.current) clearTimeout(holdTimer.current);
      holdTimer.current = setTimeout(() => {
        Animated.timing(holdFade, {
          toValue: 0.05,
          duration: 220,
          easing: Easing.out(Easing.quad),
          useNativeDriver: FLASH_NATIVE_DRIVER,
        }).start();
      }, HOLD_FADE_DELAY_MS);
    }
    function handleHoldEnd() {
      if (holdTimer.current) {
        clearTimeout(holdTimer.current);
        holdTimer.current = null;
      }
      Animated.timing(holdFade, {
        toValue: 1,
        duration: 260,
        easing: Easing.out(Easing.quad),
        useNativeDriver: FLASH_NATIVE_DRIVER,
      }).start();
    }
    // react-native-web has no native driver; native platforms can run this
    // opacity-only animation on it since (unlike `pan`) nothing here is fed
    // by PanResponder's Animated.event.
    const FLASH_NATIVE_DRIVER = Platform.OS !== 'web';
    function flashVerdict(verdict: SwipeVerdict) {
      const color =
        verdict === 'like'
          ? colors.success
          : verdict === 'dislike'
          ? colors.error
          : colors.textMuted;
      setFlashColor(color);
      flash.stopAnimation();
      flash.setValue(0);
      // PO-tuned 2026-12-15: the AMOUNT of colour (0.10) is right, but it
      // should breathe, not pop — a slow swell in and a long ease out.
      Animated.sequence([
        Animated.timing(flash, {
          toValue: 0.1,
          duration: 260,
          easing: Easing.inOut(Easing.quad),
          useNativeDriver: FLASH_NATIVE_DRIVER,
        }),
        Animated.timing(flash, {
          toValue: 0,
          duration: 950,
          easing: Easing.out(Easing.quad),
          useNativeDriver: FLASH_NATIVE_DRIVER,
        }),
      ]).start();
    }

    // Description overlay. While it is open every swipe path is blocked —
    // drags (shouldDrag), buttons and flicks (the imperative handle) alike.
    // Mirrored into a ref because the PanResponder closures are created once.
    const [infoOpen, setInfoOpen] = useState(false);
    const infoOpenRef = useRef(false);
    infoOpenRef.current = infoOpen;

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
      flashVerdict(verdict);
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
      if (animating.current || infoOpenRef.current) return false;
      if (!latest.current.props.cards.length) return false;
      // Horizontal-dominant and past the activation offset, so a vertical
      // move never gets hijacked by the card.
      return Math.abs(dx) > ACTIVATE_OFFSET && Math.abs(dx) > Math.abs(dy);
    }

    // Buttons take exactly the same path as a drag release, so tapping never
    // feels like the cheap route. Used by the floating controls on the card
    // AND still exposed on the imperative handle.
    function triggerSwipe(verdict: SwipeVerdict) {
      if (animating.current || infoOpenRef.current) return;
      const { exitX } = latest.current;
      if (verdict === 'like') commitRef.current('like', exitX, -40);
      else if (verdict === 'dislike') commitRef.current('dislike', -exitX, -40);
      // Skip has no direction: it lifts out of the stack.
      else commitRef.current('skip', 0, -420);
    }

    useImperativeHandle(ref, () => ({ swipe: triggerSwipe }));

    const [top, next] = props.cards;
    if (!top) return null;
    // A gift card: no ⓘ, no favorite/share/order rail, no skip button, and
    // the like/dislike controls relabel to claim/decline. The drag/fling
    // mechanics below are completely unaware of this — only what gets
    // rendered around them changes.
    const topIsGift = !!top._gift;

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
      // The pan handlers live on the CONTAINER, not the card: the controls
      // and the ⓘ float over the photo, and a drag that starts on one of
      // them must still move the card. Capture only engages past the
      // horizontal activation offset, so plain taps reach every button.
      <View
        style={[styles.stack, styles.webNoOverscroll, stackSizeStyle]}
        onLayout={handleStackLayout}
        onTouchStart={handleHoldStart}
        onTouchEnd={handleHoldEnd}
        onTouchCancel={handleHoldEnd}
        {...responder.panHandlers}
      >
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
            onInfo={topIsGift ? undefined : () => setInfoOpen(true)}
            overlayHint={topIsGift ? undefined : props.overlayHint}
            contentOpacity={holdFade}
            actions={
              props.hideActions || topIsGift
                ? undefined
                : {
                    isFavorite: props.favoriteIds.has(top.product_id) || top.is_favorite,
                    favoriteBusy: props.busyFavoriteIds.has(top.product_id),
                    onToggleFavorite: () => props.onToggleFavorite(top),
                    onOrder: () => props.onOrder(top),
                    onShare: () => props.onShare(top),
                    canOrder: !!top.cart_url,
                    hideFavorite: props.hideFavorite,
                  }
            }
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
              {t(topIsGift ? 'swipe.giftStampClaim' : 'swipe.stampLike')}
            </Text>
          </Animated.View>
          <Animated.View
            pointerEvents="none"
            style={[styles.stamp, styles.stampNope, { opacity: nopeOpacity }]}
          >
            <Text style={[styles.stampText, styles.stampTextNope]}>
              {t(topIsGift ? 'swipe.giftStampDecline' : 'swipe.stampNope')}
            </Text>
          </Animated.View>
        </Animated.View>

        {/* The three controls float INSIDE the card, over the photo's lower
            edge — the photo gets every freed pixel below the deck. box-none
            lets drags that start between the buttons fall through to the
            container's pan handlers. */}
        <View style={styles.controlsOverlay} pointerEvents="box-none">
          <Pressable
            onPress={() => triggerSwipe('dislike')}
            accessibilityLabel={t(topIsGift ? 'swipe.giftDecline' : 'swipe.dislike')}
            style={({ pressed }) => [
              styles.control,
              styles.controlDislike,
              pressed && styles.controlPressed,
            ]}
          >
            <Ionicons name="close" size={26} color={colors.error} />
          </Pressable>
          {/* A gift card has only two actions — no skip. */}
          {!topIsGift && (
            <Pressable
              onPress={() => triggerSwipe('skip')}
              accessibilityLabel={t('swipe.skip')}
              style={({ pressed }) => [styles.skipControl, pressed && styles.controlPressed]}
            >
              <Text style={styles.skipText}>{t('swipe.skip')}</Text>
            </Pressable>
          )}
          <Pressable
            onPress={() => triggerSwipe('like')}
            accessibilityLabel={t(topIsGift ? 'swipe.giftClaim' : 'swipe.like')}
            style={({ pressed }) => [
              styles.control,
              topIsGift ? styles.controlGift : styles.controlLike,
              pressed && styles.controlPressed,
            ]}
          >
            <Ionicons
              name={topIsGift ? 'gift' : 'heart'}
              size={24}
              color={topIsGift ? colors.primary : colors.success}
            />
          </Pressable>
        </View>

        {/* Description overlay — a lightweight bottom sheet inside the card
            area. The backdrop Pressable swallows every touch, so the deck
            cannot be dragged while reading (shouldDrag/swipe also guard). */}
        {!topIsGift && infoOpen && (!!top.description || (top.description_items?.length ?? 0) > 0) && (
          <View style={styles.infoOverlay}>
            <Pressable
              style={StyleSheet.absoluteFill}
              onPress={() => setInfoOpen(false)}
              accessibilityLabel={t('swipe.closeInfo')}
            />
            <View style={styles.infoPanel}>
              <View style={styles.infoHead}>
                <Text style={styles.infoTitle}>{t('swipe.aboutTitle')}</Text>
                <Pressable
                  onPress={() => setInfoOpen(false)}
                  hitSlop={10}
                  accessibilityLabel={t('swipe.closeInfo')}
                  style={({ pressed }) => pressed && { opacity: 0.7 }}
                >
                  <Ionicons name="close" size={20} color={colors.textMuted} />
                </Pressable>
              </View>
              <ScrollView style={styles.infoScroll} showsVerticalScrollIndicator={false}>
                {!!top.description && (
                  <Text style={styles.infoBody}>{top.description}</Text>
                )}
                {/* "Productdetails" bullets — parsed server-side from the
                    description's <ul>, rendered as a native list instead of
                    flattened prose (PO 2026-12-15). */}
                {(top.description_items?.length ?? 0) > 0 && (
                  <View style={styles.infoList}>
                    {top.description_items!.map((item, index) => (
                      <View key={index} style={styles.infoListRow}>
                        <Text style={styles.infoListBullet}>•</Text>
                        <Text style={styles.infoListText}>{item}</Text>
                      </View>
                    ))}
                  </View>
                )}
              </ScrollView>
            </View>
          </View>
        )}

        {/* Post-commit verdict flash (item 4) — sits on the STACK, above
            everything else, so it lingers in place while the swiped card
            flies out and the next one slides up underneath it. Never
            intercepts touches. */}
        <Animated.View
          pointerEvents="none"
          style={[styles.postSwipeFlash, { backgroundColor: flashColor, opacity: flash }]}
        />
      </View>
    );
  }
);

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
    // Behind the photo while it loads — recessed warm surface, never black.
    backgroundColor: colors.surfaceLow,
  },
  imagePlaceholder: {
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: colors.surfaceLow,
  },
  // Gift card face — see GiftFace above. No photo, so the panel is a flat
  // warm surface with a brand-accent border instead of a scrim.
  giftFace: {
    flex: 1,
    borderWidth: 1,
    borderColor: colors.primary + '40',
    borderRadius: borderRadius.lg,
    alignItems: 'center',
    justifyContent: 'center',
  },
  giftContent: {
    alignItems: 'center',
    paddingHorizontal: spacing.xl,
    gap: spacing.sm,
  },
  giftIconWrap: {
    width: 88,
    height: 88,
    borderRadius: 44,
    backgroundColor: colors.primary + '1a',
    borderWidth: 1,
    borderColor: colors.primary + '40',
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: spacing.xs,
  },
  giftTitle: {
    fontFamily: fonts.headingBold,
    fontSize: 24,
    lineHeight: 30,
    letterSpacing: 0.4,
    color: colors.text,
    textAlign: 'center',
  },
  giftBody: {
    fontFamily: fonts.serif,
    fontSize: 16,
    lineHeight: 23,
    color: colors.textMuted,
    textAlign: 'center',
  },
  giftTermsLink: {
    marginTop: spacing.sm,
  },
  giftTermsLinkText: {
    fontFamily: fonts.heading,
    fontSize: 12,
    letterSpacing: 0.5,
    textDecorationLine: 'underline',
    color: colors.primary,
  },
  topScrim: {
    position: 'absolute',
    top: 0,
    left: 0,
    right: 0,
    height: 96,
  },
  bottomScrim: {
    position: 'absolute',
    bottom: 0,
    left: 0,
    right: 0,
    height: '50%',
  },
  content: {
    position: 'absolute',
    left: 0,
    right: 0,
    padding: spacing.md,
    paddingBottom: spacing.sm,
    // The action rail owns the right edge of this band — title and meta
    // wrap/ellipsize before they ever run underneath it.
    paddingRight: 64,
    // Sits directly above the floating controls row.
    bottom: 58 + spacing.sm + 2,
  },
  title: {
    fontFamily: fonts.heading,
    fontSize: 16,
    lineHeight: 20,
    letterSpacing: 0.4,
    color: colors.text,
  },
  metaLine: {
    fontSize: 12,
    lineHeight: 16,
    color: 'rgba(245, 239, 228, 0.78)',
    marginTop: 3,
  },
  priceRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
    marginTop: 3,
  },
  // Near the TOP of the photo (PO 2026-12-15), just under the segment
  // indicator bars and clear of the ⓘ circle in the top-right corner.
  overlayHintWrap: {
    position: 'absolute',
    left: spacing.lg,
    right: spacing.lg,
    top: 44,
    alignItems: 'center',
  },
  overlayHintPill: {
    backgroundColor: 'rgba(12, 10, 8, 0.55)',
    borderRadius: borderRadius.pill,
    paddingHorizontal: spacing.md,
    paddingVertical: 6,
  },
  overlayHintText: {
    fontFamily: fonts.heading,
    fontSize: 12,
    letterSpacing: 0.3,
    color: 'rgba(245, 239, 228, 0.92)',
    textAlign: 'center',
  },
  tapZones: {
    ...StyleSheet.absoluteFillObject,
    flexDirection: 'row',
  },
  segmentRow: {
    position: 'absolute',
    top: spacing.xs,
    left: spacing.sm,
    // Clear of the 32px ⓘ circle (right: spacing.sm) plus a little air.
    right: spacing.sm + 32 + spacing.xs,
    flexDirection: 'row',
    gap: 4,
  },
  segmentBar: {
    flex: 1,
    height: 3,
    borderRadius: borderRadius.pill,
    backgroundColor: 'rgba(245, 239, 228, 0.3)',
  },
  segmentBarActive: {
    backgroundColor: colors.primary,
  },
  infoButton: {
    position: 'absolute',
    top: spacing.sm,
    right: spacing.sm,
    width: 32,
    height: 32,
    borderRadius: 16,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: 'rgba(12, 10, 8, 0.55)',
    borderWidth: 1,
    borderColor: 'rgba(245, 239, 228, 0.25)',
    zIndex: 2,
  },
  price: {
    fontFamily: fonts.headingBold,
    fontSize: 16,
    letterSpacing: 0.4,
    color: colors.primary,
  },
  rating: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 3,
  },
  ratingText: {
    fontFamily: fonts.heading,
    fontSize: 13,
    color: colors.text,
  },
  rail: {
    position: 'absolute',
    right: spacing.sm,
    // Alongside the title/meta band (whose right edge is kept free via the
    // content block's paddingRight), ending just above the controls row.
    bottom: 58 + spacing.sm + 8,
    gap: 8,
    zIndex: 2,
  },
  iconAction: {
    width: 44,
    height: 44,
    borderRadius: 22,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: 'rgba(12, 10, 8, 0.55)',
    borderWidth: 1,
    borderColor: 'rgba(245, 239, 228, 0.22)',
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
  postSwipeFlash: {
    ...StyleSheet.absoluteFillObject,
    borderRadius: borderRadius.lg,
  },
  stamp: {
    position: 'absolute',
    // Below the top corners: the ⓘ owns the top-right, and symmetric is
    // calmer than one dropped stamp.
    top: 52,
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
  controlsOverlay: {
    position: 'absolute',
    bottom: spacing.sm,
    left: 0,
    right: 0,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: spacing.md,
  },
  control: {
    width: 58,
    height: 58,
    borderRadius: 29,
    alignItems: 'center',
    justifyContent: 'center',
    // Floating over the photo: translucent warm-black, the scrim beneath
    // guarantees contrast on any shot.
    backgroundColor: 'rgba(12, 10, 8, 0.6)',
    borderWidth: 1.5,
    ...(Platform.OS === 'web' ? ({ cursor: 'pointer' } as any) : {}),
  },
  controlDislike: {
    borderColor: colors.error + '88',
  },
  controlLike: {
    borderColor: colors.success + '88',
  },
  controlGift: {
    borderColor: colors.primary + '88',
  },
  skipControl: {
    paddingHorizontal: spacing.md,
    paddingVertical: 12,
    borderRadius: borderRadius.pill,
    backgroundColor: 'rgba(12, 10, 8, 0.6)',
    borderWidth: 1,
    borderColor: 'rgba(245, 239, 228, 0.25)',
    ...(Platform.OS === 'web' ? ({ cursor: 'pointer' } as any) : {}),
  },
  skipText: {
    fontFamily: fonts.heading,
    fontSize: 12,
    letterSpacing: 0.8,
    textTransform: 'uppercase',
    color: 'rgba(245, 239, 228, 0.85)',
  },
  controlPressed: {
    opacity: 0.75,
    transform: [{ scale: 0.96 }],
  },
  infoOverlay: {
    ...StyleSheet.absoluteFillObject,
    justifyContent: 'flex-end',
    backgroundColor: 'rgba(12, 10, 8, 0.45)',
    borderRadius: borderRadius.lg,
    overflow: 'hidden',
  },
  infoPanel: {
    backgroundColor: colors.surface,
    borderTopLeftRadius: borderRadius.lg,
    borderTopRightRadius: borderRadius.lg,
    padding: spacing.md,
    borderTopWidth: 1,
    borderColor: colors.border,
  },
  infoHead: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: spacing.sm,
  },
  infoTitle: {
    fontFamily: fonts.heading,
    fontSize: 14,
    letterSpacing: 0.8,
    textTransform: 'uppercase',
    color: colors.text,
  },
  infoScroll: {
    maxHeight: 240,
  },
  infoBody: {
    fontFamily: fonts.serif,
    fontSize: 15,
    lineHeight: 22,
    color: colors.textMuted,
    paddingBottom: spacing.sm,
  },
  infoList: {
    marginTop: spacing.xs,
    paddingBottom: spacing.sm,
    gap: 6,
  },
  infoListRow: {
    flexDirection: 'row',
    gap: spacing.sm,
    alignItems: 'flex-start',
  },
  infoListBullet: {
    color: colors.primary,
    fontSize: 14,
    lineHeight: 20,
  },
  infoListText: {
    flex: 1,
    fontSize: 13.5,
    lineHeight: 20,
    color: colors.textMuted,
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
