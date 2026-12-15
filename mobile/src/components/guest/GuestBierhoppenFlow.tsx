import { useEffect, useMemo, useRef, useState } from 'react';
import {
  ActivityIndicator,
  Image,
  LayoutChangeEvent,
  Linking,
  Pressable,
  StyleSheet,
  Text,
  TextInput,
  useWindowDimensions,
  View,
} from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { LinearGradient } from 'expo-linear-gradient';
import { useRouter } from 'expo-router';
import { t } from '../../i18n';
import { colors, spacing, borderRadius, fonts, type } from '../../theme/colors';
import { Button, Card, EmptyState, Screen, SectionHeader } from '../ui';
import {
  BierhoppenCardStack,
  BierhoppenStackHandle,
  canShareBeer,
  priceLabel,
  shareBeer,
} from '../BierhoppenCard';
import { SwipeCard, SwipeVerdict } from '../../api/swipe';
import { ApiError } from '../../api/client';
import { useAuth } from '../../context/AuthContext';
import {
  buildGuestPack,
  claimGuestSession,
  dealMoreCards,
  GuestPackBeer,
  GuestPackErrorCode,
  GuestPackLockedBeer,
  GuestPackResult,
  isGuestDeckEnabled,
  isGuestMoreCardsEnabled,
  markCartOpened,
  recordGuestSwipe,
  startGuestSession,
} from '../../api/guest';
import {
  clearGuestSession,
  loadGuestSession,
  remainingGuestCards,
  saveGuestSession,
} from '../../utils/guestSession';
import { IMAGE_WIDTH, shopifyImage } from '../../utils/shopifyImage';

/**
 * Bierhoppen — the PUBLIC guest funnel (`app/bierhoppen.tsx` renders this
 * for anyone not logged in). One internal state machine, no routing: intro
 * → swipe the deck → configure a pack → see the result. Nothing here is
 * gated on auth — `apiFetch` sends these requests with no Authorization
 * header, which is exactly the guest path on the backend.
 *
 * Refresh-resilience lives in `src/utils/guestSession.ts` (localStorage):
 * an unfinished deck resumes instead of minting a new token, so a reload
 * mid-swipe never costs the visitor their progress.
 */

type Stage =
  | 'intro'
  | 'unavailable'
  | 'swiping'
  | 'checkpoint'
  | 'deckEnd'
  | 'form'
  | 'building'
  | 'result';

/** Which result-stage edit (if any) is currently in flight. Drives both the
 * shared disabled/dimmed state and which row shows its own spinner. */
type PendingEdit =
  | { type: 'swap' | 'remove'; productId: string }
  | { type: 'respin' }
  | null;

const DEFAULT_COUNT = 6;
const MIN_COUNT = 1;
const MAX_COUNT = 10;
const DEFAULT_BUDGET = 25;
const MIN_BUDGET = 5;
const MAX_BUDGET = 250;
const BUDGET_CHIPS = [15, 25, 50];
const LIKED_RECAP_MAX = 8;
const MIN_SWIPES_FOR_PACK = 5;
const CHECKPOINT_AT = 15;
const DEAL_MORE_COUNT = 10;

// Mirrors the backend rule (same constant as app/(auth)/register.tsx), so
// the inline mini-signup's message agrees with the server.
const PASSWORD_MIN_LENGTH = 8;

// Breathing room under the card stack: the card runs from the header down
// to this margin above the viewport bottom (PO 2026-12-15: a REAL safety
// margin, not a sliver — browser UI edges and rounded phone corners eat
// into the last pixels).
const STACK_BOTTOM_INSET = spacing.lg + 8;

/**
 * Quiet brand presence on every stage past the intro (which already has the
 * big logo) — small, centered, purely decorative. Lives OUTSIDE the
 * measured `stackWrap` on the swiping stage, so the height measurement for
 * the card stack already accounts for the space this takes.
 */
function GuestLogo() {
  return (
    <Image
      source={require('../../../assets/logo.png')}
      style={styles.smallLogo}
      resizeMode="contain"
    />
  );
}

