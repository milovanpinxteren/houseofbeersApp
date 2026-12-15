import { useEffect, useState } from 'react';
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

  // Capture the routing decision exactly ONCE, the moment the auth check
  // completes — not on every render. The guest flow's inline mini-signup
  // (GuestBierhoppenFlow) flips `isAuthenticated` to true WHILE the visitor
  // is still looking at their pack result; re-evaluating `isAuthenticated`
  // on every render would redirect them away before the success state (and
  // its own "Open de app" button) ever shows. A visitor who ARRIVES already
  // authenticated still gets redirected — only a guest who authenticates
  // mid-flow is exempt, and only until they tap "Open de app" themselves.
  const [initialAuthed, setInitialAuthed] = useState<boolean | null>(null);

  useEffect(() => {
    if (!isLoading && initialAuthed === null) {
      setInitialAuthed(isAuthenticated);
    }
  }, [isLoading, isAuthenticated, initialAuthed]);

  // Same branded boot screen as app/index.tsx while the auth check (and the
  // one-time decision above) settles — a plain spinner here would look like
  // a different app for a beat.
  if (isLoading || initialAuthed === null) {
    return (
      <View style={styles.container}>
        <Image source={require('../assets/logo.png')} style={styles.logo} resizeMode="contain" />
        <ActivityIndicator size="small" color={colors.primary} style={styles.spinner} />
      </View>
    );
  }

  if (initialAuthed) {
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
