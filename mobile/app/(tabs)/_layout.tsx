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
 * Bottom-bar height, excluding the device's bottom inset.
 *
 * react-navigation hands the icon a FIXED 28pt slot and gives the label
 * whatever is left, with overflow:hidden — so one tab item needs
 * 28 (icon slot) + 14 (label lineHeight) + 10 (the item's own padding: 5) = 52.
 * The active highlight is inset from the bar by TAB_ITEM_MARGIN_V on both
 * sides, which costs another 2x4, and the bar's own padding another 2+4:
 * 52 + 8 + 6 = 66, so 68 keeps 2pt of slack. At 64 the label box was squeezed
 * to 11pt and "Community" lost the descender on its y.
 */
const TAB_BAR_HEIGHT = 68;
const TAB_ITEM_MARGIN_V = 4;

/** Tab-screen header height, excluding the status-bar inset. */
const HEADER_HEIGHT = 72;

/**
 * One tab icon: outline when idle, filled when focused.
 *
 * The active state itself is carried by the highlight behind the whole tab
 * item (tabBarActiveBackgroundColor + styles.tabItem), not by anything here —
 * this helper only does the filled/outline swap and anchors the unread badge
 * to the glyph. It lives inside the stock tab bar (tabBarIcon only), so none
 * of react-navigation's layout, a11y or press behaviour has to be
 * reimplemented.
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
    // The wrapper hugs the glyph so the badge stays pinned to the icon instead
    // of to the edge of the tab item's (much wider) highlight.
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
        // The active state is a rounded rectangle behind the WHOLE tab item,
        // icon and label together. react-navigation paints this colour on the
        // item's inner pressable (which fills the item) and hard-codes that
        // pressable's own radius to 0, so the rounding has to come from the
        // outer item box: styles.tabItem clips it with overflow:'hidden'.
        // Beige at 14%: visible as a lit surface, still dark enough that the
        // filled icon stays the brightest thing in the bar.
        tabBarActiveBackgroundColor: 'rgba(213, 200, 173, 0.14)',
        tabBarItemStyle: styles.tabItem,
        tabBarStyle: {
          backgroundColor: colors.surfaceLow,
          // Beige at 8%: just enough to draw the bar's top edge when a screen
          // scrolls a light surface right up against it. Elevation alone left
          // the boundary ambiguous on the darker screens.
          borderTopWidth: 1,
          borderTopColor: 'rgba(213, 200, 173, 0.08)',
          // Grow by the device's bottom inset so the bar sits above the
          // system gesture/navigation area instead of underneath it.
          // See TAB_BAR_HEIGHT for the vertical budget; the bar's own padding
          // is deliberately small because the highlight's margin now supplies
          // most of the breathing room.
          height: TAB_BAR_HEIGHT + insets.bottom,
          paddingTop: 2,
          paddingBottom: 4 + insets.bottom,
        },
        // The bar is fixed-height, so labels must not follow the system font
        // scale: on phones with enlarged text the scaled label overflowed the
        // bar and its descenders (g, j, y) were clipped.
        tabBarAllowFontScaling: false,
        tabBarLabelStyle: {
          // Oswald, same as every other label in the app. No fontWeight here:
          // the weight is baked into the family (Oswald_500Medium) and RN Web
          // will not synthesise one on a loaded font — asking for 600 next to
          // a 500 file only risks a faux-bold or a fallback.
          fontFamily: fonts.heading,
          fontSize: 11,
          lineHeight: 14,
          letterSpacing: 0.6,
        },
        // Taller than react-navigation's 64pt default, so the wordmark and the
        // avatar both get room. The header's status-bar spacer lives INSIDE
        // this height, hence + insets.top: without it the content area would
        // shrink by the inset on devices that have one.
        headerStyle: {
          backgroundColor: colors.background,
          height: HEADER_HEIGHT + insets.top,
        },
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
  // The asset is 1022x606 (aspect 1.686), a pure-white wordmark on
  // transparency. The old 30x124 box was far wider than that ratio, so
  // resizeMode="contain" letterboxed the mark down to ~51pt wide with 73pt of
  // dead space beside it — which is why it read as small. Box the logo at its
  // true ratio so 40pt of height is 40pt of actual wordmark.
  logo: {
    height: 40,
    width: 67,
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
  // The box the active highlight is painted in. The margins inset it from the
  // bar so the highlight reads as a lifted surface rather than a full-bleed
  // band; overflow:'hidden' is what makes the radius bite, because
  // react-navigation puts the background colour on a child of this view.
  tabItem: {
    marginHorizontal: 6,
    marginVertical: TAB_ITEM_MARGIN_V,
    borderRadius: borderRadius.md,
    overflow: 'hidden',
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
