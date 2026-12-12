import React, { useState, useEffect } from 'react';
import { View, Text, StyleSheet, Pressable, Alert } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { useLocalSearchParams, router } from 'expo-router';
import { useLanguage } from '../../../src/context/LanguageContext';
import { useAuth } from '../../../src/context/AuthContext';
import { t } from '../../../src/i18n';
import { colors, spacing, fonts, type } from '../../../src/theme/colors';
import {
  Screen, Card, SectionHeader, Button, EmptyState, Skeleton, useToast,
} from '../../../src/components/ui';
import { Avatar } from '../../../src/components/chat';
import { useStartDm } from '../../../src/hooks/useStartDm';
import { getGroupDetail, leaveGroup, GroupDetail, GroupMember } from '../../../src/api/community';

// A member row needs an Avatar monogram on the left (to match the members
// directory look) and a trailing DM icon button — neither fits ListItem's
// API (icon is an Ionicon name only, not an arbitrary node), so this is a
// small bespoke row rather than a ListItem with hacked-in internals.
function MemberRow({
  member, isLast, isSelf, onMessage,
}: { member: GroupMember; isLast: boolean; isSelf: boolean; onMessage: () => void }) {
  return (
    <Pressable
      onPress={() => router.push(`/(tabs)/(community)/member-profile?userId=${member.user_id}`)}
      style={({ pressed }) => [
        styles.memberRow,
        !isLast && styles.memberRowDivider,
        pressed && styles.memberRowPressed,
      ]}
    >
      <Avatar name={member.display_name} userId={member.user_id} size="sm" />
      <Text style={styles.memberRowLabel} numberOfLines={1}>{member.display_name}</Text>
      {member.role === 'admin' && (
        <View style={styles.adminBadge}>
          <Text style={styles.adminBadgeText}>{t('community.admin')}</Text>
        </View>
      )}
      {!isSelf && (
        <Pressable
          onPress={onMessage}
          hitSlop={8}
          style={({ pressed }) => [styles.dmBtn, pressed && { opacity: 0.6 }]}
        >
          <Ionicons name="chatbubble-outline" size={19} color={colors.primary} />
        </Pressable>
      )}
    </Pressable>
  );
}

export default function GroupInfoScreen() {
  const { language } = useLanguage();
  const { user } = useAuth();
  const { showToast } = useToast();
  const { startDm } = useStartDm();
  const { groupId } = useLocalSearchParams<{ groupId: string }>();
  const gId = parseInt(groupId || '0', 10);
  const [group, setGroup] = useState<GroupDetail | null>(null);
  const [isLoading, setIsLoading] = useState(true);

  useEffect(() => {
    if (!gId) return;
    getGroupDetail(gId)
      .then(setGroup)
      .catch(() => {})
      .finally(() => setIsLoading(false));
  }, [gId]);

  const handleLeave = () => {
    Alert.alert(t('community.leaveGroup'), t('community.leaveGroupConfirm'), [
      { text: t('cancel'), style: 'cancel' },
      { text: t('community.leaveGroup'), style: 'destructive', onPress: async () => {
        // Go back to the community tab root — the group chat behind us is now inaccessible.
        try {
          await leaveGroup(gId);
          router.replace('/(tabs)/community');
        } catch {
          showToast(t('community.leaveError'), 'error');
        }
      }},
    ]);
  };

  if (isLoading) {
    return (
      <Screen scroll={false} maxContentWidth={720}>
        <View style={styles.skeletonHero}>
          <Skeleton width={72} height={72} radius={36} />
          <Skeleton width={160} height={20} style={{ marginTop: spacing.md }} />
          <Skeleton width={100} height={12} style={{ marginTop: spacing.sm }} />
        </View>
        <Skeleton height={180} radius={20} style={{ marginTop: spacing.lg }} />
      </Screen>
    );
  }

  if (!group) {
    return (
      <Screen scroll={false} maxContentWidth={720}>
        <View style={styles.centerFill}>
          <EmptyState icon="alert-circle-outline" title={t('community.groupNotFound')} />
        </View>
      </Screen>
    );
  }

  return (
    <Screen maxContentWidth={720}>
      {/* Hero */}
      <View style={styles.hero}>
        <View style={styles.avatarLarge}>
          <Ionicons name="people" size={32} color={colors.primary} />
        </View>
        <Text style={styles.groupName}>{group.name}</Text>
        {group.description ? <Text style={styles.groupDesc}>{group.description}</Text> : null}
        <Text style={styles.memberCount}>
          {t('community.groupMembersCount', { count: group.member_count })}
        </Text>
      </View>

      {/* Members */}
      <SectionHeader title={t('community.groupMembers')} />
      <Card padded={false}>
        {group.members.map((member, index) => (
          <MemberRow
            key={member.user_id}
            member={member}
            isLast={index === group.members.length - 1}
            isSelf={member.user_id === user?.id}
            onMessage={() => startDm(member.user_id, member.display_name)}
          />
        ))}
      </Card>

      <Button
        label={t('community.leaveGroup')}
        onPress={handleLeave}
        variant="danger"
        icon="exit-outline"
        style={styles.leaveBtn}
      />
    </Screen>
  );
}

const styles = StyleSheet.create({
  centerFill: { flex: 1, justifyContent: 'center' },
  skeletonHero: { alignItems: 'center', paddingTop: spacing.xl },
  hero: { alignItems: 'center', paddingTop: spacing.lg, paddingBottom: spacing.sm },
  avatarLarge: {
    width: 72,
    height: 72,
    borderRadius: 36,
    backgroundColor: colors.primary + '14',
    justifyContent: 'center',
    alignItems: 'center',
    marginBottom: spacing.md,
  },
  groupName: {
    ...type.title,
    textAlign: 'center',
  },
  groupDesc: {
    fontFamily: fonts.serif,
    fontSize: 16,
    lineHeight: 23,
    color: colors.textMuted,
    textAlign: 'center',
    marginTop: spacing.xs,
    paddingHorizontal: spacing.lg,
  },
  memberCount: { color: colors.textMuted, fontSize: 12, marginTop: spacing.sm },
  memberRow: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingVertical: 10,
    paddingHorizontal: spacing.md,
    gap: spacing.md,
  },
  memberRowDivider: {
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: colors.border,
  },
  memberRowPressed: { backgroundColor: colors.surfaceHigh },
  memberRowLabel: { flex: 1, fontSize: 15, fontWeight: '500', color: colors.text },
  dmBtn: {
    width: 40,
    height: 40,
    alignItems: 'center',
    justifyContent: 'center',
  },
  adminBadge: {
    backgroundColor: colors.primary + '1f',
    paddingHorizontal: spacing.sm,
    paddingVertical: 3,
    borderRadius: 999,
  },
  adminBadgeText: {
    fontFamily: fonts.heading,
    fontSize: 10,
    letterSpacing: 1,
    textTransform: 'uppercase',
    color: colors.primary,
  },
  leaveBtn: { marginTop: spacing.lg },
});
