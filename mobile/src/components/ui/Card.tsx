import { ReactNode, useState } from 'react';
import { Platform, Pressable, StyleSheet, View, ViewStyle, StyleProp } from 'react-native';
import { colors, spacing, borderRadius } from '../../theme/colors';

interface CardProps {
  children: ReactNode;
  variant?: 'default' | 'elevated' | 'inset' | 'accent';
  onPress?: () => void;
  style?: StyleProp<ViewStyle>;
  padded?: boolean;
}

/**
 * Surface container. Elevation is expressed through background contrast
 * steps, not borders — reserve borders for the 'accent' variant.
 */
export function Card({ children, variant = 'default', onPress, style, padded = true }: CardProps) {
  const base = [
    styles.card,
    variant === 'elevated' && styles.elevated,
    variant === 'inset' && styles.inset,
    variant === 'accent' && styles.accent,
    padded && styles.padded,
    style,
  ];

  // Hover/focus affordance only ever applies to a card that is actually a
  // button (has onPress) — a static card must not look clickable. Hover and
  // focus are no-ops on iOS/Android (those events never fire there), so the
  // native render path is unaffected.
  const [isHovered, setIsHovered] = useState(false);
  const [isFocused, setIsFocused] = useState(false);

  if (onPress) {
    return (
      <Pressable
        onPress={onPress}
        onHoverIn={Platform.OS === 'web' ? () => setIsHovered(true) : undefined}
        onHoverOut={Platform.OS === 'web' ? () => setIsHovered(false) : undefined}
        onFocus={Platform.OS === 'web' ? () => setIsFocused(true) : undefined}
        onBlur={Platform.OS === 'web' ? () => setIsFocused(false) : undefined}
        style={({ pressed }) => [
          ...base,
          styles.webCursor,
          isHovered && !pressed && styles.webHover,
          isFocused && styles.webFocus,
          pressed && { opacity: 0.85, transform: [{ scale: 0.99 }] },
        ]}
      >
        {children}
      </Pressable>
    );
  }
  return <View style={base}>{children}</View>;
}

const styles = StyleSheet.create({
  card: {
    backgroundColor: colors.surface,
    borderRadius: borderRadius.lg,
    overflow: 'hidden',
  },
  padded: {
    padding: spacing.md,
  },
  elevated: {
    backgroundColor: colors.surfaceHigh,
  },
  inset: {
    backgroundColor: colors.surfaceLow,
  },
  accent: {
    backgroundColor: colors.surface,
    borderWidth: 1,
    borderColor: colors.borderStrong,
  },
  // Web-only; each resolves to {} on native so merging it is a no-op there.
  // Opacity (not a background-color swap) so the cue reads the same
  // regardless of which variant/elevation step the card is already on.
  webCursor: {
    ...(Platform.OS === 'web' ? { cursor: 'pointer' } : {}),
  } as any,
  webHover: {
    ...(Platform.OS === 'web' ? { opacity: 0.92 } : {}),
  } as any,
  webFocus: {
    ...(Platform.OS === 'web'
      ? {
          outlineWidth: 2,
          outlineColor: colors.primary,
          outlineStyle: 'solid',
          outlineOffset: 2,
        }
      : {}),
  } as any,
});
