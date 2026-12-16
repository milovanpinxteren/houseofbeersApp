import { ReactNode } from 'react';
import { RefreshControl, ScrollView, StyleSheet, View } from 'react-native';
import { colors, spacing } from '../../theme/colors';
import { ContentColumn } from './ContentColumn';

interface ScreenProps {
  children: ReactNode;
  scroll?: boolean;
  refreshing?: boolean;
  onRefresh?: () => void;
  padded?: boolean;
  /**
   * Opt-in: cap content to a centered column on wide screens (PWA on
   * desktop/tablet). Inert on phones. Screens that don't pass it keep
   * their exact current layout.
   */
  maxContentWidth?: number;
  /**
   * Opt-in: a bar pinned below the scrolling content, always visible
   * regardless of scroll position (e.g. a sticky "add to cart" action).
   * Omitted entirely when not provided — existing screens are unaffected.
   */
  footer?: ReactNode;
}

/** Themed screen container with optional scroll + pull-to-refresh. */
export function Screen({
  children,
  scroll = true,
  refreshing,
  onRefresh,
  padded = true,
  maxContentWidth,
  footer,
}: ScreenProps) {
  const content = maxContentWidth ? (
    <ContentColumn maxWidth={maxContentWidth}>{children}</ContentColumn>
  ) : (
    children
  );

  const body = !scroll ? (
    <View style={[styles.container, padded && styles.padded]}>{content}</View>
  ) : (
    <ScrollView
      style={styles.container}
      contentContainerStyle={[padded && styles.padded, styles.grow]}
      refreshControl={
        onRefresh ? (
          <RefreshControl
            refreshing={!!refreshing}
            onRefresh={onRefresh}
            tintColor={colors.primary}
          />
        ) : undefined
      }
    >
      {content}
    </ScrollView>
  );

  if (!footer) {
    return body;
  }

  const footerContent = maxContentWidth ? (
    <ContentColumn maxWidth={maxContentWidth}>{footer}</ContentColumn>
  ) : (
    footer
  );

  return (
    <View style={styles.footerWrap}>
      {body}
      <View style={styles.footerBar}>{footerContent}</View>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: colors.background,
  },
  grow: {
    flexGrow: 1,
    paddingBottom: spacing.xl,
  },
  padded: {
    paddingHorizontal: spacing.md,
  },
  footerWrap: {
    flex: 1,
    backgroundColor: colors.background,
  },
  footerBar: {
    backgroundColor: colors.background,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm,
    borderTopWidth: StyleSheet.hairlineWidth,
    borderTopColor: colors.border,
  },
});
