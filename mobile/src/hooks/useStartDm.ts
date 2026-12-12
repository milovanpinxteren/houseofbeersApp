import { useCallback, useRef, useState } from 'react';
import { router } from 'expo-router';
import { t } from '../i18n';
import { ApiError } from '../api/client';
import { getOrCreateConversation } from '../api/community';
import { useToast } from '../components/ui';

/**
 * Starts (or resumes) a DM with a community member and navigates to the
 * conversation screen. Shared by the member profile "Message" button, the
 * group-info member list DM icon, and the group chat's "reply privately"
 * action — all three need the same getOrCreateConversation call, the same
 * 404-when-hidden handling, and a busy guard against double taps.
 */
export function useStartDm() {
  const { showToast } = useToast();
  const [isStarting, setIsStarting] = useState(false);
  // Ref guard so the check is never stale across rapid taps, independent of
  // the state value a re-render may not have landed yet.
  const busyRef = useRef(false);

  const startDm = useCallback(async (userId: number, name: string, prefill?: string) => {
    if (busyRef.current) return;
    busyRef.current = true;
    setIsStarting(true);
    try {
      const conversation = await getOrCreateConversation(userId);
      let url = `/(tabs)/(community)/conversation?conversationId=${conversation.id}&name=${encodeURIComponent(name)}`;
      if (prefill) url += `&prefill=${encodeURIComponent(prefill)}`;
      router.push(url);
    } catch (err) {
      // The target profile is hidden (is_visible=False) — conversations/create/ 404s.
      if (err instanceof ApiError && err.status === 404) {
        showToast(t('community.dmUnavailable'), 'error');
      } else {
        showToast(t('community.loadError'), 'error');
      }
    } finally {
      busyRef.current = false;
      setIsStarting(false);
    }
  }, [showToast]);

  return { startDm, isStarting };
}
