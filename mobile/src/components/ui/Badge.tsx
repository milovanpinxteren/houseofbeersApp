import { StyleSheet, Text, View } from 'react-native';
import { colors, borderRadius, fonts } from '../../theme/colors';

interface BadgeProps {
  value: number | string;
  color?: string;
  /**
   * Translucent-background / colored-text chip (status indicators) instead
   * of the default solid-pill unread-count look. Default false keeps every
   * existing call site (unread counts, etc.) pixel-identical.
   */
  soft?: boolean;
}

export function Badge({ value, color = colors.primary, soft = false }: BadgeProps) {
  return (
    <View
      style={[
        styles.badge,
        soft && styles.softBadge,
        { backgroundColor: soft ? color + '22' : color },
      ]}
    >
      <Text style={[styles.text, soft && styles.softText, soft && { color }]}>{value}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  badge: {
    minWidth: 20,
    height: 20,
    borderRadius: borderRadius.pill,
    paddingHorizontal: 6,
    justifyContent: 'center',
    alignItems: 'center',
  },
  softBadge: {
    minWidth: undefined,
    height: undefined,
    paddingHorizontal: 8,
    paddingVertical: 3,
  },
  text: {
    color: colors.background,
    fontSize: 11,
    fontWeight: '700',
  },
  softText: {
    fontFamily: fonts.heading,
    fontSize: 10,
    fontWeight: undefined,
    letterSpacing: 1,
    textTransform: 'uppercase',
  },
});