export default function GuestBierhoppenFlow() {
  const router = useRouter();
  const { register } = useAuth();
  const stackRef = useRef<BierhoppenStackHandle>(null);
  const signupPasswordRef = useRef<TextInput>(null);

  // Real vertical space left for the stack on the swiping stage (web only —
  // see the sizing comment in BierhoppenCard.tsx). NOT the wrapper's own
  // layout height: when any ancestor fails to stretch (ScrollView content,
  // web flex quirks) the wrapper collapses to its content height and the
  // card locks at its 300px minimum in a feedback loop (seen live
  // 2026-12-15, card floating in the top third). The space that truly
  // exists is "wrapper top → viewport bottom", so measure the wrapper's
  // viewport position instead.
  const { height: windowHeight } = useWindowDimensions();
  const stackWrapRef = useRef<View>(null);
  const [availableHeight, setAvailableHeight] = useState<number | undefined>(undefined);
  function measureStackSpace() {
    stackWrapRef.current?.measureInWindow((_x, y) => {
      const avail = windowHeight - y - STACK_BOTTOM_INSET;
      if (avail > 0) setAvailableHeight(avail);
    });
  }
  function handleStackWrapLayout(_e: LayoutChangeEvent) {
    measureStackSpace();
  }
  // A window resize changes the viewport but may not re-fire the wrapper's
  // onLayout (its own box can stay the same size) — re-measure explicitly.
  useEffect(() => {
    measureStackSpace();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [windowHeight]);

  // ---- Session state (persisted to localStorage, see guestSession.ts) ----
  const [token, setToken] = useState<string | null>(() => loadGuestSession()?.token ?? null);
  const [cards, setCards] = useState<SwipeCard[]>(() => loadGuestSession()?.cards ?? []);
  const [verdicts, setVerdicts] = useState<Record<string, SwipeVerdict>>(
    () => loadGuestSession()?.verdicts ?? {}
  );
  const [stage, setStage] = useState<Stage>(() => {
    const stored = loadGuestSession();
    if (!stored) return 'intro';
    if (stored.cards.length === 0) return 'form';
    if (stored.stageHint === 'form') return 'form';
    // No stageHint: resume mid-deck if anything is left, otherwise land on
    // the deck-exhausted choice rather than auto-jumping to the form.
    return remainingGuestCards(stored).length > 0 ? 'swiping' : 'deckEnd';
  });
  const [starting, setStarting] = useState(false);
  const [startFailed, setStartFailed] = useState(false);

  // One-time-per-session flag for the 15-swipe checkpoint interstitial,
  // persisted so a reload never re-shows it.
  const [checkpointSeen, setCheckpointSeen] = useState<boolean>(
    () => loadGuestSession()?.checkpointSeen ?? false
  );

  // "Deal more cards" (deck-exhausted choice) state.
  const [dealingMore, setDealingMore] = useState(false);
  const [moreCardsUnavailable, setMoreCardsUnavailable] = useState(false);

  const remaining = useMemo(
    () => cards.filter((card) => !(card.product_id in verdicts)),
    [cards, verdicts]
  );
  const swipedCount = cards.length - remaining.length;

  // Keep localStorage in step with every swipe, so a reload resumes exactly
  // where the visitor left off. `stageHint` is only set while the visitor is
  // on the pack form itself — see the Stage comment above.
  useEffect(() => {
    if (!token) return;
    saveGuestSession({
      token,
      cards,
      verdicts,
      checkpointSeen,
      stageHint: stage === 'form' ? 'form' : undefined,
    });
  }, [token, cards, verdicts, checkpointSeen, stage]);

  // Deck finished -> pause on the deck-exhausted choice instead of
  // auto-jumping to the form; first time swiped count hits the checkpoint
  // (with cards still remaining) -> pause on the checkpoint interstitial.
  useEffect(() => {
    if (stage !== 'swiping' || cards.length === 0) return;
    if (remaining.length === 0) {
      setStage('deckEnd');
      return;
    }
    if (!checkpointSeen && swipedCount >= CHECKPOINT_AT) {
      setCheckpointSeen(true);
      setStage('checkpoint');
    }
  }, [stage, cards.length, remaining.length, checkpointSeen, swipedCount]);

  // ---- Pack form state ----
  const [packCount, setPackCount] = useState(DEFAULT_COUNT);
  const [budgetText, setBudgetText] = useState(String(DEFAULT_BUDGET));
  const [packError, setPackError] = useState<string | null>(null);
  const [packResult, setPackResult] = useState<GuestPackResult | null>(null);

  // Beers liked during the swipe stage, for the "your favorites today" recap
  // shown above the pack form — purely client-side, no extra request.
  const likedCards = useMemo(
    () => cards.filter((card) => verdicts[card.product_id] === 'like'),
    [cards, verdicts]
  );

  // "Jouw smaakprofiel" card on the result stage — purely client-side from
  // this session's cards + verdicts, no extra request. Null (render nothing)
  // when the visitor liked nothing at all.
  const tasteSummary = useMemo(() => computeTasteSummary(cards, verdicts), [cards, verdicts]);

  // ---- Result-stage pack editor (swap / remove / re-spin) ----------------
  // Session-lifetime accumulator: every beer the visitor has swapped,
  // removed, or re-spun away gets excluded from every later rebuild too, so
  // "try again" never hands back something they just rejected. Reset when
  // they go back to the form (a fresh build starts clean).
  const [excludedIds, setExcludedIds] = useState<string[]>([]);
  const [pendingEdit, setPendingEdit] = useState<PendingEdit>(null);
  const [editError, setEditError] = useState<string | null>(null);
  const editing = pendingEdit !== null;

  // ---- Inline mini-signup state (result stage) ---------------------------
  const [signupEmail, setSignupEmail] = useState('');
  const [signupPassword, setSignupPassword] = useState('');
  const [signupSubmitting, setSignupSubmitting] = useState(false);
  const [signupError, setSignupError] = useState<string | null>(null);
  const [signupSuccess, setSignupSuccess] = useState(false);

  const budgetValue = Number(budgetText);
  const budgetValid =
    budgetText.trim() !== '' &&
    isFinite(budgetValue) &&
    budgetValue >= MIN_BUDGET &&
    budgetValue <= MAX_BUDGET;

  async function handleStart() {
    if (starting) return;
    setStarting(true);
    setStartFailed(false);
    try {
      const deck = await startGuestSession();
      if (!isGuestDeckEnabled(deck)) {
        setStage('unavailable');
        return;
      }
      setToken(deck.token);
      setCards(deck.cards);
      setVerdicts({});
      setCheckpointSeen(false);
      setMoreCardsUnavailable(false);
      setStage(deck.cards.length > 0 ? 'swiping' : 'form');
    } catch (err) {
      console.log('[BierhoppenGuest] Start error:', err);
      setStartFailed(true);
    } finally {
      setStarting(false);
    }
  }

  function handleVerdict(card: SwipeCard, verdict: SwipeVerdict) {
    setVerdicts((prev) => ({ ...prev, [card.product_id]: verdict }));
    if (token) {
      // Fire-and-forget with one silent retry — this is a throwaway guest
      // session, not a points-bearing action, so there is nothing to roll
      // back and no toast to show on a (rare) double failure.
      void postSwipeWithRetry(token, card.product_id, verdict);
    }
  }

  /**
   * Order button on a swipe card itself (distinct from the pack's own
   * `handleOrder` below) — guest cards now carry a real additive cart link
   * (`cart_url`), same idiom as every other cart open in this flow: best
   * effort, nothing to roll back on failure. A null `cart_url` (older
   * cached session, or a product that left the catalog) is a no-op; the
   * rail already disables/hides the button in that case via `canOrder`.
   */
  function handleCardOrder(card: SwipeCard) {
    if (!card.cart_url) return;
    Linking.openURL(card.cart_url).catch((err) =>
      console.log('[BierhoppenGuest] Open card cart error:', err)
    );
  }

  /** Always-visible "exit the deck early" button during swiping. */
  function handleExitToForm() {
    if (swipedCount < MIN_SWIPES_FOR_PACK) return;
    setStage('form');
  }

  /** Deck-exhausted choice: deal another batch instead of building yet. */
  async function handleDealMore() {
    if (!token || dealingMore) return;
    setDealingMore(true);
    try {
      const response = await dealMoreCards(token);
      if (!isGuestMoreCardsEnabled(response)) {
        setStage('unavailable');
        return;
      }
      if (response.cards.length > 0) {
        setCards((prev) => [...prev, ...response.cards]);
      }
      setStage('swiping');
    } catch (err) {
      // deck_limit or any other failure: quiet fallback — the deck-end
      // screen simply stops offering more cards, no error banner.
      console.log('[BierhoppenGuest] Deal more cards failed:', err);
      setMoreCardsUnavailable(true);
    } finally {
      setDealingMore(false);
    }
  }

  async function handleBuildPack() {
    if (!token || !budgetValid) return;
    setStage('building');
    setPackError(null);
    setExcludedIds([]);
    setEditError(null);
    try {
      const result = await buildGuestPack(token, packCount, budgetValue);
      // The kill switch can flip mid-session: like `start/`, this endpoint
      // then answers 200 `{enabled: false}` instead of a pack body (not
      // called out in the frozen contract, but the view does it the same
      // way) — guard rather than crash on `result.beers`.
      if (!Array.isArray(result?.beers)) {
        setStage('unavailable');
        return;
      }
      setPackResult(result);
      setStage('result');
    } catch (err) {
      console.log('[BierhoppenGuest] Build pack error:', err);
      setPackError(packErrorMessage(err));
      setStage('form');
    }
  }

  /**
   * Shared rebuild for every result-stage edit (swap/remove/re-spin): same
   * count/budget contract as the initial build, but with `locked`/`exclude`
   * steering the recommender. On success the new pack replaces the old one
   * and the given exclude list becomes the new session accumulator; on
   * failure the current pack stays on screen and `editError` surfaces
   * inline (handled by the caller never losing `packResult`).
   */
  async function runPackEdit(
    pending: NonNullable<PendingEdit>,
    count: number,
    locked: GuestPackLockedBeer[],
    exclude: string[]
  ) {
    if (!token || !packResult || editing) return;
    setPendingEdit(pending);
    setEditError(null);
    try {
      const result = await buildGuestPack(token, count, packResult.budget, { locked, exclude });
      // Same kill-switch guard as the initial build.
      if (!Array.isArray(result?.beers)) {
        setStage('unavailable');
        return;
      }
      setPackResult(result);
      setExcludedIds(exclude);
    } catch (err) {
      console.log('[BierhoppenGuest] Pack edit error:', err);
      setEditError(editErrorMessage(err));
    } finally {
      setPendingEdit(null);
    }
  }

  function handleSwapBeer(beer: GuestPackBeer) {
    if (!packResult) return;
    const locked: GuestPackLockedBeer[] = packResult.beers
      .filter((b) => b.product_id !== beer.product_id)
      .map((b) => ({ product_id: b.product_id, role: b.role }));
    const exclude = [...excludedIds, beer.product_id];
    void runPackEdit({ type: 'swap', productId: beer.product_id }, packResult.beers.length, locked, exclude);
  }

  function handleRemoveBeer(beer: GuestPackBeer) {
    if (!packResult || packResult.beers.length <= 1) return;
    const locked: GuestPackLockedBeer[] = packResult.beers
      .filter((b) => b.product_id !== beer.product_id)
      .map((b) => ({ product_id: b.product_id, role: b.role }));
    const exclude = [...excludedIds, beer.product_id];
    void runPackEdit(
      { type: 'remove', productId: beer.product_id },
      packResult.beers.length - 1,
      locked,
      exclude
    );
  }

  function handleRespin() {
    if (!packResult) return;
    const exclude = [...excludedIds, ...packResult.beers.map((b) => b.product_id)];
    void runPackEdit({ type: 'respin' }, packResult.beers.length, [], exclude);
  }

  /** "Aanpassen" — back to the form to re-choose count/budget. Discards the
   * current pack and the exclude accumulator; the next build starts fresh. */
  function handleBackToForm() {
    setPackResult(null);
    setExcludedIds([]);
    setEditError(null);
    setPendingEdit(null);
    setStage('form');
  }

  function handleOrder() {
    // No variant carried a usable id (edge case) — belt and braces, the
    // button is also disabled in that case.
    if (!packResult?.cart_url) return;
    Linking.openURL(packResult.cart_url).catch((err) =>
      console.log('[BierhoppenGuest] Open cart error:', err)
    );
    // Best-effort analytics ping, fire-and-forget — never delay or block
    // the cart open.
    if (token) void markCartOpened(token);
    // Deliberately do NOT clear the guest session here: someone who orders
    // their pack and THEN signs up (the inline form below) must still get
    // their swipes claimed. The session is only cleared by a successful
    // claim — either the inline signup flow here, or AuthContext's
    // claimGuestSessionIfAny on a normal login/register elsewhere.
  }

  /**
   * Foot-in-the-door mini-signup: only email + password, right here on the
   * result screen. Name/birthday/phone are added later in the app.
   *
   * Claim sequence:
   *   1. Register (via AuthContext, so `user` state updates too). Its own
   *      fire-and-forget claimGuestSessionIfAny may claim concurrently with
   *      step 3 — harmless, the claim endpoint is idempotent for the same
   *      user.
   *   2. Clear the stored session only AFTER register succeeds: a failed
   *      signup followed by a reload must still resume the session instead
   *      of silently discarding the finished deck.
   *   3. Claim the held token ourselves, with one retry; failures are
   *      swallowed (the member's pack result must not be lost over a
   *      background best-effort call).
   */
  async function handleInlineSignup() {
    if (signupSubmitting) return;
    setSignupError(null);

    const email = signupEmail.trim();
    if (!email || !signupPassword) {
      setSignupError(t('guest.signupFillRequired'));
      return;
    }
    if (signupPassword.length < PASSWORD_MIN_LENGTH) {
      setSignupError(t('auth.passwordTooShort', { count: PASSWORD_MIN_LENGTH }));
      return;
    }

    setSignupSubmitting(true);
    const claimToken = token;
    try {
      await register(email, signupPassword);
      clearGuestSession();
      if (claimToken) {
        await claimGuestSessionWithRetry(claimToken);
      }
      setSignupSuccess(true);
    } catch (err) {
      console.log('[BierhoppenGuest] Inline signup error:', err);
      setSignupError(signupErrorMessage(err));
    } finally {
      setSignupSubmitting(false);
    }
  }

  function handleTasteSearch(query: string) {
    const url = `https://houseofbeers.nl/search?q=${encodeURIComponent(query)}`;
    Linking.openURL(url).catch((err) =>
      console.log('[BierhoppenGuest] Open taste search error:', err)
    );
  }

  function goToLogin() {
    router.push('/(auth)/login' as any);
  }

  function goToApp() {
    router.replace('/(tabs)' as any);
  }

  // ---- Unavailable --------------------------------------------------------

  if (stage === 'unavailable') {
    return (
      <Screen maxContentWidth={520}>
        <EmptyState
          icon="beer-outline"
          title={t('guest.unavailableTitle')}
          message={t('guest.unavailableBody')}
        />
      </Screen>
    );
  }

  // ---- Intro ----------------------------------------------------------

  if (stage === 'intro') {
    return (
      <Screen scroll={false} maxContentWidth={520}>
        <View style={styles.introWrap}>
          <Image source={require('../../../assets/logo.png')} style={styles.logo} resizeMode="contain" />
          <Text style={styles.introTitle}>{t('guest.introTitle')}</Text>
          <Text style={styles.introPitch}>{t('guest.introPitch')}</Text>
          <Button
            label={t('guest.startButton')}
            icon="arrow-forward"
            onPress={handleStart}
            loading={starting}
            style={styles.introButton}
          />
          {startFailed && <Text style={styles.errorText}>{t('guest.startFailed')}</Text>}
        </View>
      </Screen>
    );
  }

  // ---- Swiping ----------------------------------------------------------

  if (stage === 'swiping') {
    const canExit = swipedCount >= MIN_SWIPES_FOR_PACK;
    return (
      <Screen scroll={false} maxContentWidth={520}>
        {/* One slim header row replaces the old logo + progress line + exit
            button + two hint lines (PO: "logo, Nog x van x, Maak mijn
            pakket and swipe string take up quite a lot of the screen") —
            everything else that used to live here moved either into this
            row (compact) or onto the card itself as `overlayHint` below. */}
        {/* PO layout 2026-12-15: counter LEFT, logo CENTER, pack button
            RIGHT — and the button says what it needs ("Nog 3 swipes")
            until it unlocks ("Pakket (7)"). Counter and button get equal
            flex so the logo stays truly centered. */}
        {/* Warm gradient band behind the header: lifts the top of the page
            out of the flat near-black (PO: "a bit more polished background,
            gradient/different color topbar"). Stretches far past the
            content column so it reads full-bleed; purely decorative. */}
        <LinearGradient
          colors={['#2a2118', 'rgba(12, 10, 8, 0)']}
          style={styles.swipeHeaderGradient}
          pointerEvents="none"
        />
        <View style={styles.swipeHeaderRow}>
          <Text style={styles.swipeHeaderProgress}>
            {/* Progress counts UP (swiped/total) — "15 / 20" should read as
                "how far am I", not "how much is left". */}
            {t('guest.progressCompact', { count: swipedCount, total: cards.length })}
          </Text>
          <Image
            source={require('../../../assets/logo.png')}
            style={styles.swipeHeaderLogo}
            resizeMode="contain"
          />
          <View style={styles.swipeHeaderRight}>
            <Button
              label={
                canExit
                  ? t('guest.exitButtonShort', { count: swipedCount })
                  : t('guest.exitButtonLocked', {
                      count: MIN_SWIPES_FOR_PACK - swipedCount,
                    })
              }
              variant={canExit ? 'primary' : 'secondary'}
              size="sm"
              onPress={handleExitToForm}
              disabled={!canExit}
              style={styles.swipeHeaderPackButton}
            />
          </View>
        </View>

        <View ref={stackWrapRef} style={styles.stackWrap} onLayout={handleStackWrapLayout}>
          <BierhoppenCardStack
            ref={stackRef}
            cards={remaining}
            onVerdict={handleVerdict}
            favoriteIds={EMPTY_SET}
            busyFavoriteIds={EMPTY_SET}
            onToggleFavorite={() => {}}
            onOrder={handleCardOrder}
            onShare={(card) => {
              if (!canShareBeer()) return;
              void shareBeer(card.title, card.product_url);
            }}
            hideFavorite
            availableHeight={availableHeight}
            // "Swipe at least 5" now lives on the card itself (lower photo
            // area) instead of a header hint line — gone the moment the
            // pack button becomes enabled, no replacement text.
            overlayHint={canExit ? undefined : t('guest.exitHintDisabled')}
          />
        </View>
      </Screen>
    );
  }

  // ---- Checkpoint (15 swipes) interstitial ---------------------------------

  if (stage === 'checkpoint') {
    return (
      <Screen scroll={false} maxContentWidth={520}>
        <GuestLogo />
        <View style={styles.interstitialWrap}>
          <Text style={styles.interstitialTitle}>{t('guest.checkpointTitle')}</Text>
          <Button
            label={t('guest.goToFormButton')}
            onPress={() => setStage('form')}
            style={styles.interstitialButton}
          />
          <Button
            label={t('guest.checkpointContinueButton')}
            variant="secondary"
            onPress={() => setStage('swiping')}
            style={styles.interstitialButton}
          />
        </View>
      </Screen>
    );
  }

  // ---- Deck exhausted choice ------------------------------------------------

  if (stage === 'deckEnd') {
    return (
      <Screen scroll={false} maxContentWidth={520}>
        <GuestLogo />
        <View style={styles.interstitialWrap}>
          <Text style={styles.interstitialTitle}>
            {t('guest.deckEndTitle', { count: cards.length })}
          </Text>
          <Button
            label={t('guest.goToFormButton')}
            onPress={() => setStage('form')}
            disabled={dealingMore}
            style={styles.interstitialButton}
          />
          {!moreCardsUnavailable && (
            <Button
              label={t('guest.deckEndMoreButton', { count: DEAL_MORE_COUNT })}
              variant="secondary"
              onPress={handleDealMore}
              loading={dealingMore}
              style={styles.interstitialButton}
            />
          )}
        </View>
      </Screen>
    );
  }

  // ---- Pack form / building -----------------------------------------------

  if (stage === 'form' || stage === 'building') {
    const building = stage === 'building';
    return (
      <Screen maxContentWidth={520}>
        <GuestLogo />
        <View style={styles.formHead}>
          <Text style={styles.formTitle}>{t('guest.formTitle')}</Text>
          <Text style={styles.formBody}>{t('guest.formBody')}</Text>
        </View>

        {likedCards.length > 0 && (
          <View style={styles.likedRecapWrap}>
            <SectionHeader title={t('guest.likedRecapTitle')} />
            <View style={styles.likedRecapRow}>
              {likedCards.slice(0, LIKED_RECAP_MAX).map((card) =>
                card.image_url ? (
                  <Image
                    key={card.product_id}
                    source={{ uri: shopifyImage(card.image_url, IMAGE_WIDTH.thumb) }}
                    style={styles.likedThumb}
                    resizeMode="cover"
                  />
                ) : (
                  <View key={card.product_id} style={[styles.likedThumb, styles.likedThumbEmpty]}>
                    <Ionicons name="beer-outline" size={16} color={colors.textMuted} />
                  </View>
                )
              )}
              {likedCards.length > LIKED_RECAP_MAX && (
                <View style={styles.likedMoreChip}>
                  <Text style={styles.likedMoreText}>+{likedCards.length - LIKED_RECAP_MAX}</Text>
                </View>
              )}
            </View>
          </View>
        )}

        <Card style={styles.formCard}>
          <Text style={styles.fieldLabel}>{t('guest.countLabel')}</Text>
          <View style={styles.stepperRow}>
            <Pressable
              onPress={() => setPackCount((c) => Math.max(MIN_COUNT, c - 1))}
              disabled={packCount <= MIN_COUNT || building}
              hitSlop={8}
              style={({ pressed }) => [
                styles.stepperButton,
                (packCount <= MIN_COUNT || building) && styles.stepperButtonDisabled,
                pressed && { opacity: 0.7 },
              ]}
            >
              <Ionicons name="remove" size={18} color={colors.text} />
            </Pressable>
            <Text style={styles.stepperValue}>{packCount}</Text>
            <Pressable
              onPress={() => setPackCount((c) => Math.min(MAX_COUNT, c + 1))}
              disabled={packCount >= MAX_COUNT || building}
              hitSlop={8}
              style={({ pressed }) => [
                styles.stepperButton,
                (packCount >= MAX_COUNT || building) && styles.stepperButtonDisabled,
                pressed && { opacity: 0.7 },
              ]}
            >
              <Ionicons name="add" size={18} color={colors.text} />
            </Pressable>
          </View>

          <Text style={[styles.fieldLabel, styles.budgetLabel]}>{t('guest.budgetLabel')}</Text>
          <View style={styles.budgetRow}>
            <Text style={styles.budgetPrefix}>€</Text>
            <TextInput
              style={styles.budgetInput}
              value={budgetText}
              onChangeText={(v) => setBudgetText(v.replace(/[^0-9]/g, ''))}
              keyboardType="number-pad"
              inputMode="numeric"
              maxLength={3}
              editable={!building}
            />
          </View>
          <View style={styles.chipRow}>
            {BUDGET_CHIPS.map((value) => (
              <Pressable
                key={value}
                onPress={() => setBudgetText(String(value))}
                disabled={building}
                style={({ pressed }) => [
                  styles.chip,
                  String(value) === budgetText && styles.chipActive,
                  pressed && { opacity: 0.8 },
                ]}
              >
                <Text
                  style={[
                    styles.chipText,
                    String(value) === budgetText && styles.chipTextActive,
                  ]}
                >
                  €{value}
                </Text>
              </Pressable>
            ))}
          </View>
          {!budgetValid && budgetText.trim() !== '' && (
            <Text style={styles.errorText}>{t('guest.budgetInvalid')}</Text>
          )}

          {!!packError && <Text style={[styles.errorText, styles.packErrorText]}>{packError}</Text>}

          <Button
            label={building ? t('guest.buildingButton') : t('guest.buildButton')}
            onPress={handleBuildPack}
            loading={building}
            disabled={!budgetValid}
            style={styles.buildButton}
          />

          {/* Quiet secondary way back into the deck — easy to miss the
              stack was still mid-swipe when the visitor jumped to the form
              (checkpoint interstitial, or the always-visible exit button). */}
          {remaining.length > 0 ? (
            <Pressable
              onPress={() => setStage('swiping')}
              disabled={building}
              hitSlop={8}
              style={styles.backToSwipingWrap}
            >
              <Text
                style={[styles.backToSwipingText, building && styles.backToSwipingTextDisabled]}
              >
                {t('guest.backToSwiping', { count: remaining.length })}
              </Text>
            </Pressable>
          ) : (
            !moreCardsUnavailable && (
              <Pressable
                onPress={handleDealMore}
                disabled={building || dealingMore}
                hitSlop={8}
                style={styles.backToSwipingWrap}
              >
                {dealingMore ? (
                  <ActivityIndicator size="small" color={colors.primary} />
                ) : (
                  <Text
                    style={[
                      styles.backToSwipingText,
                      building && styles.backToSwipingTextDisabled,
                    ]}
                  >
                    {t('guest.backToSwipingMore', { count: DEAL_MORE_COUNT })}
                  </Text>
                )}
              </Pressable>
            )
          )}
        </Card>
      </Screen>
    );
  }

  // ---- Result -------------------------------------------------------------

  if (stage === 'result' && packResult) {
    return (
      <Screen maxContentWidth={520}>
        <GuestLogo />
        <View style={styles.formHead}>
          <Text style={styles.formTitle}>{t('guest.resultTitle')}</Text>
          <Text style={styles.formBody}>
            {t('guest.resultCount', { count: packResult.beers.length })}
          </Text>
        </View>

        <View style={[editing && styles.resultListEditing]}>
          {packResult.beers.map((beer) => {
            const isSwapping =
              pendingEdit?.type === 'swap' && pendingEdit.productId === beer.product_id;
            const isRemoving =
              pendingEdit?.type === 'remove' && pendingEdit.productId === beer.product_id;
            return (
              <Card key={beer.product_id} style={styles.resultRow} padded={false}>
                <View style={styles.resultRowInner}>
                  {beer.image_url ? (
                    <Image
                      source={{ uri: shopifyImage(beer.image_url, IMAGE_WIDTH.thumb) }}
                      style={styles.resultThumb}
                      resizeMode="cover"
                    />
                  ) : (
                    <View style={[styles.resultThumb, styles.resultThumbEmpty]}>
                      <Ionicons name="beer-outline" size={18} color={colors.textMuted} />
                    </View>
                  )}
                  <View style={styles.resultText}>
                    <Text style={styles.resultName} numberOfLines={2}>
                      {beer.title}
                    </Text>
                    <Text style={styles.resultMeta} numberOfLines={1}>
                      {[beer.vendor, beer.style].filter(Boolean).join(' · ')}
                    </Text>
                    {beer.untappd_rating != null && (
                      <View style={styles.resultRating}>
                        <Ionicons name="star" size={11} color={colors.primary} />
                        <Text style={styles.resultRatingText}>
                          {formatRating(beer.untappd_rating)}
                        </Text>
                      </View>
                    )}
                  </View>
                  <View style={styles.resultRightCol}>
                    <Text style={styles.resultPrice}>{priceLabel(beer.price)}</Text>
                    <View style={styles.resultRowActions}>
                      <Pressable
                        onPress={() => handleSwapBeer(beer)}
                        disabled={editing}
                        hitSlop={8}
                        accessibilityLabel={t('guest.swapBeerLabel')}
                        style={({ pressed }) => [
                          styles.resultRowActionButton,
                          editing && styles.resultRowActionButtonDisabled,
                          pressed && !editing && styles.resultRowActionButtonPressed,
                        ]}
                      >
                        {isSwapping ? (
                          <ActivityIndicator size="small" color={colors.textMuted} />
                        ) : (
                          <Ionicons name="refresh" size={16} color={colors.textMuted} />
                        )}
                      </Pressable>
                      {packResult.beers.length > 1 && (
                        <Pressable
                          onPress={() => handleRemoveBeer(beer)}
                          disabled={editing}
                          hitSlop={8}
                          accessibilityLabel={t('guest.removeBeerLabel')}
                          style={({ pressed }) => [
                            styles.resultRowActionButton,
                            editing && styles.resultRowActionButtonDisabled,
                            pressed && !editing && styles.resultRowActionButtonPressed,
                          ]}
                        >
                          {isRemoving ? (
                            <ActivityIndicator size="small" color={colors.textMuted} />
                          ) : (
                            <Ionicons name="close" size={16} color={colors.textMuted} />
                          )}
                        </Pressable>
                      )}
                    </View>
                  </View>
                </View>
              </Card>
            );
          })}
        </View>

        {!!editError && <Text style={[styles.errorText, styles.packErrorText]}>{editError}</Text>}

        <View style={styles.totalRow}>
          <Text style={styles.totalLabel}>
            {t('guest.resultTotal', { price: formatEuro(packResult.pack_value) })}
          </Text>
          <Text
            style={[
              styles.totalBudget,
              !packResult.within_budget && styles.totalBudgetOver,
            ]}
          >
            {packResult.within_budget
              ? t('guest.resultWithinBudget')
              : t('guest.resultOverBudget')}
          </Text>
        </View>

        <View style={styles.resultEditActionsRow}>
          <Button
            label={t('guest.respinButton')}
            variant="secondary"
            size="sm"
            icon="shuffle"
            onPress={handleRespin}
            loading={pendingEdit?.type === 'respin'}
            disabled={editing}
            style={styles.respinButton}
          />
          <Pressable onPress={handleBackToForm} disabled={editing} hitSlop={8}>
            <Text style={[styles.editLinkText, editing && styles.editLinkTextDisabled]}>
              {t('guest.backToForm')}
            </Text>
          </Pressable>
        </View>

        <Button
          label={t('guest.orderButton')}
          icon="cart"
          onPress={handleOrder}
          disabled={!packResult.cart_url || editing}
          style={styles.orderButton}
        />

        {tasteSummary && (
          <Card style={styles.tasteCard}>
            <Text style={styles.tasteTitle}>{t('guest.tasteTitle')}</Text>

            {tasteSummary.topStyles.length > 0 && (
              <View style={styles.tasteChipRow}>
                {tasteSummary.topStyles.map(({ style, count }) => (
                  <View key={style} style={styles.tasteChip}>
                    <Text style={styles.tasteChipText}>
                      {t('guest.tasteStyleChip', { style, count })}
                    </Text>
                  </View>
                ))}
              </View>
            )}

            {tasteSummary.abvRange && (
              <Text style={styles.tasteLine}>
                {t('guest.tasteAbvLine', { range: formatAbvRange(tasteSummary.abvRange) })}
              </Text>
            )}

            {tasteSummary.medianPrice != null && (
              <Text style={styles.tasteLine}>
                {t('guest.tastePriceLine', { price: formatEuro(tasteSummary.medianPrice) })}
              </Text>
            )}

            {tasteSummary.dislikedStyles.length > 0 && (
              <Text style={styles.tasteMutedLine}>
                {t('guest.tasteDislikeLine', { styles: tasteSummary.dislikedStyles.join(', ') })}
              </Text>
            )}

            <Text style={styles.tasteClosing}>{t('guest.tasteClosing')}</Text>

            {tasteSummary.topStyles.length > 0 && (
              <Pressable
                onPress={() => handleTasteSearch(tasteSummary.topStyles[0].style)}
                hitSlop={8}
                style={styles.tasteSearchLinkWrap}
              >
                <Text style={styles.tasteSearchLinkText}>{t('guest.tasteSearchLink')}</Text>
              </Pressable>
            )}
          </Card>
        )}

        <Card variant="accent" style={styles.nudgeCard}>
          {signupSuccess ? (
            <View style={styles.successWrap}>
              <View style={styles.successIconWrap}>
                <Ionicons name="checkmark" size={22} color={colors.success} />
              </View>
              <Text style={[styles.nudgeTitle, styles.successText]}>
                {t('guest.signupSuccessTitle')}
              </Text>
              <Text style={[styles.nudgeBody, styles.successText]}>
                {t('guest.signupSuccessBody')}
              </Text>
              <Button
                label={t('guest.signupOpenApp')}
                onPress={goToApp}
                style={styles.nudgeButton}
              />
            </View>
          ) : (
            <>
              <Text style={styles.nudgeTitle}>{t('guest.signupNudgeTitle')}</Text>
              <Text style={styles.nudgeBody}>{t('guest.signupNudgeBody')}</Text>

              {!!signupError && (
                <Text style={[styles.errorText, styles.signupErrorText]}>{signupError}</Text>
              )}

              <TextInput
                style={styles.signupInput}
                placeholder={t('guest.signupEmailPlaceholder')}
                placeholderTextColor={colors.textMuted}
                value={signupEmail}
                onChangeText={setSignupEmail}
                keyboardType="email-address"
                autoCapitalize="none"
                autoComplete="email"
                autoCorrect={false}
                returnKeyType="next"
                editable={!signupSubmitting}
                onSubmitEditing={() => signupPasswordRef.current?.focus()}
              />
              <TextInput
                ref={signupPasswordRef}
                style={[styles.signupInput, styles.signupInputSpacing]}
                placeholder={t('guest.signupPasswordPlaceholder')}
                placeholderTextColor={colors.textMuted}
                value={signupPassword}
                onChangeText={setSignupPassword}
                secureTextEntry
                autoCapitalize="none"
                autoComplete="new-password"
                returnKeyType="done"
                editable={!signupSubmitting}
                onSubmitEditing={handleInlineSignup}
              />

              <Button
                label={t('guest.signupSubmitButton')}
                onPress={handleInlineSignup}
                loading={signupSubmitting}
                style={styles.nudgeButton}
              />

              <Pressable onPress={goToLogin} hitSlop={8} style={styles.loginLinkWrap}>
                <Text style={styles.loginLinkText}>
                  {t('auth.haveAccount')}{' '}
                  <Text style={styles.loginLinkHighlight}>{t('auth.signIn')}</Text>
                </Text>
              </Pressable>
            </>
          )}
        </Card>
      </Screen>
    );
  }

  // Defensive fallback — should be unreachable (every stage above returns).
  return null;
}

const EMPTY_SET = new Set<string>();

async function postSwipeWithRetry(
  token: string,
  productId: string,
  verdict: SwipeVerdict
): Promise<void> {
  try {
    await recordGuestSwipe(token, productId, verdict);
  } catch (err) {
    console.log('[BierhoppenGuest] Swipe post failed, retrying once:', err);
    try {
      await recordGuestSwipe(token, productId, verdict);
    } catch (err2) {
      console.log('[BierhoppenGuest] Swipe retry also failed, giving up silently:', err2);
    }
  }
}

function packErrorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    const code = (err.body as { error?: GuestPackErrorCode } | undefined)?.error;
    if (code === 'not_enough_beers') return t('guest.notEnoughBeers');
    if (code === 'not_enough_swipes') return t('guest.notEnoughSwipes');
    if (code === 'recommender_unavailable' || err.status === 503) {
      return t('guest.packUnavailable');
    }
  }
  // `invalid_request` (malformed locked/exclude payload) and anything else
  // fall through to the generic message — there is nothing more specific a
  // visitor could act on.
  return t('guest.packUnavailable');
}

