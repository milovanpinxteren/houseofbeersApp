import { useState, useEffect } from 'react';
import { View, Text, TextInput, TouchableOpacity, StyleSheet, useWindowDimensions } from 'react-native';
import { router, Stack, useLocalSearchParams } from 'expo-router';
import { Ionicons } from '@expo/vector-icons';
import { confirmPasswordReset } from '../src/api/auth';
import { useLanguage } from '../src/context/LanguageContext';
import { t } from '../src/i18n';
import { colors, spacing, borderRadius } from '../src/theme/colors';

// Mirrors the backend rule, so the message and the server agree.
const PASSWORD_MIN_LENGTH = 8;

export default function ResetPasswordScreen() {
  const { uid, token } = useLocalSearchParams<{ uid: string; token: string }>();
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [message, setMessage] = useState('');
  const [resetEmail, setResetEmail] = useState('');
  const [errorMessage, setErrorMessage] = useState('');
  // Subscribe so the screen re-renders when the language changes.
  useLanguage();
  // This is THE reset form (see app/CLAUDE.md note on this file) and reset
  // emails get opened on whatever device is at hand, laptop included. Cap
  // the column above 900px instead of letting it stretch the full browser
  // window; useWindowDimensions keeps it reactive to a live resize.
  const { width } = useWindowDimensions();
  const isDesktop = width >= 900;

  useEffect(() => {
    if (!uid || !token) {
      setErrorMessage(t('auth.invalidResetLink'));
    }
  }, [uid, token]);

  async function handleSubmit() {
    setErrorMessage('');
    setMessage('');

    if (!password || !confirmPassword) {
      setErrorMessage(t('auth.fillAllFields'));
      return;
    }

    if (password !== confirmPassword) {
      setErrorMessage(t('auth.passwordMismatch'));
      return;
    }

    if (password.length < PASSWORD_MIN_LENGTH) {
      setErrorMessage(t('auth.passwordTooShort', { count: PASSWORD_MIN_LENGTH }));
      return;
    }

    if (!uid || !token) {
      setErrorMessage(t('auth.invalidResetLink'));
      return;
    }

    setIsLoading(true);
    try {
      console.log('[ResetPassword] Confirming reset');
      const result = await confirmPasswordReset(uid, token, password);
      setResetEmail(result?.email ?? '');
      setMessage(t('auth.resetSuccess'));
    } catch (error) {
      console.log('[ResetPassword] Error:', error);
      setErrorMessage(t('auth.resetError'));
    } finally {
      setIsLoading(false);
    }
  }

  function goToLogin() {
    // Prefill the login form: members kept failing the login right after a
    // successful reset (wrong email variant, invisible typo).
    if (resetEmail) {
      router.replace({ pathname: '/(auth)/login', params: { email: resetEmail } });
    } else {
      router.replace('/(auth)/login');
    }
  }

  return (
    <View style={[styles.container, isDesktop && styles.containerDesktop]}>
      {/* Localized header title (overrides the static fallback in app/_layout.tsx) */}
      <Stack.Screen options={{ title: t('auth.resetPasswordTitle') }} />
      <View style={styles.header}>
        <Text style={styles.title}>House of Beers</Text>
        <Text style={styles.subtitle}>{t('auth.setNewPassword')}</Text>
      </View>

      <View style={styles.form}>
        {message ? (
          <View style={styles.successContainer}>
            <Text style={styles.successText}>{message}</Text>
            <TouchableOpacity style={styles.loginButton} onPress={goToLogin}>
              <Text style={styles.buttonText}>{t('auth.goToSignIn')}</Text>
            </TouchableOpacity>
          </View>
        ) : (
          <>
            {errorMessage ? (
              <View style={styles.errorContainer}>
                <Text style={styles.errorText}>{errorMessage}</Text>
              </View>
            ) : null}

            <View style={styles.passwordRow}>
              <TextInput
                style={styles.passwordInput}
                placeholder={t('auth.newPasswordPlaceholder', { count: PASSWORD_MIN_LENGTH })}
                placeholderTextColor={colors.textMuted}
                value={password}
                onChangeText={setPassword}
                secureTextEntry={!showPassword}
                autoCapitalize="none"
                autoComplete="new-password"
                textContentType="newPassword"
                returnKeyType="next"
              />
              <TouchableOpacity
                style={styles.eyeButton}
                onPress={() => setShowPassword(!showPassword)}
                accessibilityLabel={t(showPassword ? 'auth.hidePassword' : 'auth.showPassword')}
              >
                <Ionicons
                  name={showPassword ? 'eye-off-outline' : 'eye-outline'}
                  size={22}
                  color={colors.textMuted}
                />
              </TouchableOpacity>
            </View>

            <View style={styles.passwordRow}>
              <TextInput
                style={styles.passwordInput}
                placeholder={t('auth.confirmNewPassword')}
                placeholderTextColor={colors.textMuted}
                value={confirmPassword}
                onChangeText={setConfirmPassword}
                secureTextEntry={!showPassword}
                autoCapitalize="none"
                autoComplete="new-password"
                textContentType="newPassword"
                returnKeyType="done"
                onSubmitEditing={handleSubmit}
              />
            </View>

            <TouchableOpacity
              style={[styles.button, isLoading && styles.buttonDisabled]}
              onPress={handleSubmit}
              disabled={isLoading || !uid || !token}
            >
              <Text style={styles.buttonText}>
                {isLoading ? t('auth.resetting') : t('auth.resetPassword')}
              </Text>
            </TouchableOpacity>
          </>
        )}
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    padding: spacing.lg,
    justifyContent: 'center',
    backgroundColor: colors.background,
  },
  containerDesktop: {
    // ≥900px = desktop. Cap the form into a composed column instead of
    // letting it stretch across the browser window, with extra breathing
    // room top and bottom since justifyContent center alone isn't generous
    // enough on a tall viewport.
    width: '100%',
    maxWidth: 420,
    alignSelf: 'center',
    paddingVertical: spacing.xl + spacing.lg,
  },
  header: {
    marginBottom: spacing.xl,
    alignItems: 'center',
  },
  title: {
    fontSize: 32,
    fontWeight: '700',
    color: colors.primary,
    marginBottom: spacing.sm,
  },
  subtitle: {
    fontSize: 18,
    color: colors.textMuted,
  },
  form: {
    gap: spacing.md,
  },
  successContainer: {
    backgroundColor: colors.success + '20',
    borderWidth: 1,
    borderColor: colors.success,
    borderRadius: borderRadius.md,
    padding: spacing.lg,
    alignItems: 'center',
    gap: spacing.md,
  },
  successText: {
    color: colors.success,
    fontSize: 14,
    textAlign: 'center',
  },
  errorContainer: {
    backgroundColor: colors.error + '20',
    borderWidth: 1,
    borderColor: colors.error,
    borderRadius: borderRadius.md,
    padding: spacing.md,
  },
  errorText: {
    color: colors.error,
    fontSize: 14,
    textAlign: 'center',
  },
  passwordRow: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: colors.surface,
    borderRadius: borderRadius.md,
    borderWidth: 1,
    borderColor: colors.tertiary + '30',
  },
  passwordInput: {
    flex: 1,
    padding: spacing.md,
    fontSize: 16,
    color: colors.text,
  },
  eyeButton: {
    padding: spacing.md,
  },
  button: {
    backgroundColor: colors.primary,
    borderRadius: borderRadius.md,
    padding: spacing.md,
    alignItems: 'center',
    marginTop: spacing.sm,
  },
  loginButton: {
    backgroundColor: colors.primary,
    borderRadius: borderRadius.md,
    padding: spacing.md,
    alignItems: 'center',
    width: '100%',
  },
  buttonDisabled: {
    opacity: 0.6,
  },
  buttonText: {
    color: colors.background,
    fontSize: 16,
    fontWeight: '600',
  },
});
