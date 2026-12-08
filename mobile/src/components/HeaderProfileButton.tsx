import { Pressable, StyleSheet, Text, View } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { router } from 'expo-router';
import { useAuth } from '../context/AuthContext';
import { t } from '../i18n';
import { colors, fonts, spacing } from '../theme/colors';
import { getUserInitials } from '../utils/initials';

/**
 * Profile entry point in the top-right of the tab headers.
 *
 * Account/settings moved out of the bottom bar: it is a destination you visit
 * occasionally, not one of the four places you live in. The avatar is the same
 * initials circle as the identity card on the profile screen itself, so the
 * button and its target read as one thing.
 */
export function HeaderProfileButton() {
  const { user } = useAuth();
  const initials = getUserInitials(user);

  return (
    <Pressable
      onPress={() => router.push('/profile')}
      accessibilityRole="button"
      accessibilityLabel={t('tabs.profile')}
      // Padding (not margin) carries the 44pt tap target: the visible circle
      // stays 34pt while the touchable is 50pt square.
      style={({ pressed }) => [styles.touchable, pressed && styles.pressed]}
    >
      {initials ? (
        <View style={styles.avatar}>
          {/* Fixed-size chrome: the initials must not follow the system font
              scale or they overflow the circle. */}
          <Text style={styles.initials} allowFontScaling={false}>
            {initials}
          </Text>
        </View>
      ) : (
        <Ionicons name="person-circle-outline" size={30} color={colors.primary} />
      )}
    </Pressable>
  );
}

const styles = StyleSheet.create({
  touchable: {
    padding: spacing.sm,
    marginRight: spacing.sm,
    justifyContent: 'center',
    alignItems: 'center',
  },
  pressed: {
    opacity: 0.7,
  },
  avatar: {
    width: 34,
    height: 34,
    borderRadius: 17,
    backgroundColor: colors.surfaceHigh,
    borderWidth: 1,
    borderColor: 'rgba(213, 200, 173, 0.35)',
    justifyContent: 'center',
    alignItems: 'center',
  },
  initials: {
    fontFamily: fonts.heading,
    fontSize: 13,
    lineHeight: 17,
    letterSpacing: 0.8,
    color: colors.primary,
  },
});
