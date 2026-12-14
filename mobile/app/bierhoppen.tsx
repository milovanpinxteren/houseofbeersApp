import { Redirect } from 'expo-router';

// Links (Home promo, future pushes) use /bierhoppen; the real screen lives
// inside the (profile) sub-stack so the tab bar stays visible (same pattern
// as the /raffle/[id] and /pickup redirects).
export default function BierhoppenRedirect() {
  return <Redirect href={'/(tabs)/(profile)/bierhoppen' as any} />;
}