/**
 * Same mapping as `packErrorMessage`, but `not_enough_beers` reads
 * differently once a pack already exists on screen: "no alternative found
 * at this budget" rather than "we couldn't build a pack at all".
 */
function editErrorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    const code = (err.body as { error?: GuestPackErrorCode } | undefined)?.error;
    if (code === 'not_enough_beers') return t('guest.editNotEnoughBeers');
  }
  return packErrorMessage(err);
}

/**
 * Defensive number formatting for values that have historically arrived
 * from the backend as strings (`pack_value` crashed the whole result screen
 * on `.toFixed()` when that happened) — never trust the declared type on
 * the wire, only on the contract.
 */
function formatEuro(value: number | string | null | undefined): string {
  const num = Number(value);
  return value != null && isFinite(num) ? `€${num.toFixed(2)}` : '—';
}

/** Same guard as `formatEuro`, without the currency symbol (ratings). */
function formatRating(value: number | string | null | undefined): string {
  const num = Number(value);
  return value != null && isFinite(num) ? num.toFixed(2) : '—';
}

/** "Jouw smaakprofiel" card contents — see `computeTasteSummary` below. */
interface TasteSummary {
  /** Like-count per style, top 3, highest first. Empty when no liked card
   * carries a style. */
  topStyles: { style: string; count: number }[];
  /** Min–max of liked ABVs (or the 25th–75th percentile "comfort zone" once
   * there are at least 4 data points). Null with no ABV data. */
  abvRange: { min: number; max: number } | null;
  /** Median price of liked beers. Null with no price data. */
  medianPrice: number | null;
  /** Styles with 2+ dislikes, most-disliked first. */
  dislikedStyles: string[];
}

