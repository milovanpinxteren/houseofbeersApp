import { Redirect, useLocalSearchParams } from 'expo-router';

// Push notifications for a new DM link to /conversation?conversationId=<id>
// (optionally &name=<sender display name>, known at send time - see
// community/views.py:_notify_dm_recipient). The real screen lives inside the
// (community) sub-stack so the tab bar stays visible (same pattern as the
// /raffle/[id] and /pickup redirects).
export default function ConversationRedirect() {
  const { conversationId, name } = useLocalSearchParams<{
    conversationId: string;
    name?: string;
  }>();
  const query = name
    ? `conversationId=${conversationId}&name=${encodeURIComponent(name)}`
    : `conversationId=${conversationId}`;
  return <Redirect href={`/(tabs)/(community)/conversation?${query}` as any} />;
}
