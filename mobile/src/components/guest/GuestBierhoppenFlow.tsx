import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Image,
  Linking,
  Pressable,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { useRouter } from 'expo-router';
import { t } from '../../i18n';
import { colors, spacing, borderRadius, fonts, type } from '../../theme/colors';
import { Button, Card, EmptyState, Screen } from '../ui';
import {
  BierhoppenCardStack,
  BierhoppenStackHandle,
  priceLabel,
} from '../BierhoppenCard';
import { SwipeCard, SwipeVerdict } from '../../api/swipe';
import { ApiError } from '../../api/client';
import { useAuth } from '../../context/AuthContext';
import {
  buildGuestPack,
  claimGuestSession,
  GuestPackErrorCode,
  GuestPackResult,
  isGuestDeckEnabled,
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

type Stage = 'intro' | 'unavailable' | 'swiping' | 'form' | 'building' | 'result';

const DEFAULT_COUNT = 6;
const MIN_COUNT = 1;
const MAX_COUNT = 10;
const DEFAULT_BUDGET = 25;
const MIN_BUDGET = 5;
const MAX_BUDGET = 250;
const BUDGET_CHIPS = [15, 25, 50];

// Mirrors the backend rule (same constant as app/(auth)/register.tsx), so
// the inline mini-signup's message agrees with the server.
const PASSWORD_MIN_LENGTH = 8;

export default function GuestBierhoppenFlow() {
  const router = useRouter();
  const { register } = useAuth();
  const stackRef = useRef<BierhoppenStackHandle>(null);
  const signupPasswordRef = useRef<TextInput>(null);

  // ---- Session state (persisted to localStorage, see guestSession.ts) ----
  const [token, setToken] = useState<string | null>(() => loadGuestSession()?.token ?? null);
  const [cards, setCards] = useState<SwipeCard[]>(() => loadGuestSession()?.cards ?? []);
  const [verdicts, setVerdicts] = useState<Record<string, SwipeVerdict>>(
    () => loadGuestSession()?.verdicts ?? {}
  );
  const [stage, setStage] = useState<Stage>(() => {
    const stored = loadGuestSession();
    if (!stored) return 'intro';
    return remainingGuestCards(stored).length > 0 ? 'swiping' : 'form';
  });
  const [starting, setStarting] = useState(false);
  const [startFailed, setStartFailed] = useState(false);

  const remaining = useMemo(
    () => cards.filter((card) => !(card.product_id in verdicts)),
    [cards, verdicts]
  );

  // Keep localStorage in step with every swipe, so a reload resumes exactly
  // where the visitor left off.
  useEffect(() => {
    if (!token) return;
    saveGuestSession({ token, cards, verdicts });
  }, [token, cards, verdicts]);

  // Deck finished -> move on to the pack form automatically.
  useEffect(() => {
    if (stage === 'swiping' && cards.length > 0 && remaining.length === 0) {
      setStage('form');
    }
  }, [stage, cards.length, remaining.length]);

  // ---- Pack form state ----
  const [packCount, setPackCount] = useState(DEFAULT_COUNT);
  const [budgetText, setBudgetText] = useState(String(DEFAULT_BUDGET));
  const [packError, setPackError] = useState<string | null>(null);
  const [packResult, setPackResult] = useState<GuestPackResult | null>(null);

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

  async function handleBuildPack() {
    if (!token || !budgetValid) return;
    setStage('building');
    setPackError(null);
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

  function handleOrder() {
    // No variant carried a usable id (edge case) — belt and braces, the
    // button is also disabled in that case.
    if (!packResult?.cart_url) return;
    Linking.openURL(packResult.cart_url).catch((err) =>
      console.log('[BierhoppenGuest] Open cart error:', err)
    );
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
    return (
      <Screen scroll={false} maxContentWidth={520}>
        <View style={styles.topRow}>
          <Text style={styles.progress}>
            {t('guest.progress', { count: remaining.length, total: cards.length })}
          </Text>
        </View>

        <BierhoppenCardStack
          ref={stackRef}
          cards={remaining}
          onVerdict={handleVerdict}
          favoriteIds={EMPTY_SET}
          busyFavoriteIds={EMPTY_SET}
          onToggleFavorite={() => {}}
          onOrder={() => {}}
          onShare={() => {}}
          hideActions
        />
      </Screen>
    );
  }

  // ---- Pack form / building -----------------------------------------------

  if (stage === 'form' || stage === 'building') {
    const building = stage === 'building';
    return (
      <Screen maxContentWidth={520}>
        <View style={styles.formHead}>
          <Text style={styles.formTitle}>{t('guest.formTitle')}</Text>
          <Text style={styles.formBody}>{t('guest.formBody')}</Text>
        </View>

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
        </Card>
      </Screen>
    );
  }

  // ---- Result -------------------------------------------------------------

  if (stage === 'result' && packResult) {
    return (
      <Screen maxContentWidth={520}>
        <View style={styles.formHead}>
          <Text style={styles.formTitle}>{t('guest.resultTitle')}</Text>
          <Text style={styles.formBody}>
            {t('guest.resultCount', { count: packResult.beers.length })}
          </Text>
        </View>

        {packResult.beers.map((beer) => (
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
                    <Text style={styles.resultRatingText}>{beer.untappd_rating.toFixed(2)}</Text>
                  </View>
                )}
              </View>
              <Text style={styles.resultPrice}>{priceLabel(beer.price)}</Text>
            </View>
          </Card>
        ))}

        <View style={styles.totalRow}>
          <Text style={styles.totalLabel}>
            {t('guest.resultTotal', { price: `€${packResult.pack_value.toFixed(2)}` })}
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

        <Button
          label={t('guest.orderButton')}
          icon="cart"
          onPress={handleOrder}
          disabled={!packResult.cart_url}
          style={styles.orderButton}
        />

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
  return t('guest.packUnavailable');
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
  topRow: {
    paddingTop: spacing.sm,
    paddingBottom: spacing.sm,
  },
  progress: {
    ...type.label,
    textAlign: 'center',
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