/**
 * Purely client-side read of this session's `cards`/`verdicts` — no request.
 * Returns null when the visitor liked nothing (the card then renders
 * nothing at all).
 */
function computeTasteSummary(
  cards: SwipeCard[],
  verdicts: Record<string, SwipeVerdict>
): TasteSummary | null {
  const liked = cards.filter((card) => verdicts[card.product_id] === 'like');
  if (liked.length === 0) return null;
  const disliked = cards.filter((card) => verdicts[card.product_id] === 'dislike');

  const topStyles = Array.from(countByStyle(liked).entries())
    .map(([style, count]) => ({ style, count }))
    .sort((a, b) => b.count - a.count)
    .slice(0, 3);

  const abvValues = liked
    .map((card) => card.abv)
    .filter((v): v is number => typeof v === 'number' && isFinite(v))
    .sort((a, b) => a - b);
  const abvRange = abvValues.length > 0 ? percentileRange(abvValues) : null;

  const priceValues = liked
    .map((card) => (card.price != null ? Number(card.price) : NaN))
    .filter((v) => isFinite(v))
    .sort((a, b) => a - b);
  const medianPrice = priceValues.length > 0 ? median(priceValues) : null;

  const dislikedStyles = Array.from(countByStyle(disliked).entries())
    .filter(([, count]) => count >= 2)
    .sort((a, b) => b[1] - a[1])
    .map(([style]) => style);

  return { topStyles, abvRange, medianPrice, dislikedStyles };
}

