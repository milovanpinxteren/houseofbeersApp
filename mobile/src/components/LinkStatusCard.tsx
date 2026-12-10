import { useState } from 'react';
import { Linking, Pressable, StyleSheet, Text, TextInput, View } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { useAuth } from '../context/AuthContext';
import { t } from '../i18n';
import { colors, spacing, borderRadius, fonts } from '../theme/colors';
import { Button, Card, useToast } from './ui';
import { updatePhone, LinkStatus } from '../api/auth';

/**
 * The backend returns the real validation reason ("phone: ..."); strip the
 * DRF field prefix the API client prepends so the message reads as typed by
 * a person, not as a form error. Same idiom as BirthdaySettings'
 * readableError.
 */
function readableError(error: unknown): string {
  if (!(error instanceof Error)) return t('linkStatus.phoneGenericError');
  const message = error.message || '';
  const cleaned = message.replace(/^(?:phone|detail|non_field_errors):\s*/i, '').trim();
  return cleaned || t('linkStatus.phoneGenericError');
}

/**
 * Home-screen card for members `GET /users/me/` reports as unmatched to a
 * Shopify customer. Only two of the five `link_status` values ever render
 * anything here:
 *
 * - `needs_phone`: no match by email, no phone on file yet. Offers a phone
 *   number input — the only safe second identity key. The backend only ever
 *   attaches a match whose OWN email also agrees, so this can never be used
 *   to claim a stranger's order history by typing their details; that is
 *   exactly why there is no email field here (never add one — see the
 *   mobile build task that introduced this card).
 * - `needs_help`: a candidate record exists but cannot be safely
 *   auto-attached. Routes to a human instead of guessing.
 *
 * `searching` and `api_error` deliberately render NOTHING — this is a
 * product decision, not an oversight, so don't "fix" it later:
 * - `searching` means we tried both keys (email + phone) and found no
 *   match, which almost always means the member simply hasn't ordered
 *   online yet. A standing "link your account" nag here would be pestering
 *   most members about a non-problem.
 * - `api_error` is transient; a nightly sweep on the backend retries it
 *   automatically, so there is nothing for the member to do about it.
 */
