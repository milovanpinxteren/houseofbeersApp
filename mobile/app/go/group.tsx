import { useEffect, useMemo, useState } from 'react';
import { Linking, StyleSheet, Text, View } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { router, useLocalSearchParams } from 'expo-router';
import { t } from '../../src/i18n';
import { colors, spacing, borderRadius, type } from '../../src/theme/colors';
import { Button, Card, Screen } from '../../src/components/ui';
import { WHATSAPP_INVITE_BASE_URL } from '../../src/constants/community';

// Matches the invite code Shopify/WhatsApp issues; deliberately excludes
// anything that could be a scheme, host, or path separator, so a value that
// fails this can never be turned into something other than a WhatsApp
// invite link.
const INVITE_CODE_PATTERN = /^[A-Za-z0-9_-]{10,40}$/;

/**
 * Landing target for the "new group" push notification. The service
 * worker's notificationclick handler passes the payload url verbatim to
 * clients.openWindow (mobile/public/service-worker.js), so this screen must
 * work when opened cold, in a brand-new window, with no app state yet.
 *
 * Only the invite CODE travels in the query string, never a full URL --
 * this is the one place that turns it into https://chat.whatsapp.com/<code>,
 * so the page can never be talked into following an arbitrary external
 * link.
 *
 * The automatic open-on-mount attempt below is a nicety, not the contract:
 * a browser can block window.open/location changes that do not happen
 * inside a direct user gesture, and a notification tap that lands on a
 * blank screen is the worst outcome. The button is the guaranteed path.
 */
export default function GoGroupScreen() {
  const params = useLocalSearchParams<{ c?: string }>();
  const code = typeof params.c === 'string' ? params.c : undefined;
  const inviteUrl = useMemo(() => {
    if (!code || !INVITE_CODE_PATTERN.test(code)) return null;
    return `${WHATSAPP_INVITE_BASE_URL}${code}`;
  }, [code]);

  const [openFailed, setOpenFailed] = useState(false);

  useEffect(() => {
    if (!inviteUrl) return;
    Linking.openURL(inviteUrl).catch(() => {
      // Expected on web without a user gesture already in progress; the
      // button below is the guaranteed path, so stay quiet here and let the
      // user tap it themselves.
    });
  }, [inviteUrl]);

  function openGroup() {
    if (!inviteUrl) return;
    setOpenFailed(false);
    Linking.openURL(inviteUrl).catch(() => setOpenFailed(true));
  }

  function backToApp() {
    router.replace('/(tabs)');
  }

  if (!inviteUrl) {
    return (
      <Screen maxContentWidth={520}>
        <View style={styles.header}>
          <Text style={styles.title}>{t('goGroup.invalidTitle')}</Text>
          <Text style={styles.intro}>{t('goGroup.invalidBody')}</Text>
        </View>
        <Button label={t('goGroup.backToApp')} onPress={backToApp} />
      </Screen>
    );
  }

  return (
    <Screen maxContentWidth={520}>
      <View style={styles.header}>
        <Text style={styles.title}>{t('goGroup.title')}</Text>
        <Text style={styles.intro}>{t('goGroup.body')}</Text>
      </View>

      <Card style={styles.card}>
        <View style={styles.iconWrap}>
          <Ionicons name="logo-whatsapp" size={22} color={colors.primary} />
        </View>
        <Button
          label={t('goGroup.openButton')}
          icon="logo-whatsapp"
          onPress={openGroup}
          style={styles.openButton}
        />
        {openFailed ? <Text style={styles.failedText}>{t('goGroup.openFailed')}</Text> : null}
      </Card>

      <Button
        label={t('goGroup.backToApp')}
        variant="ghost"
        onPress={backToApp}
        style={styles.backButton}
      />
    </Screen>
  );
}

const styles = StyleSheet.create({
  header: {
    paddingTop: spacing.xl,
    paddingBottom: spacing.lg,
  },
  title: {
    ...type.display,
  },
  intro: {
    ...type.serifLarge,
    color: colors.textMuted,
    marginTop: spacing.sm,
  },
  card: {
    marginBottom: spacing.md,
    alignItems: 'center',
  },
  iconWrap: {
    width: 48,
    height: 48,
    borderRadius: borderRadius.md,
    backgroundColor: colors.primary + '14',
    justifyContent: 'center',
    alignItems: 'center',
    marginBottom: spacing.md,
  },
  openButton: {
    width: '100%',
  },
  failedText: {
    ...type.caption,
    color: colors.error,
    marginTop: spacing.sm,
    textAlign: 'center',
  },
  backButton: {
    marginTop: spacing.sm,
  },
});
