import { Children, isValidElement, ReactNode } from 'react';
import { StyleSheet, View, ViewStyle } from 'react-native';
import { spacing } from '../../theme/colors';
import { useBreakpoint } from '../../hooks/useBreakpoint';

interface CardGridProps {
  children: ReactNode;
  style?: ViewStyle | ViewStyle[];
}

// Horizontal gutter between the two columns. Vertical spacing between rows
// comes for free from each card's own existing marginBottom — this grid
// doesn't add any of its own, so cards don't get double-spaced.
const GAP = spacing.sm;

/**
 * The app's only card-grid mechanism for repeated card lists (rewards,
 * app-shop products, and anything added later). Renders children exactly
 * as today — a plain vertical stack, no wrapper view inserted — below
 * 600px, and as a 2-column wrapping row at 600px and up. Two columns is
 * the ceiling by design; this is a phone-first app and a third tier would
 * need its own design pass, not a drive-by addition here.
 *
 * Each child gets wrapped in a 50%-width column view carrying half the
 * horizontal gap as padding, so a card never has to know it's sitting
 * inside a grid or own any width/flex styling itself. New repeated card
 * lists should use this component instead of hand-rolling a flexWrap +
 * percentage layout — the desktop audit found several of those already
 * (e.g. FavoritesList, AppShopSection), each with its own slightly
 * different gap math.
 */
export function CardGrid({ children, style }: CardGridProps) {
  const { isMedium } = useBreakpoint();

  if (!isMedium) {
    return <>{children}</>;
  }

  // Children.toArray already drops null/undefined/boolean children (the
  // same rule JSX uses when rendering an array), so no extra filter is
  // needed here.
  const items = Children.toArray(children);

  return (
    <View style={[styles.grid, style]}>
      {items.map((child, index) => (
        <View key={isValidElement(child) && child.key != null ? child.key : index} style={styles.column}>
          {child}
        </View>
      ))}
    </View>
  );
}

const styles = StyleSheet.create({
  grid: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    alignItems: 'flex-start',
    marginHorizontal: -GAP / 2,
  },
  column: {
    width: '50%',
    paddingHorizontal: GAP / 2,
  },
});
