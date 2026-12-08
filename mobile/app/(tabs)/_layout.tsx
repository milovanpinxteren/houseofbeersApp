import { Tabs, router, useNavigation } from 'expo-router';
import { Image, Platform, Pressable, StyleSheet, View, Text, TouchableOpacity } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { useFocusEffect } from '@react-navigation/native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { useLanguage } from '../../src/context/LanguageContext';
import { t } from '../../src/i18n';
import { colors, fonts, borderRadius } from '../../src/theme/colors';
import { useState, useCallback, useEffect } from 'react';
import { getFavorites } from '../../src/api/recommendations';
import { getUnreadCount } from '../../src/api/community';
import { HeaderProfileButton } from '../../src/components/HeaderProfileButton';

function LogoTitle() {
  return (
    <TouchableOpacity onPress={() => router.replace('/(tabs)')} activeOpacity={0.7}>
      <Image
        source={require('../../assets/logo.png')}
        style={styles.logo}
        resizeMode="contain"
      />
    </TouchableOpacity>
  );
}

/**
 * Back arrow for the profile screen, which no longer has a tab of its own.
 *
 * Profile is still a tab route (so the bar stays visible), which means the
 * navigator renders no native back button — but the only way in is now the
 * header avatar, so it needs a way out. Deliberately the same chevron as the
 * sub-screen stacks (src/navigation/subStack.tsx): to the user this is a
 * pushed screen, so it must look like one.
 */
function ProfileBackButton() {
  function handlePress() {
    if (router.canGoBack()) {
      router.back();
      return;
    }
    // No history at all (the /profile deep link on a cold start): home.
    router.replace('/');
  }
  return (
    <Pressable
      onPress={handlePress}
      accessibilityRole="button"
      accessibilityLabel={t('common.back')}
      hitSlop={{ top: 12, bottom: 12, left: 12, right: 12 }}
      style={({ pressed }) => [styles.backButton, pressed && styles.backButtonPressed]}
    >
      <Ionicons name="chevron-back" size={26} color={colors.text} />
    </Pressable>
  );
}

const TAB_ICON_SIZE = 26;

/**
 * One tab icon: outline when idle, filled inside a beige pill when focused.
 *
 * The pill is what carries the active state at this size — tint alone reads as
 * a lighter icon, not as "you are here". It lives inside the stock tab bar
 * (tabBarIcon only), so none of react-navigation's layout, a11y or press
 * behaviour has to be reimplemented.
 */
function TabBarIcon({
  name,
  focused,
  color,
  badgeCount = 0,
}: {
  name: 'home' | 'compass' | 'people' | 'star';
  focused: boolean;
  color: string;
  badgeCount?: number;
}) {
  return (
    <View style={[styles.iconPill, focused && styles.iconPillFocused]}>
      {/* Inner wrapper hugs the glyph so the badge stays pinned to the icon
          instead of to the pill's padded edge. */}
      <View style={styles.iconWrap}>
        <Ionicons
          name={focused ? name : `${name}-outline`}
          size={TAB_ICON_SIZE}
          color={color}
        />
        {badgeCount > 0 && (
          <View style={styles.badge}>
            <Text style={styles.badgeText} allowFontScaling={false}>
              {badgeCount > 9 ? '9+' : badgeCount}
            </Text>
          </View>
        )}
      </View>
    </View>
  );
}

