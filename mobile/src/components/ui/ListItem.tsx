import { ReactNode, useState } from 'react';
import { Platform, Pressable, StyleSheet, Text, View } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { colors, spacing } from '../../theme/colors';
import { Badge } from './Badge';

type IconName = keyof typeof Ionicons.glyphMap;

interface ListItemProps {
  icon?: IconName;
  iconColor?: string;
  label: string;
  subtitle?: string;
  badge?: number | string;
  right?: ReactNode;
  chevron?: boolean;
  onPress?: () => void;
  last?: boolean;
}

/** Row for menu/settings lists. Use inside a Card with padded={false}. */
export function ListItem({
  icon, iconColor = colors.primary, label, subtitle,
  badge, right, chevron = true, onPress, last,
}: ListItemProps) {
  // Hover/focus affordance only applies when the row is actually pressable
  // — rows rendered with no onPress (chevron={false}, no handler) must not
  // look clickable. Hover and focus are no-ops on iOS/Android (those events
  // never fire there), so the native render path is unaffected.
  const [isHovered, setIsHovered] = useState(false);
  const [isFocused, setIsFocused] = useState(false);

  return (
    <Pressable
      onPress={onPress}
      disabled={!onPress}
      onHoverIn={Platform.OS === 'web' && onPress ? () => setIsHovered(true) : undefined}
      onHoverOut={Platform.OS === 'web' && onPress ? () => setIsHovered(false) : undefined}
      onFocus={Platform.OS === 'web' && onPress ? () => setIsFocused(true) : undefined}
      onBlur={Platform.OS === 'web' && onPress ? () => setIsFocused(false) : undefined}
      style={({ pressed }) => [
        styles.row,
        !last && styles.divider,
        onPress && styles.webCursor,
        isHovered && !pressed && onPress && styles.webHover,
        isFocused && onPress && styles.webFocus,
        pressed && onPress && { backgroundColor: colors.surfaceHigh },
      ]}
    >
      {icon && (
        <View style={styles.iconWrap}>
          <Ionicons name={icon} size={20} color={iconColor} />
        </View>
      )}
      <View style={styles.content}>
        <Text style={styles.label}>{label}</Text>
        {subtitle ? <Text style={styles.subtitle} numberOfLines={1}>{subtitle}</Text> : null}
      </View>
      {badge !== undefined && <Badge value={badge} />}
      {right}
      {chevron && onPress && (
        <Ionicons name="chevron-forward" size={18} color={colors.textMuted} />
      )}
    </Pressable>
  );
}

const styles = StyleSheet.create({
  row: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingVertical: 14,
    paddingHorizontal: spacing.md,
    gap: spacing.md,
  },
  divider: {
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: colors.border,
  },
  iconWrap: {
    width: 38,
    height: 38,
    borderRadius: 12,
    backgroundColor: colors.primary + '14',
    justifyContent: 'center',
    alignItems: 'center',
  },
  content: {
    flex: 1,
  },
  label: {
    fontSize: 15,
    fontWeight: '500',
    color: colors.text,
  },
  subtitle: {
    fontSize: 12,
    color: colors.textMuted,
    marginTop: 2,
  },
  // Web-only; each resolves to {} on native so merging it is a no-op there.
  // A lighter tint than the `pressed` background above, so hover reads as
  // "about to be pressed" rather than duplicating the press feedback.
  webCursor: {
    ...(Platform.OS === 'web' ? { cursor: 'pointer' } : {}),
  } as any,
  webHover: {
    ...(Platform.OS === 'web' ? { backgroundColor: colors.primary + '0A' } : {}),
  } as any,
  webFocus: {
    ...(Platform.OS === 'web'
      ? {
          outlineWidth: 2,
          outlineColor: colors.primary,
          outlineStyle: 'solid',
          outlineOffset: -2,
        }
      : {}),
  } as any,
});
