import { StyleProp, StyleSheet, TextInput, TextInputProps, View, ViewStyle, Pressable } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { colors, spacing, borderRadius } from '../../theme/colors';

interface SearchBarProps {
  value: string;
  onChangeText: (text: string) => void;
  placeholder?: string;
  /** Defaults to clearing via onChangeText(''). Override for custom clear logic. */
  onClear?: () => void;
  autoFocus?: boolean;
  autoCapitalize?: TextInputProps['autoCapitalize'];
  returnKeyType?: TextInputProps['returnKeyType'];
  style?: StyleProp<ViewStyle>;
}

/**
 * Shared search bar: icon + text input + conditional clear button.
 * Behaviour (autoCorrect off, "search" return key) is fixed; layout is
 * tunable per call site via `style` (margins differ depending on whether
 * the surrounding list already carries horizontal padding).
 */
export function SearchBar({
  value, onChangeText, placeholder, onClear, autoFocus,
  autoCapitalize, returnKeyType = 'search', style,
}: SearchBarProps) {
  return (
    <View style={[styles.bar, style]}>
      <Ionicons name="search" size={18} color={colors.textMuted} />
      <TextInput
        style={styles.input}
        placeholder={placeholder}
        placeholderTextColor={colors.textMuted}
        value={value}
        onChangeText={onChangeText}
        autoCorrect={false}
        autoCapitalize={autoCapitalize}
        returnKeyType={returnKeyType}
        clearButtonMode="never"
        autoFocus={autoFocus}
      />
      {value ? (
        <Pressable
          onPress={() => (onClear ? onClear() : onChangeText(''))}
          hitSlop={{ top: 10, bottom: 10, left: 10, right: 10 }}
          style={({ pressed }) => pressed && styles.pressed}
        >
          <Ionicons name="close-circle" size={18} color={colors.textMuted} />
        </Pressable>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  bar: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: colors.surfaceLow,
    borderRadius: borderRadius.md,
    paddingHorizontal: spacing.md,
    gap: spacing.sm,
    minHeight: 44,
  },
  input: {
    flex: 1,
    color: colors.text,
    fontSize: 15,
    paddingVertical: spacing.sm,
  },
  pressed: { opacity: 0.7 },
});