/** style -> like/dislike count, ignoring cards with no style set. */
function countByStyle(cards: SwipeCard[]): Map<string, number> {
  const counts = new Map<string, number>();
  cards.forEach((card) => {
    const style = card.style?.trim();
    if (!style) return;
    counts.set(style, (counts.get(style) ?? 0) + 1);
  });
  return counts;
}

/** `sorted` ascending. 4+ points -> 25th-75th percentile "comfort zone",
 * fewer -> plain min-max (not enough data for a meaningful percentile). */
function percentileRange(sorted: number[]): { min: number; max: number } {
  if (sorted.length < 4) {
    return { min: sorted[0], max: sorted[sorted.length - 1] };
  }
  return { min: percentile(sorted, 0.25), max: percentile(sorted, 0.75) };
}

/** Linear-interpolation percentile; `sorted` must already be ascending. */
function percentile(sorted: number[], p: number): number {
  const idx = p * (sorted.length - 1);
  const lo = Math.floor(idx);
  const hi = Math.ceil(idx);
  if (lo === hi) return sorted[lo];
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (idx - lo);
}

/** `sorted` must already be ascending. */
function median(sorted: number[]): number {
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 !== 0 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

/** "6–9%" (or "7%" when min and max round to the same value). */
function formatAbvRange(range: { min: number; max: number }): string {
  const fmt = (v: number) => {
    const rounded = Math.round(v * 10) / 10;
    return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1);
  };
  const min = fmt(range.min);
  const max = fmt(range.max);
  return min === max ? `${min}%` : `${min}–${max}%`;
}