export default function TabsLayout() {
  const { language } = useLanguage();
  const navigation = useNavigation();
  const insets = useSafeAreaInsets();
  const [unreadCount, setUnreadCount] = useState(0);

  const refreshBadges = useCallback(() => {
    getUnreadCount()
      .then((data) => setUnreadCount(data.unread_count))
      .catch(() => {});
  }, []);

  useFocusEffect(refreshBadges);

  // Refresh badges on any navigation state change (e.g. returning from a chat),
  // so the unread count updates after conversations are read.
  useEffect(() => {
    const unsubscribe = navigation.addListener('state', refreshBadges);
    return unsubscribe;
  }, [navigation, refreshBadges]);

  return (
    <Tabs
      // Back (header arrow bubbling up, Android hardware back) returns to the
      // previously focused tab instead of the default "always first tab", so
      // sub-screens opened from e.g. Ontdek go back to Ontdek, not Home.
      backBehavior="history"
      screenOptions={{
        tabBarActiveTintColor: colors.primary,
        tabBarInactiveTintColor: colors.textMuted,
        tabBarStyle: {
          backgroundColor: colors.surfaceLow,
          // No hairline: the outline→filled icon swap plus tint carries the
          // active state; the bar separates from content by elevation alone.
          borderTopWidth: 0,
          // Grow by the device's bottom inset so the bar sits above the
          // system gesture/navigation area instead of underneath it.
          // Taller than the old 60 to fit the focus pill around the icon.
          height: 64 + insets.bottom,
          paddingTop: 6,
          paddingBottom: 8 + insets.bottom,
        },
        // The bar is fixed-height, so labels must not follow the system font
        // scale: on phones with enlarged text the scaled label overflowed the
        // bar and its descenders (g, j, y) were clipped.
        tabBarAllowFontScaling: false,
        tabBarLabelStyle: {
          fontSize: 11,
          lineHeight: 14,
          fontWeight: '600',
          letterSpacing: 0.3,
        },
        headerStyle: { backgroundColor: colors.background },
        headerShadowVisible: false,
        headerTintColor: colors.text,
        headerTitleStyle: {
          fontFamily: fonts.heading,
          fontSize: 17,
          letterSpacing: 0.6,
        },
        headerTitleAlign: 'center',
      }}
    >
      <Tabs.Screen
        name="index"
        options={{
          headerTitle: () => <LogoTitle />,
          headerRight: () => <HeaderProfileButton />,
          tabBarLabel: t('tabs.home'),
          tabBarIcon: ({ color, focused }) => (
            <TabBarIcon name="home" focused={focused} color={color} />
          ),
        }}
      />
      <Tabs.Screen
        name="ontdek"
        options={{
          title: t('tabs.discover'),
          headerRight: () => <HeaderProfileButton />,
          tabBarLabel: t('tabs.discover'),
          tabBarIcon: ({ color, focused }) => (
            <TabBarIcon name="compass" focused={focused} color={color} />
          ),
        }}
      />
      <Tabs.Screen
        name="community"
        options={{
          title: t('tabs.community'),
          headerRight: () => <HeaderProfileButton />,
          tabBarLabel: t('tabs.community'),
          tabBarIcon: ({ color, focused }) => (
            <TabBarIcon
              name="people"
              focused={focused}
              color={color}
              badgeCount={unreadCount}
            />
          ),
        }}
      />
      <Tabs.Screen
        name="loyalty"
        options={{
          title: t('tabs.loyalty'),
          headerRight: () => <HeaderProfileButton />,
          tabBarLabel: t('tabs.loyalty'),
          tabBarIcon: ({ color, focused }) => (
            <TabBarIcon name="star" focused={focused} color={color} />
          ),
        }}
      />
      <Tabs.Screen
        name="profile"
        options={{
          title: t('tabs.profile'),
          // Out of the bottom bar, into the header avatar on the four tabs
          // above. The route stays reachable (router.push('/profile'), the
          // `/profile` deep link) — only its tab button is gone. No header
          // avatar here: it would link to the screen you are on.
          href: null,
          headerLeft: () => <ProfileBackButton />,
        }}
      />
      <Tabs.Screen
        name="favorites"
        options={{
          href: null,
          headerShown: false,
        }}
      />
      <Tabs.Screen
        name="(profile)"
        options={{
          href: null,
          headerShown: false,
          // Trim the nested stack when leaving; together with the stale-stack
          // collapse in src/navigation/subStack.tsx this keeps back from ever
          // landing on a screen left over from an earlier visit.
          popToTopOnBlur: true,
        }}
      />
      <Tabs.Screen
        name="(community)"
        options={{
          href: null,
          headerShown: false,
          popToTopOnBlur: true,
        }}
      />
    </Tabs>
  );
}

const styles = StyleSheet.create({
  logo: {
    height: 30,
    width: 124,
  },
  // Same metrics as the sub-stack back button: the wider web padding keeps the
  // chevron off the viewport edge, hitSlop carries the 44pt target.
  backButton: {
    paddingHorizontal: Platform.OS === 'web' ? 12 : 4,
    justifyContent: 'center',
  },
  backButtonPressed: {
    opacity: 0.6,
  },
  iconPill: {
    paddingHorizontal: 16,
    paddingVertical: 4,
    borderRadius: borderRadius.pill,
    backgroundColor: 'transparent',
  },
  iconPillFocused: {
    // Beige at 14%: visible as a lit surface, still dark enough that the
    // filled icon stays the brightest thing in the bar.
    backgroundColor: 'rgba(213, 200, 173, 0.14)',
  },
  iconWrap: {
    justifyContent: 'center',
    alignItems: 'center',
  },
  badge: {
    position: 'absolute',
    right: -6,
    top: -3,
    backgroundColor: colors.error,
    borderRadius: 8,
    minWidth: 16,
    height: 16,
    justifyContent: 'center',
    alignItems: 'center',
    paddingHorizontal: 4,
  },
  badgeText: {
    color: '#fff',
    fontSize: 10,
    fontWeight: '700',
  },
});
