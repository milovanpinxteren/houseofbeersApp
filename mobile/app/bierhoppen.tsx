import { Redirect } from 'expo-router';
import { View, Image, ActivityIndicator, StyleSheet } from 'react-native';
import { useAuth } from '../src/context/AuthContext';
import { colors, spacing } from '../src/theme/colors';
import GuestBierhoppenFlow from '../src/components/guest/GuestBierhoppenFlow';

/**
 * Public entry point for Bierhoppen. A member goes straight to the real
 * screen inside the (profile) sub-stack (same pattern as the /raffle/[id]
 * and /pickup redirects); a visitor with no account gets the guest funnel
 * — this route is deliberately public, so there is no login redirect here.
 */
export default function BierhoppenRoute() {
  const { isLoading, isAuthenticated } = useAuth();

  // Same branded boot screen as app/index.tsx while the auth check runs —
  // a plain spinner here would look like a different app for a beat.
  if (isLoading) {
    return (
      <View style={styles.container}>
        <Image source={require('../assets/logo.png')} style={styles.logo} resizeMode="contain" />
        <ActivityIndicator size="small" color={colors.primary} style={styles.spinner} />
      </View>
    );
  }

  if (isAuthenticated) {
    return <Redirect href={'/(tabs)/(profile)/bierhoppen' as any} />;
  }

  return <GuestBierhoppenFlow />;
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    justifyContent: 'center',
    alignItems: 'center',
    backgroundColor: colors.background,
  },
  logo: {
    width: 140,
    height: 140,
  },
  spinner: {
    marginTop: spacing.lg,
  },
});