/**
 * Claim is idempotent server-side, so one silent retry costs nothing — same
 * idiom as `postSwipeWithRetry` above. AuthContext's own
 * claimGuestSessionIfAny may have claimed this token already during
 * `register()`; the duplicate here simply gets the idempotent 200.
 */
async function claimGuestSessionWithRetry(claimToken: string): Promise<void> {
  try {
    await claimGuestSession(claimToken);
  } catch (err) {
    console.log('[BierhoppenGuest] Claim failed, retrying once:', err);
    try {
      await claimGuestSession(claimToken);
    } catch (err2) {
      console.log('[BierhoppenGuest] Claim retry also failed, giving up silently:', err2);
    }
  }
}

/**
 * Same framing as app/(auth)/register.tsx's error handling: "already
 * exists" gets the friendly emailTaken message, everything else surfaces
 * the backend's own validation text (e.g. a rejected password) inline.
 */
function signupErrorMessage(err: unknown): string {
  const message = err instanceof Error ? err.message : '';
  if (message.toLowerCase().includes('already exists')) return t('auth.emailTaken');
  return message || t('guest.signupGenericError');
}

const styles = StyleSheet.create({
  introWrap: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    paddingTop: spacing.xl,
    paddingBottom: spacing.xl,
  },
  logo: {
    width: 96,
    height: 96,
    marginBottom: spacing.lg,
  },
  // Small quiet brand mark above every post-intro stage (item 3) — the big
  // `logo` above is intro-only.
  smallLogo: {
    width: 120,
    height: 40,
    alignSelf: 'center',
    marginTop: spacing.sm,
    marginBottom: spacing.xs,
  },
  introTitle: {
    ...type.display,
    textAlign: 'center',
  },
  introPitch: {
    ...type.serifLarge,
    color: colors.textMuted,
    textAlign: 'center',
    marginTop: spacing.sm,
    maxWidth: 320,
  },
  introButton: {
    marginTop: spacing.xl,
    width: '100%',
  },
  errorText: {
    ...type.caption,
    color: colors.error,
    textAlign: 'center',
    marginTop: spacing.sm,
  },
  // Slim swiping-stage header: logo + compact progress + compact pack
  // button, one row, ~44px including its own vertical padding — replaces
  // the old logo block + progress line + exit button + two hint lines so
  // the card stack below gets nearly all the freed height.
  swipeHeaderGradient: {
    position: 'absolute',
    top: 0,
    // Far past the content column on both sides so the band reads
    // full-bleed on desktop too (the column is centered at max 520).
    left: -1000,
    right: -1000,
    height: 150,
  },
  swipeHeaderRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: spacing.sm,
    paddingTop: spacing.md,
    paddingBottom: spacing.md,
    minHeight: 64,
  },
  swipeHeaderLogo: {
    width: 120,
    height: 42,
  },
  swipeHeaderProgress: {
    ...type.label,
    flex: 1,
    textAlign: 'left',
  },
  swipeHeaderRight: {
    flex: 1,
    alignItems: 'flex-end',
  },
  swipeHeaderPackButton: {
    flexShrink: 0,
  },
  // Measures the real space left for the stack (see handleStackWrapLayout
  // above) — flex: 1 so it claims exactly the leftover column height. A
  // small bottom margin only (PO: "just needs a margin/padding from the
  // bottom") — the slimmer header above is what actually frees up the
  // height the card now uses.
  stackWrap: {
    flex: 1,
    marginBottom: spacing.sm,
  },
  interstitialWrap: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: spacing.lg,
  },
  interstitialTitle: {
    ...type.title,
    textAlign: 'center',
    marginBottom: spacing.xl,
    maxWidth: 320,
  },
  interstitialButton: {
    width: '100%',
    marginBottom: spacing.sm,
  },
  formHead: {
    alignItems: 'center',
    paddingTop: spacing.lg,
    paddingBottom: spacing.md,
  },
  formTitle: {
    ...type.title,
    textAlign: 'center',
  },
  formBody: {
    fontFamily: fonts.serif,
    fontSize: 15,
    lineHeight: 21,
    color: colors.textMuted,
    textAlign: 'center',
    marginTop: spacing.xs,
    maxWidth: 320,
  },
  likedRecapWrap: {
    marginBottom: spacing.sm,
  },
  likedRecapRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: spacing.sm,
  },
  likedThumb: {
    width: 44,
    height: 44,
    borderRadius: borderRadius.sm,
    backgroundColor: colors.surfaceLow,
  },
  likedThumbEmpty: {
    alignItems: 'center',
    justifyContent: 'center',
  },
  likedMoreChip: {
    width: 44,
    height: 44,
    borderRadius: borderRadius.sm,
    backgroundColor: colors.surfaceHigh,
    alignItems: 'center',
    justifyContent: 'center',
  },
  likedMoreText: {
    fontFamily: fonts.heading,
    fontSize: 13,
    color: colors.textMuted,
  },
  formCard: {
    marginBottom: spacing.md,
  },
  fieldLabel: {
    ...type.label,
    marginBottom: spacing.sm,
  },
  budgetLabel: {
    marginTop: spacing.lg,
  },
  stepperRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: spacing.lg,
  },
  stepperButton: {
    width: 40,
    height: 40,
    borderRadius: 20,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: colors.surfaceHigh,
    borderWidth: 1,
    borderColor: colors.borderStrong,
  },
  stepperButtonDisabled: {
    opacity: 0.4,
  },
  stepperValue: {
    fontFamily: fonts.headingBold,
    fontSize: 22,
    color: colors.text,
    minWidth: 32,
    textAlign: 'center',
  },
  budgetRow: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: colors.surfaceLow,
    borderRadius: borderRadius.md,
    paddingHorizontal: spacing.md,
  },
  budgetPrefix: {
    fontFamily: fonts.heading,
    fontSize: 20,
    color: colors.primary,
    marginRight: spacing.xs,
  },
  budgetInput: {
    flex: 1,
    fontFamily: fonts.headingBold,
    fontSize: 22,
    color: colors.text,
    paddingVertical: 10,
  },
  chipRow: {
    flexDirection: 'row',
    gap: spacing.sm,
    marginTop: spacing.sm,
  },
  chip: {
    paddingHorizontal: spacing.md,
    paddingVertical: 8,
    borderRadius: borderRadius.pill,
    backgroundColor: colors.surfaceHigh,
    borderWidth: 1,
    borderColor: colors.border,
  },
  chipActive: {
    backgroundColor: colors.primary,
    borderColor: colors.primary,
  },
  chipText: {
    fontFamily: fonts.heading,
    fontSize: 13,
    color: colors.text,
  },
  chipTextActive: {
    color: colors.background,
  },
  packErrorText: {
    textAlign: 'left',
    marginTop: spacing.md,
  },
  buildButton: {
    marginTop: spacing.lg,
  },
  backToSwipingWrap: {
    alignItems: 'center',
    marginTop: spacing.md,
  },
  backToSwipingText: {
    fontFamily: fonts.heading,
    fontSize: 13,
    letterSpacing: 0.3,
    color: colors.primary,
  },
  backToSwipingTextDisabled: {
    opacity: 0.5,
  },
  resultRow: {
    marginBottom: spacing.sm,
  },
  resultRowInner: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.sm,
    padding: spacing.md,
  },
  resultThumb: {
    width: 48,
    height: 48,
    borderRadius: borderRadius.sm,
    backgroundColor: colors.surfaceLow,
  },
  resultThumbEmpty: {
    alignItems: 'center',
    justifyContent: 'center',
  },
  resultText: {
    flex: 1,
  },
  resultName: {
    fontFamily: fonts.heading,
    fontSize: 15,
    lineHeight: 20,
    letterSpacing: 0.3,
    color: colors.text,
  },
  resultMeta: {
    fontSize: 12,
    color: colors.textMuted,
    marginTop: 1,
  },
  resultRating: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 3,
    marginTop: 2,
  },
  resultRatingText: {
    fontFamily: fonts.heading,
    fontSize: 12,
    color: colors.text,
  },
  resultPrice: {
    fontFamily: fonts.heading,
    fontSize: 15,
    color: colors.primary,
  },
  resultListEditing: {
    opacity: 0.5,
  },
  resultRightCol: {
    alignItems: 'flex-end',
    gap: spacing.xs,
  },
  resultRowActions: {
    flexDirection: 'row',
    gap: spacing.xs,
  },
  resultRowActionButton: {
    width: 26,
    height: 26,
    borderRadius: borderRadius.pill,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: colors.surfaceLow,
  },
  resultRowActionButtonDisabled: {
    opacity: 0.4,
  },
  resultRowActionButtonPressed: {
    opacity: 0.7,
  },
  resultEditActionsRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: spacing.md,
  },
  respinButton: {
    flexShrink: 0,
  },
  editLinkText: {
    fontFamily: fonts.serif,
    fontSize: 13,
    color: colors.primary,
  },
  editLinkTextDisabled: {
    opacity: 0.5,
  },
  totalRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingVertical: spacing.sm,
    marginTop: spacing.xs,
    marginBottom: spacing.md,
  },
  totalLabel: {
    fontFamily: fonts.headingBold,
    fontSize: 17,
    color: colors.text,
  },
  totalBudget: {
    fontFamily: fonts.heading,
    fontSize: 12,
    letterSpacing: 0.5,
    textTransform: 'uppercase',
    color: colors.success,
  },
  totalBudgetOver: {
    color: colors.warning,
  },
  orderButton: {
    marginBottom: spacing.lg,
  },
  tasteCard: {
    marginBottom: spacing.lg,
  },
  tasteTitle: {
    fontFamily: fonts.heading,
    fontSize: 15,
    letterSpacing: 0.3,
    color: colors.text,
    marginBottom: spacing.sm,
  },
  tasteChipRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: spacing.sm,
    marginBottom: spacing.sm,
  },
  tasteChip: {
    paddingHorizontal: spacing.md,
    paddingVertical: 6,
    borderRadius: borderRadius.pill,
    backgroundColor: colors.primary + '22',
  },
  tasteChipText: {
    fontFamily: fonts.heading,
    fontSize: 12,
    letterSpacing: 0.3,
    color: colors.primary,
  },
  tasteLine: {
    fontFamily: fonts.serif,
    fontSize: 14,
    lineHeight: 20,
    color: colors.text,
    marginBottom: spacing.xs,
  },
  tasteMutedLine: {
    fontFamily: fonts.serif,
    fontSize: 13,
    lineHeight: 19,
    color: colors.textMuted,
    marginBottom: spacing.xs,
  },
  tasteClosing: {
    fontFamily: fonts.serif,
    fontSize: 14,
    lineHeight: 20,
    color: colors.textMuted,
    marginTop: spacing.xs,
  },
  tasteSearchLinkWrap: {
    marginTop: spacing.sm,
  },
  tasteSearchLinkText: {
    fontFamily: fonts.heading,
    fontSize: 12,
    letterSpacing: 0.3,
    color: colors.primary,
  },
  nudgeCard: {
    marginBottom: spacing.xl,
  },
  nudgeTitle: {
    fontFamily: fonts.heading,
    fontSize: 15,
    letterSpacing: 0.3,
    color: colors.text,
    marginBottom: spacing.xs,
  },
  nudgeBody: {
    fontFamily: fonts.serif,
    fontSize: 14,
    lineHeight: 20,
    color: colors.textMuted,
  },
  nudgeButton: {
    marginTop: spacing.md,
  },
  signupInput: {
    marginTop: spacing.md,
    backgroundColor: colors.surfaceLow,
    borderRadius: borderRadius.md,
    padding: spacing.md,
    fontSize: 15,
    color: colors.text,
    borderWidth: 1,
    borderColor: colors.border,
  },
  signupInputSpacing: {
    marginTop: spacing.sm,
  },
  signupErrorText: {
    textAlign: 'left',
    marginTop: spacing.sm,
    marginBottom: 0,
  },
  loginLinkWrap: {
    alignItems: 'center',
    marginTop: spacing.md,
  },
  loginLinkText: {
    fontFamily: fonts.serif,
    fontSize: 13,
    color: colors.textMuted,
  },
  loginLinkHighlight: {
    fontFamily: fonts.heading,
    color: colors.primary,
  },
  successWrap: {
    alignItems: 'center',
  },
  successText: {
    textAlign: 'center',
  },
  successIconWrap: {
    width: 44,
    height: 44,
    borderRadius: borderRadius.pill,
    backgroundColor: colors.success + '1a',
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: spacing.sm,
  },
});