export function LinkStatusCard() {
  const { user, refreshUser } = useAuth();
  const { showToast } = useToast();

  // The PATCH response is the source of truth for what the card shows next
  // (per the API contract: "re-render from the returned link_status") —
  // refreshUser() below keeps AuthContext in sync in the background, but
  // this card must not wait on that round trip to know it should disappear.
  const [localStatus, setLocalStatus] = useState<LinkStatus | null>(null);
  const [showInput, setShowInput] = useState(false);
  const [phone, setPhone] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const status = localStatus ?? user?.link_status;

  if (status !== 'needs_phone' && status !== 'needs_help') {
    return null;
  }

  async function handleSubmit() {
    const trimmed = phone.trim();
    if (!trimmed) {
      setError(t('linkStatus.phoneRequired'));
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      const response = await updatePhone(trimmed);
      setLocalStatus(response.link_status);
      if (response.linked) {
        showToast(t('linkStatus.linkedSuccess'), 'success');
      }
      if (response.link_status !== 'needs_phone') {
        setShowInput(false);
        setPhone('');
      }
      // Fire-and-forget: the card already reflects the response above, this
      // only keeps the rest of the app (points, orders) current.
      refreshUser().catch(() => undefined);
    } catch (submitError) {
      console.log('[LinkStatusCard] Phone submit failed:', submitError);
      // Deliberately do not clear `phone` on a 400 — the member should be
      // able to fix a typo rather than retype the whole number.
      setError(readableError(submitError));
    } finally {
      setSubmitting(false);
    }
  }

  function handleWhatsapp() {
    // Same support number as Profile's "Help & contact" card — this is the
    // existing contact channel, not a new one.
    Linking.openURL('https://wa.me/31645554096').catch(() => undefined);
  }

  function handleEmail() {
    Linking.openURL('mailto:info@houseofbeers.nl').catch(() => undefined);
  }

  if (status === 'needs_help') {
    return (
      <Card variant="accent" style={styles.card}>
        <View style={styles.titleRow}>
          <View style={styles.iconWrap}>
            <Ionicons name="help-circle-outline" size={20} color={colors.primary} />
          </View>
          <Text style={styles.title}>{t('linkStatus.needsHelpTitle')}</Text>
        </View>
        <Text style={styles.body}>{t('linkStatus.needsHelpBody')}</Text>
        <Button
          label={t('linkStatus.needsHelpCta')}
          icon="logo-whatsapp"
          size="sm"
          onPress={handleWhatsapp}
          style={styles.ctaButton}
        />
        <Pressable onPress={handleEmail} hitSlop={8} style={styles.emailLink}>
          <Text style={styles.linkText}>{t('linkStatus.needsHelpEmailCta')}</Text>
        </Pressable>
      </Card>
    );
  }

  // needs_phone
  return (
    <Card variant="accent" style={styles.card}>
      <View style={styles.titleRow}>
        <View style={styles.iconWrap}>
          <Ionicons name="call-outline" size={20} color={colors.primary} />
        </View>
        <Text style={styles.title}>{t('linkStatus.needsPhoneTitle')}</Text>
      </View>
      <Text style={styles.body}>{t('linkStatus.needsPhoneBody')}</Text>

      {showInput ? (
        <View style={styles.form}>
          <TextInput
            style={styles.textInput}
            value={phone}
            onChangeText={setPhone}
            placeholder={t('linkStatus.phonePlaceholder')}
            placeholderTextColor={colors.textMuted}
            keyboardType="phone-pad"
            autoComplete="tel"
            textContentType="telephoneNumber"
            editable={!submitting}
          />
          {error ? <Text style={styles.errorText}>{error}</Text> : null}
          <View style={styles.buttonRow}>
            <Button
              label={t('common.cancel')}
              variant="ghost"
              onPress={() => {
                setShowInput(false);
                setError(null);
              }}
              disabled={submitting}
              style={styles.flexButton}
            />
            <Button
              label={t('linkStatus.phoneSubmitCta')}
              onPress={handleSubmit}
              loading={submitting}
              style={styles.flexButton}
            />
          </View>
        </View>
      ) : (
        <Button
          label={t('linkStatus.needsPhoneCta')}
          icon="call-outline"
          size="sm"
          onPress={() => setShowInput(true)}
          style={styles.ctaButton}
        />
      )}
    </Card>
  );
}

const styles = StyleSheet.create({
  card: {
    marginBottom: spacing.sm,
  },
  titleRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.sm,
    marginBottom: spacing.sm,
  },
  iconWrap: {
    width: 38,
    height: 38,
    borderRadius: 12,
    backgroundColor: colors.primary + '14',
    justifyContent: 'center',
    alignItems: 'center',
  },
  title: {
    fontFamily: fonts.heading,
    fontSize: 16,
    letterSpacing: 0.4,
    color: colors.text,
    flex: 1,
  },
  body: {
    fontFamily: fonts.serif,
    fontSize: 15,
    lineHeight: 21,
    color: colors.textMuted,
  },
  ctaButton: {
    marginTop: spacing.md,
    alignSelf: 'flex-start',
  },
  emailLink: {
    marginTop: spacing.sm,
    alignSelf: 'flex-start',
  },
  linkText: {
    fontSize: 13,
    color: colors.primary,
    fontWeight: '600',
  },
  form: {
    marginTop: spacing.sm,
    gap: spacing.sm,
  },
  textInput: {
    backgroundColor: colors.surface,
    borderWidth: 1,
    borderColor: colors.borderStrong,
    borderRadius: borderRadius.md,
    padding: spacing.md,
    fontSize: 16,
    color: colors.text,
  },
  errorText: {
    fontSize: 13,
    color: colors.error,
    lineHeight: 19,
  },
  buttonRow: {
    flexDirection: 'row',
    gap: spacing.sm,
  },
  flexButton: {
    flex: 1,
  },
});
