import React, { useState, useEffect, useCallback, useMemo } from 'react';
import { View, Text, StyleSheet, FlatList, Image, RefreshControl } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { router } from 'expo-router';
import { useLanguage } from '../../../src/context/LanguageContext';
import { t } from '../../../src/i18n';
import { colors, spacing, borderRadius, fonts, type } from '../../../src/theme/colors';
import { Card, Button, ContentColumn, EmptyState, SearchBar, SkeletonCard, useToast } from '../../../src/components/ui';
import { getAvailableGroups, joinGroup, Group } from '../../../src/api/community';
import { normalize, tokenize, fuzzyScore } from '../../../src/utils/fuzzySearch';

export default function BrowseGroupsScreen() {
  const { language } = useLanguage();
  const { showToast } = useToast();
  const [groups, setGroups] = useState<Group[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [joiningId, setJoiningId] = useState<number | null>(null);
  const [searchQuery, setSearchQuery] = useState('');

  const load = useCallback(async () => {
    try { const data = await getAvailableGroups(); setGroups(data.groups); }
    catch {} finally { setIsLoading(false); setIsRefreshing(false); }
  }, []);

  useEffect(() => { load(); }, [load]);

  // Small, fully-loaded list — filter client-side like the Groups tab does.
  const queryTokens = useMemo(() => tokenize(searchQuery), [searchQuery]);
  const filteredGroups = useMemo(() => {
    if (queryTokens.length === 0) return groups;
    const scored: { group: Group; score: number }[] = [];
    for (const group of groups) {
      const score = fuzzyScore(queryTokens, normalize(`${group.name} ${group.description}`));
      if (score !== null) scored.push({ group, score });
    }
    scored.sort((a, b) => b.score - a.score);
    return scored.map((s) => s.group);
  }, [groups, queryTokens]);
  const isSearching = queryTokens.length > 0;

  const handleJoin = async (groupId: number) => {
    setJoiningId(groupId);
    // Optimistic: flip the card immediately, revert + toast if the server disagrees.
    const previous = groups;
    setGroups(prev => prev.map(g => g.id === groupId ? { ...g, is_member: true, member_count: g.member_count + 1 } : g));
    try {
      await joinGroup(groupId);
    } catch {
      setGroups(previous);
      showToast(t('community.joinError'), 'error');
    } finally {
      setJoiningId(null);
    }
  };

  const openChat = (item: Group) =>
    router.push(`/(tabs)/(community)/group-chat?groupId=${item.id}&groupName=${encodeURIComponent(item.name)}`);

  if (isLoading) {
    return (
      <View style={[styles.container, { paddingTop: spacing.md, paddingHorizontal: spacing.md }]}>
        <SkeletonCard />
        <SkeletonCard />
        <SkeletonCard />
      </View>
    );
  }

  return (
    <View style={styles.container}>
      <ContentColumn>
      <FlatList
        data={filteredGroups}
        keyExtractor={(item) => item.id.toString()}
        ListHeaderComponent={
          // Only worth a search bar once there's more than a handful to filter.
          groups.length > 5 ? (
            <SearchBar
              value={searchQuery}
              onChangeText={setSearchQuery}
              placeholder={t('community.searchPlaceholder')}
              style={styles.searchBar}
            />
          ) : null
        }
        renderItem={({ item }) => (
          <Card
            style={styles.groupCard}
            onPress={item.is_member ? () => openChat(item) : undefined}
          >
            <View style={styles.cardRow}>
              {item.image_url ? (
                <Image source={{ uri: item.image_url }} style={styles.groupImage} resizeMode="cover" />
              ) : (
                <View style={styles.avatar}>
                  <Ionicons name="people" size={22} color={colors.primary} />
                </View>
              )}
              <View style={styles.groupInfo}>
                <Text style={styles.groupName} numberOfLines={1}>{item.name}</Text>
                <Text style={styles.groupMeta}>
                  {t('community.groupMembersCount', { count: item.member_count })}
                </Text>
              </View>
              {item.is_member ? (
                <Button
                  label={t('community.joined')}
                  onPress={() => openChat(item)}
                  variant="secondary"
                  size="sm"
                  icon="checkmark"
                />
              ) : (
                <Button
                  label={t('community.joinGroup')}
                  onPress={() => handleJoin(item.id)}
                  size="sm"
                  loading={joiningId === item.id}
                />
              )}
            </View>
            {item.description ? (
              <Text style={styles.groupDesc} numberOfLines={2}>{item.description}</Text>
            ) : null}
          </Card>
        )}
        ListEmptyComponent={
          <View style={styles.emptyWrap}>
            {isSearching ? (
              <EmptyState
                icon="search"
                title={t('community.noSearchResultsTitle')}
                message={t('community.noSearchResultsText', { query: searchQuery })}
              />
            ) : (
              <EmptyState
                icon="people-outline"
                title={t('community.noGroups')}
                message={t('community.noGroupsHint')}
              />
            )}
          </View>
        }
        refreshControl={
          <RefreshControl
            refreshing={isRefreshing}
            onRefresh={() => { setIsRefreshing(true); load(); }}
            tintColor={colors.primary}
          />
        }
        contentContainerStyle={filteredGroups.length === 0 ? { flex: 1 } : styles.listContent}
      />
      </ContentColumn>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: colors.background },
  listContent: { padding: spacing.md, paddingBottom: spacing.xl },
  searchBar: { marginBottom: spacing.sm },
  groupCard: { marginBottom: spacing.sm },
  cardRow: { flexDirection: 'row', alignItems: 'center', gap: spacing.md },
  avatar: {
    width: 46,
    height: 46,
    borderRadius: borderRadius.md,
    backgroundColor: colors.primary + '14',
    justifyContent: 'center',
    alignItems: 'center',
  },
  groupImage: {
    width: 48,
    height: 48,
    borderRadius: borderRadius.md,
    backgroundColor: colors.surfaceLow,
  },
  groupInfo: { flex: 1 },
  groupName: { ...type.heading },
  groupMeta: { ...type.caption, marginTop: 2 },
  groupDesc: {
    ...type.serifBody,
    fontSize: 15,
    lineHeight: 21,
    color: colors.textMuted,
    marginTop: spacing.sm,
  },
  emptyWrap: { flex: 1, justifyContent: 'center' },
});
