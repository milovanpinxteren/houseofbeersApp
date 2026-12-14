import { useCallback, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { router } from 'expo-router';
import { useFocusEffect } from '@react-navigation/native';
import { t } from '../i18n';
import { colors, spacing, borderRadius, fonts } from '../theme/colors';
import { Card } from './ui';
import { getSwipeDeck, isDeckEnabled } from '../api/swipe';

/**
 * Entry card for Bierhoppen.
 *
 * - default: the Ontdek slot — remaining count or the "done for today" state.
 * - promo: the quiet Home variant, one compact line (temporary; removed in a
 *   later deploy once the feature is established).
 *
 * Renders NOTHING when the API says `enabled: false` or the call fails —
 * same rule as AppShopSection and PickupSection: a section that cannot act
 * does not exist.
 */

const ROUTE = '/(tabs)/(profile)/bierhoppen';
const LIKED_ROUTE = '/(tabs)/(profile)/bierhoppen-liked';

interface DeckState {
  remaining: number;
  deckSize: number;
  completed: boolean;
}

/** Three offset rounded cards — the "there's a stack waiting" cue. */
function StackGlyph() {
  return (
    <View style={styles.glyph}>
      <View style={[styles.glyphCard, styles.glyphBack]} />
      <View style={[styles.glyphCard, styles.glyphMid]} />
      <View style={[styles.glyphCard, styles.glyphFront]}>
        <Ionicons name="beer" size={16} color={colors.primary} />
      </View>
    </View>
  );
}

export function BierhoppenSection({
  variant = 'default',
  refreshSignal,
}: {
  variant?: 'default' | 'promo';
  refreshSignal?: number;
}) {
  const [state, setState] = useState<DeckState | null>(null);

  const load = useCallback(async () => {
    try {
      const deck = await getSwipeDeck();
      if (!isDeckEnabled(deck)) {
        setState(null);
        return;
      }
      setState({
        remaining: deck.remaining,
        deckSize: deck.deck_size,
        completed: deck.completed || deck.remaining === 0,
      });
    } catch (err) {
      // Never retried in a loop; the section simply stays absent.
      console.log('[Bierhoppen] Section load error:', err);
      setState(null);
    }
  }, []);

  useFocusEffect(
    useCallback(() => {
      load();
    }, [load, refreshSignal])
  );

  if (!state) return null;

  const open = () => router.push(ROUTE as any);

  if (variant === 'promo') {
    return (
      <Card variant="accent" onPress={open} style={styles.promoCard}>
        <StackGlyph />
        <View style={styles.promoText}>
          <Text style={styles.promoLabel}>{t('swipe.promoLabel')}</Text>
          <Text style={styles.promoBody}>{t('swipe.promoBody')}</Text>
        </View>
        <Ionicons name="chevron-forward" size={18} color={colors.textMuted} />
      </Card>
    );
  }

  if (state.completed) {
    return (
      <Card style={styles.card}>
        <Pressable onPress={open} style={({ pressed }) => [styles.cardRow, pressed && { opacity: 0.85 }]}>
          <View style={styles.doneIcon}>
            <Ionicons name="checkmark" size={20} color={colors.primary} />
          </View>
          <View style={styles.cardText}>
            <Text style={styles.title}>{t('swipe.sectionDoneTitle')}</Text>
            <Text style={styles.subtitle}>{t('swipe.sectionDoneSubtitle')}</Text>
          </View>
          <Ionicons name="chevron-forward" size={18} color={colors.textMuted} />
        </Pressable>
        <Pressable
          onPress={() => router.push(LIKED_ROUTE as any)}
          style={({ pressed }) => [styles.likedLink, pressed && { opacity: 0.7 }]}
        >
          <Ionicons name="heart-outline" size={14} color={colors.primary} />
          <Text style={styles.likedLinkText}>{t('swipe.likedLink')}</Text>
        </Pressable>
      </Card>
    );
  }

  return (
    <Card variant="accent" onPress={open} style={[styles.card, styles.cardRow]}>
      <StackGlyph />
      <View style={styles.cardText}>
        <Text style={styles.title}>{t('swipe.name')}</Text>
        <Text style={styles.subtitle}>
          {t('swipe.sectionRemaining', { count: state.remaining })}
        </Text>
      </View>
      <Ionicons name="chevron-forward" size={18} color={colors.textMuted} />
    </Card>
  );
}

const styles = StyleSheet.create({
  card: {
    marginBottom: spacing.sm,
  },
  cardRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.md,
  },
  cardText: {
    flex: 1,
  },
  title: {
    fontFamily: fonts.heading,
    fontSize: 17,
    letterSpacing: 0.5,
    color: colors.text,
  },
  subtitle: {
    fontFamily: fonts.serif,
    fontSize: 15,
    color: colors.textMuted,
    marginTop: 1,
  },
  doneIcon: {
    width: 44,
    height: 44,
    borderRadius: 14,
    backgroundColor: colors.primary + '14',
    alignItems: 'center',
    justifyContent: 'center',
  },
  likedLink: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 5,
    marginTop: spacing.sm,
    paddingTop: spacing.sm,
    borderTopWidth: StyleSheet.hairlineWidth,
    borderTopColor: colors.border,
  },
  likedLinkText: {
    fontFamily: fonts.heading,
    fontSize: 12,
    letterSpacing: 0.6,
    textTransform: 'uppercase',
    color: colors.primary,
  },
  promoCard: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.md,
    marginBottom: spacing.sm,
  },
  promoText: {
    flex: 1,
  },
  promoLabel: {
    fontFamily: fonts.heading,
    fontSize: 12,
    letterSpacing: 1.6,
    textTransform: 'uppercase',
    color: colors.primary,
  },
  promoBody: {
    fontFamily: fonts.serif,
    fontSize: 15,
    lineHeight: 21,
    color: colors.textMuted,
    marginTop: 2,
  },
  glyph: {
    width: 44,
    height: 44,
    alignItems: 'center',
    justifyContent: 'center',
  },
  glyphCard: {
    position: 'absolute',
    width: 26,
    height: 34,
    borderRadius: borderRadius.sm,
  },
  glyphBack: {
    // A hairline edge is what makes the fan read against the card surface;
    // surfaceHigh-on-surface alone disappears.
    backgroundColor: colors.surfaceHigh,
    borderWidth: 1,
    borderColor: colors.border,
    transform: [{ rotate: '-14deg' }, { translateX: -7 }],
  },
  glyphMid: {
    backgroundColor: colors.surfaceHigh,
    borderWidth: 1,
    borderColor: colors.border,
    transform: [{ rotate: '8deg' }, { translateX: 6 }],
  },
  glyphFront: {
    backgroundColor: colors.primary + '1F',
    borderWidth: 1,
    borderColor: colors.primary + '40',
    alignItems: 'center',
    justifyContent: 'center',
  },
});
