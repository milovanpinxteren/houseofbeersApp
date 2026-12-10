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
import { useBreakpoint } from '../../src/hooks/useBreakpoint';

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
 * Left-rail width on desktop web (>= BREAKPOINT_DESKTOP).
 *
 * react-navigation's own sidebar default (`getDefaultSidebarWidth`) is a
 * drawer-sized 360pt, meant for a drawer full of long labels — far too wide
 * for four short tab labels beside a 26pt icon. 220 is just enough for the
 * icon, its gap, and the longest label ("Community" in Oswald condensed at
 * the existing 11px tabBarLabelStyle) plus the bar's own uikit padding
 * (15pt start/end), with room to spare.
 */
const RAIL_WIDTH = 220;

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
  const { isDesktop } = useBreakpoint();

  // Platform.OS === 'web' keeps this false on every native build, even an
  // iPad in landscape that is wide enough to cross BREAKPOINT_DESKTOP: the
  // rail is a web-only layout, native must stay byte-identical to the
  // existing bottom bar regardless of width.
  const isDesktopRail = Platform.OS === 'web' && isDesktop;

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

  // @react-navigation/bottom-tabs (7.15+) renders a left/right nav-rail
  // natively when tabBarPosition is 'left'/'right' — same BottomTabBar,
  // BottomTabItem and TabBarIcon as the bottom bar, just laid out in a
  // column instead of a row (see BottomTabView: it switches the outer
  // flexDirection to 'row' and puts the tab bar before the screen content,
  // so the content area is never underneath it). That means every
  // tabBarIcon/tabBarLabel/tabBarActiveBackgroundColor/tabBarItemStyle
  // option below already applies unchanged to the rail: nothing icon- or
  // badge-related has to be duplicated for the two orientations, only the
  // bar's own container style differs (width/border instead of
  // height/border). The `href: null` screens (profile, favorites, the two
  // nested-stack groups) are hidden via tabBarItemStyle: { display: 'none' }
  // (set by expo-router's href shortcut in TabsClient), which collapses to
  // zero size in a column exactly like it does in a row today — no extra
  // filtering needed for the rail.
  const tabBarStyle = isDesktopRail
    ? {
        backgroundColor: colors.surfaceLow,
        borderRightWidth: 1,
        borderRightColor: 'rgba(213, 200, 173, 0.08)',
        width: RAIL_WIDTH,
        // Overrides react-navigation's own 360pt drawer-width default
        // (getDefaultSidebarWidth), which would otherwise win as the
        // larger of the two since minWidth is a lower bound.
        minWidth: RAIL_WIDTH,
      }
    : {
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
      };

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
        // 'left' lays the same bar out as a column instead of a row (see the
        // tabBarStyle comment above). Below BREAKPOINT_DESKTOP, and on every
        // native build, this is exactly 'bottom' — the untouched default.
        tabBarPosition: isDesktopRail ? 'left' : 'bottom',
        // Forced explicitly only for the rail: react-navigation's own
        // heuristic for beside-icon vs below-icon sums a per-route max width
        // (including the hidden href:null routes) against the window width,
        // which is the wrong basis here. Leaving it undefined off the rail
        // keeps the exact pre-existing below-icon behaviour (including
        // whatever it already does in native landscape, which this task
        // does not touch).
        tabBarLabelPosition: isDesktopRail ? 'beside-icon' : undefined,
        tabBarStyle,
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
