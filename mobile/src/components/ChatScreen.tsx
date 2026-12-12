import React, { useState, useCallback, useEffect, useMemo, useRef } from 'react';
import {
  View, Text, StyleSheet, FlatList, KeyboardAvoidingView, Platform, Pressable,
  ActivityIndicator, NativeSyntheticEvent, NativeScrollEvent,
} from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { useFocusEffect } from '@react-navigation/native';
import * as Clipboard from 'expo-clipboard';
import { useAuth } from '../context/AuthContext';
import { useLanguage } from '../context/LanguageContext';
import { t } from '../i18n';
import { colors, spacing, borderRadius, fonts } from '../theme/colors';
import { ContentColumn, EmptyState, SearchBar, Skeleton, useToast } from './ui';
import { PaginatedResponse, ReactionMap, ReactionResponse } from '../api/community';
import { useStartDm } from '../hooks/useStartDm';
import { tokenize, highlightRanges } from '../utils/fuzzySearch';
import { timeAgo } from '../utils/timeAgo';
import {
  Avatar, DaySeparator, MessageBubble, MessageComposer, ReactionSheet,
  GroupedPosition,
} from './chat';

// Reply-privately quote prefix: "> <name>: <first ~100 chars>…\n\n".
const QUOTE_MAX_CHARS = 100;

function buildQuote(senderName: string, content: string): string {
  const trimmed = content.length > QUOTE_MAX_CHARS
    ? content.slice(0, QUOTE_MAX_CHARS).trimEnd() + '…'
    : content;
  return `> ${senderName}: ${trimmed}\n\n`;
}

export interface ChatMessage {
  id: number;
  sender_id: number;
  sender_name?: string;
  content: string;
  beer_title?: string;
  beer_image_url?: string;
  created_at: string;
  reactions?: ReactionMap;
  mine?: string[];
  /** Client-only: optimistic message awaiting the server round-trip. */
  pending?: boolean;
}

interface ChatScreenProps {
  title: string;
  /**
   * Fetch a page of messages. Page 1 = newest 30, higher pages = older.
   * `search`, when passed, scopes the page to matching messages (used by
   * in-chat message search — see below).
   */
  fetchMessages: (page: number, search?: string) => Promise<PaginatedResponse<ChatMessage>>;
  onSend: (content: string) => Promise<ChatMessage>;
  onDeleteMessage: (messageId: number) => Promise<void>;
  /** Toggle an emoji reaction. Omit to disable reactions entirely. */
  onReact?: (messageId: number, emoji: string) => Promise<ReactionResponse>;
  markRead?: () => Promise<void>;
  /** Also doubles as "this is a group chat" — gates the reply-privately row. */
  showSenderNames?: boolean;
  headerAction?: React.ReactNode;
  /** Seeds the composer once on mount (e.g. a "reply privately" quote). Never re-applied on re-render or poll. */
  prefill?: string;
}

const RUN_WINDOW_MS = 5 * 60 * 1000;

function sameDay(a: string, b: string): boolean {
  const da = new Date(a); const db = new Date(b);
  return da.getFullYear() === db.getFullYear()
    && da.getMonth() === db.getMonth()
    && da.getDate() === db.getDate();
}

function sameRun(a: ChatMessage, b: ChatMessage): boolean {
  return a.sender_id === b.sender_id
    && Math.abs(new Date(a.created_at).getTime() - new Date(b.created_at).getTime()) < RUN_WINDOW_MS
    && sameDay(a.created_at, b.created_at);
}

type Row =
  | {
      kind: 'msg';
      msg: ChatMessage;
      grouped: GroupedPosition;
      showTime: boolean;
      authorName?: string;
      avatarName?: string;
      avatarUserId?: number;
      showAvatar?: boolean;
    }
  | { kind: 'day'; date: string; key: string };

/** Renders text with the matched tokens emphasised (literal substrings only). */
function HighlightedText({ text, tokens, style }: {
  text: string;
  tokens: string[];
  style?: any;
}) {
  const ranges = tokens.length ? highlightRanges(tokens, text) : [];
  if (!ranges.length) return <Text style={style}>{text}</Text>;

  const parts: React.ReactNode[] = [];
  let cursor = 0;
  ranges.forEach((range, i) => {
    if (range.start > cursor) {
      parts.push(<Text key={`p${i}`}>{text.slice(cursor, range.start)}</Text>);
    }
    parts.push(
      <Text key={`h${i}`} style={styles.searchHighlight}>
        {text.slice(range.start, range.end)}
      </Text>
    );
    cursor = range.end;
  });
  if (cursor < text.length) parts.push(<Text key="tail">{text.slice(cursor)}</Text>);

  return <Text style={style}>{parts}</Text>;
}

/**
 * One non-pressable search-result row (V1 scope: tapping a result does
 * nothing — no jump-to-context in the live chat).
 */
function SearchResultRow({ msg, title, isGroup, userId, queryTokens }: {
  msg: ChatMessage;
  title: string;
  isGroup: boolean;
  userId?: number;
  queryTokens: string[];
}) {
  const isOwn = msg.sender_id === userId;
  // DMs have no sender_name on the message — the other party is always
  // whoever this screen's `title` names.
  const senderName = isOwn ? t('community.you') : isGroup ? (msg.sender_name ?? '') : title;
  return (
    <View style={styles.searchResultRow}>
      <View style={styles.searchResultHeader}>
        <Text style={styles.searchResultSender}>{senderName}</Text>
        <Text style={styles.searchResultDate}>{timeAgo(msg.created_at)}</Text>
      </View>
      <HighlightedText text={msg.content} tokens={queryTokens} style={styles.searchResultContent} />
      {msg.beer_title ? <Text style={styles.searchResultBeer}>{msg.beer_title}</Text> : null}
    </View>
  );
}

function LoadingBubbles() {
  // Shimmer bubbles alternating sides, echoing a real conversation shape.
  const rows = [
    { w: 62, own: false }, { w: 44, own: true }, { w: 74, own: false },
    { w: 38, own: false }, { w: 56, own: true }, { w: 68, own: false },
  ];
  return (
    <View style={styles.skeletonWrap}>
      {rows.map((r, i) => (
        <Skeleton
          key={i}
          width={`${r.w}%`}
          height={42}
          radius={16}
          style={{ alignSelf: r.own ? 'flex-end' : 'flex-start', marginBottom: spacing.sm }}
        />
      ))}
    </View>
  );
}

export default function ChatScreen({
  title, fetchMessages, onSend, onDeleteMessage, onReact, markRead,
  showSenderNames, headerAction, prefill,
}: ChatScreenProps) {
  const { language } = useLanguage();
  const { user } = useAuth();
  const { showToast } = useToast();
  const { startDm } = useStartDm();
  const isStaff = (user as { is_staff?: boolean } | null)?.is_staff === true;

  // Messages are kept newest-first (matches API order + inverted FlatList).
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [isLoadingMore, setIsLoadingMore] = useState(false);
  // useState's initializer only runs once on mount, so a "reply privately"
  // quote seeds the draft exactly once — later re-renders (polling) never
  // touch it again.
  const [text, setText] = useState(prefill ?? '');
  const [isSending, setIsSending] = useState(false);
  const [unreadCount, setUnreadCount] = useState(0);
  const [sheetMsg, setSheetMsg] = useState<ChatMessage | null>(null);
  const flatListRef = useRef<FlatList<Row>>(null);
  const messagesRef = useRef<ChatMessage[]>([]);
  const inFlightRef = useRef(false);
  const hasMoreRef = useRef(false);
  const nextPageRef = useRef(2);
  const atBottomRef = useRef(true);
  // Message ids with an in-flight reaction toggle: the poll merge must not
  // clobber their optimistic reactions with stale server state.
  const pendingReactionsRef = useRef<Set<number>>(new Set());

  // In-chat message search — kept entirely separate from the live message
  // state above: search results never touch `messages`, the live poll
  // keeps running in the background (see loadLatest), and closing search
  // returns to the chat exactly as it was.
  const [isSearchMode, setIsSearchMode] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [searchResults, setSearchResults] = useState<ChatMessage[]>([]);
  const [isSearchLoading, setIsSearchLoading] = useState(false);
  const [isSearchLoadingMore, setIsSearchLoadingMore] = useState(false);
  const [searchHasMore, setSearchHasMore] = useState(false);
  const searchNextPageRef = useRef(2);
  const searchSeqRef = useRef(0);
  const searchDebounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const queryTokens = useMemo(() => tokenize(searchQuery), [searchQuery]);
  const showSearchResults = isSearchMode && searchQuery.trim().length > 0;

  useEffect(() => { messagesRef.current = messages; }, [messages]);

  const patchMessage = useCallback((id: number, patch: Partial<ChatMessage>) => {
    setMessages(prev => prev.map(m => (m.id === id ? { ...m, ...patch } : m)));
  }, []);

  const loadLatest = useCallback(async (isPolling = false) => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    try {
      const prevIds = new Set(messagesRef.current.map(m => m.id));
      let data = await fetchMessages(1);
      let fetchedPages: ChatMessage[] = data.results;

      // Page 1 is only the newest 30. If more than that landed between two
      // 10s polls, page 1 alone may not reach back far enough to overlap
      // with what we already have — that would otherwise leave a permanent
      // gap of messages that are never fetched. Keep paging forward (capped)
      // until the fetched range overlaps with known ids.
      if (isPolling && messagesRef.current.length > 0 && fetchedPages.length > 0) {
        // Page-NUMBER pagination, newest-first: if new messages arrive
        // between two of these sequential requests, the whole window shifts
        // and the next page can re-return an id we already have from the
        // previous page. Dedupe as we accumulate — keep the first (earlier
        // fetched, fresher-window) occurrence — so the merge below never
        // sees the same id twice.
        const fetchedIds = new Set(fetchedPages.map(m => m.id));
        let pageCount = 1;
        let hasOverlap = fetchedPages.some(m => prevIds.has(m.id));
        while (!hasOverlap && data.next && pageCount < 5) {
          pageCount += 1;
          data = await fetchMessages(pageCount);
          const fresh = data.results.filter(m => !fetchedIds.has(m.id));
          fresh.forEach(m => fetchedIds.add(m.id));
          fetchedPages = [...fetchedPages, ...fresh];
          hasOverlap = data.results.some(m => prevIds.has(m.id));
        }
      }

      const newFromOthers = fetchedPages.filter(
        m => !prevIds.has(m.id) && m.sender_id !== user?.id
      ).length;
      const hadNew = fetchedPages.some(m => !prevIds.has(m.id));
      setMessages(prev => {
        let next: ChatMessage[];
        if (isPolling && prev.length > 0) {
          if (fetchedPages.length === 0) return prev;
          const fetchedIds = new Set(fetchedPages.map(m => m.id));
          const hasOverlap = prev.some(m => fetchedIds.has(m.id));
          if (hasOverlap) {
            // The fetched pages reach back into what we already had: within
            // that id range the server is authoritative (picks up new
            // messages, reaction changes, and drops messages deleted within
            // it); keep older messages — and negative-id optimistic temps —
            // below it.
            const minId = Math.min(...fetchedPages.map(m => m.id));
            next = [
              ...fetchedPages,
              ...prev.filter(m => m.id < minId && !fetchedIds.has(m.id)),
            ];
          } else {
            // Gap wider than the paging cap: give up trying to splice and
            // reset to what the server returned, keeping only not-yet-acked
            // optimistic sends (negative temp ids) below it.
            next = [...fetchedPages, ...prev.filter(m => m.id < 0)];
          }
        } else {
          next = fetchedPages;
        }
        // In-flight reaction toggles win over the (possibly stale) poll data.
        if (pendingReactionsRef.current.size > 0) {
          next = next.map(m => {
            if (!pendingReactionsRef.current.has(m.id)) return m;
            const local = prev.find(p => p.id === m.id);
            return local ? { ...m, reactions: local.reactions, mine: local.mine } : m;
          });
        }
        return next;
      });
      if (isPolling && newFromOthers > 0 && !atBottomRef.current) {
        setUnreadCount(c => c + newFromOthers);
      }
      if (!isPolling) {
        hasMoreRef.current = !!data.next;
        nextPageRef.current = 2;
      }
      // Mark read once on open, then only when something new actually arrived.
      if (markRead && (!isPolling || hadNew)) markRead().catch(() => {});
    } catch {
      if (!isPolling) showToast(t('community.loadError'), 'error');
    } finally {
      inFlightRef.current = false;
      setIsLoading(false);
    }
  }, [fetchMessages, markRead, user?.id, showToast]);

  // Load on focus and poll every 10s while focused; stop on blur/unmount.
  useFocusEffect(
    useCallback(() => {
      loadLatest(false);
      const interval = setInterval(() => loadLatest(true), 10000);
      return () => clearInterval(interval);
    }, [loadLatest])
  );

  const loadOlder = useCallback(async () => {
    if (!hasMoreRef.current || inFlightRef.current) return;
    inFlightRef.current = true;
    setIsLoadingMore(true);
    try {
      const data = await fetchMessages(nextPageRef.current);
      setMessages(prev => {
        const existing = new Set(prev.map(m => m.id));
        return [...prev, ...data.results.filter(m => !existing.has(m.id))];
      });
      hasMoreRef.current = !!data.next;
      nextPageRef.current += 1;
    } catch {} finally {
      inFlightRef.current = false;
      setIsLoadingMore(false);
    }
  }, [fetchMessages]);

  // --- In-chat message search (separate state from the live list above) ---

  const runSearch = useCallback(async (query: string) => {
    const seq = ++searchSeqRef.current;
    setIsSearchLoading(true);
    try {
      const data = await fetchMessages(1, query);
      if (seq !== searchSeqRef.current) return; // stale response
      setSearchResults(data.results);
      searchNextPageRef.current = 2;
      setSearchHasMore(!!data.next);
    } catch {
      if (seq === searchSeqRef.current) {
        setSearchResults([]);
        setSearchHasMore(false);
      }
    } finally {
      if (seq === searchSeqRef.current) setIsSearchLoading(false);
    }
  }, [fetchMessages]);

  const loadMoreSearchResults = useCallback(async () => {
    if (!searchHasMore || isSearchLoadingMore) return;
    const seq = searchSeqRef.current;
    setIsSearchLoadingMore(true);
    try {
      const data = await fetchMessages(searchNextPageRef.current, searchQuery);
      if (seq !== searchSeqRef.current) return; // query changed while loading
      setSearchResults(prev => [...prev, ...data.results]);
      searchNextPageRef.current += 1;
      setSearchHasMore(!!data.next);
    } catch {} finally {
      if (seq === searchSeqRef.current) setIsSearchLoadingMore(false);
    }
  }, [fetchMessages, searchHasMore, isSearchLoadingMore, searchQuery]);

  const handleSearchChange = useCallback((text: string) => {
    setSearchQuery(text);
    if (searchDebounceRef.current) clearTimeout(searchDebounceRef.current);
    if (!text.trim()) {
      // Invalidate any in-flight request and go back to the empty-query
      // state (the live chat shows through again).
      searchSeqRef.current += 1;
      setSearchResults([]);
      setSearchHasMore(false);
      setIsSearchLoading(false);
      return;
    }
    searchDebounceRef.current = setTimeout(() => runSearch(text), 300);
  }, [runSearch]);

  const openSearch = useCallback(() => setIsSearchMode(true), []);

  const closeSearch = useCallback(() => {
    if (searchDebounceRef.current) clearTimeout(searchDebounceRef.current);
    searchSeqRef.current += 1; // invalidate any in-flight search request
    setIsSearchMode(false);
    setSearchQuery('');
    setSearchResults([]);
    setSearchHasMore(false);
    setIsSearchLoading(false);
  }, []);

  // Clear any pending debounce timer on unmount.
  useEffect(() => () => {
    if (searchDebounceRef.current) clearTimeout(searchDebounceRef.current);
  }, []);

  const scrollToBottom = useCallback(() => {
    atBottomRef.current = true;
    setUnreadCount(0);
    flatListRef.current?.scrollToOffset({ offset: 0, animated: true });
  }, []);

  const handleScroll = useCallback((e: NativeSyntheticEvent<NativeScrollEvent>) => {
    // Inverted list: offset 0 = newest message = visual bottom.
    const atBottom = e.nativeEvent.contentOffset.y <= 40;
    atBottomRef.current = atBottom;
    if (atBottom) setUnreadCount(0);
  }, []);

  const handleSend = async () => {
    const content = text.trim();
    if (!content || isSending) return;
    setIsSending(true);
    // Optimistic: show the message immediately with a pending glyph.
    const tempId = -Date.now();
    const temp: ChatMessage = {
      id: tempId,
      sender_id: user?.id ?? 0,
      content,
      created_at: new Date().toISOString(),
      pending: true,
    };
    setMessages(prev => [temp, ...prev]);
    setText('');
    scrollToBottom();
    try {
      const msg = await onSend(content);
      setMessages(prev => {
        const withoutTemp = prev.filter(m => m.id !== tempId);
        // The poll may have delivered the real message already.
        return withoutTemp.some(m => m.id === msg.id) ? withoutTemp : [msg, ...withoutTemp];
      });
    } catch {
      setMessages(prev => prev.filter(m => m.id !== tempId));
      setText(content);
      showToast(t('community.messageError'), 'error');
    } finally {
      setIsSending(false);
    }
  };

  const handleToggleReaction = useCallback(async (msg: ChatMessage, emoji: string) => {
    if (!onReact || msg.id < 0) return;
    const snapshot = { reactions: msg.reactions, mine: msg.mine };
    const mineSet = new Set(msg.mine ?? []);
    const reactions: ReactionMap = { ...(msg.reactions ?? {}) };
    if (mineSet.has(emoji)) {
      mineSet.delete(emoji);
      const next = (reactions[emoji] ?? 1) - 1;
      if (next > 0) reactions[emoji] = next; else delete reactions[emoji];
    } else {
      mineSet.add(emoji);
      reactions[emoji] = (reactions[emoji] ?? 0) + 1;
    }
    pendingReactionsRef.current.add(msg.id);
    patchMessage(msg.id, {
      reactions: Object.keys(reactions).length ? reactions : undefined,
      mine: mineSet.size ? [...mineSet] : undefined,
    });
    try {
      const res = await onReact(msg.id, emoji);
      patchMessage(msg.id, {
        reactions: Object.keys(res.reactions).length ? res.reactions : undefined,
        mine: res.mine.length ? res.mine : undefined,
      });
    } catch {
      patchMessage(msg.id, snapshot);
      showToast(t('community.reactError'), 'error');
    } finally {
      pendingReactionsRef.current.delete(msg.id);
    }
  }, [onReact, patchMessage, showToast]);

  const handleCopy = useCallback(async (msg: ChatMessage) => {
    try {
      await Clipboard.setStringAsync(msg.content);
      showToast(t('community.copied'), 'success');
    } catch {}
  }, [showToast]);

  const handleReplyPrivately = useCallback((msg: ChatMessage) => {
    const senderName = msg.sender_name ?? '';
    startDm(msg.sender_id, senderName, buildQuote(senderName, msg.content));
  }, [startDm]);

  const handleDelete = useCallback(async (msg: ChatMessage) => {
    try {
      await onDeleteMessage(msg.id);
      setMessages(prev => prev.filter(m => m.id !== msg.id));
      showToast(t('community.deleted'), 'success');
    } catch {
      showToast(t('community.deleteError'), 'error');
    }
  }, [onDeleteMessage, showToast]);

  // Derived rows: day separators + run grouping. Array is newest-first; a
  // row's chronological predecessor sits at index + 1.
  const rows = useMemo<Row[]>(() => {
    const out: Row[] = [];
    for (let i = 0; i < messages.length; i++) {
      const msg = messages[i];
      const chronoPrev = messages[i + 1];
      const chronoNext = i > 0 ? messages[i - 1] : undefined;
      const hasPrev = !!chronoPrev && sameRun(msg, chronoPrev);
      const hasNext = !!chronoNext && sameRun(msg, chronoNext);
      const grouped: GroupedPosition =
        hasPrev && hasNext ? 'middle' : hasPrev ? 'last' : hasNext ? 'first' : 'single';
      const isOwn = msg.sender_id === user?.id;
      const showAuthor = !!showSenderNames && !isOwn
        && (grouped === 'first' || grouped === 'single');
      out.push({
        kind: 'msg',
        msg,
        grouped,
        showTime: grouped === 'last' || grouped === 'single',
        authorName: showAuthor ? msg.sender_name : undefined,
        avatarName: showSenderNames && !isOwn ? (msg.sender_name ?? '') : undefined,
        avatarUserId: showSenderNames && !isOwn ? msg.sender_id : undefined,
        showAvatar: showSenderNames && !isOwn
          && (grouped === 'last' || grouped === 'single'),
      });
      // Day pill above the chronologically first message of each day. In an
      // inverted list "above" means a higher array index, i.e. right here.
      if (!chronoPrev || !sameDay(msg.created_at, chronoPrev.created_at)) {
        out.push({ kind: 'day', date: msg.created_at, key: `day-${msg.created_at.slice(0, 10)}-${msg.id}` });
      }
    }
    return out;
  }, [messages, user?.id, showSenderNames]);

  const sheetIsOwn = sheetMsg?.sender_id === user?.id;
  // Group chats only, and only on someone else's message — see MessageBubble's
  // showSenderNames semantics above (also reused as the "is group chat" flag).
  const canReplyPrivately = !!showSenderNames && !!sheetMsg && !sheetIsOwn
    && typeof sheetMsg.sender_id === 'number';

  if (isLoading) {
    return (
      <View style={styles.container}>
        <ContentColumn maxWidth={CHAT_MAX_WIDTH}>
          <View style={styles.chatHeader}>
            <Avatar name={title} size="sm" style={styles.headerAvatar} />
            <Text style={styles.chatTitle} numberOfLines={1}>{title}</Text>
            {headerAction}
          </View>
          <LoadingBubbles />
        </ContentColumn>
      </View>
    );
  }

  return (
    <KeyboardAvoidingView style={styles.container} behavior={Platform.OS === 'ios' ? 'padding' : undefined} keyboardVerticalOffset={90}>
      <ContentColumn maxWidth={CHAT_MAX_WIDTH}>
      <View style={styles.chatHeader}>
        {isSearchMode ? (
          <>
            <Pressable
              onPress={closeSearch}
              hitSlop={8}
              style={({ pressed }) => [styles.headerIconBtn, pressed && { opacity: 0.6 }]}
            >
              <Ionicons name="arrow-back" size={22} color={colors.text} />
            </Pressable>
            <SearchBar
              value={searchQuery}
              onChangeText={handleSearchChange}
              placeholder={t('community.searchMessagesPlaceholder')}
              autoFocus
              style={styles.headerSearchBar}
            />
          </>
        ) : (
          <>
            <Avatar name={title} size="sm" style={styles.headerAvatar} />
            <Text style={styles.chatTitle} numberOfLines={1}>{title}</Text>
            <Pressable
              onPress={openSearch}
              hitSlop={8}
              style={({ pressed }) => [styles.headerIconBtn, pressed && { opacity: 0.6 }]}
            >
              <Ionicons name="search" size={21} color={colors.primary} />
            </Pressable>
            {headerAction}
          </>
        )}
      </View>

      {showSearchResults ? (
        <View style={styles.listWrap}>
          <FlatList
            data={searchResults}
            keyExtractor={(item) => `sr${item.id}`}
            renderItem={({ item }) => (
              <SearchResultRow
                msg={item}
                title={title}
                isGroup={!!showSenderNames}
                userId={user?.id}
                queryTokens={queryTokens}
              />
            )}
            ListEmptyComponent={
              isSearchLoading ? null : (
                <View style={[styles.center, { paddingTop: 40 }]}>
                  <EmptyState
                    icon="search"
                    title={t('community.noSearchResultsTitle')}
                    message={t('community.noSearchResultsText', { query: searchQuery })}
                  />
                </View>
              )
            }
            onEndReached={loadMoreSearchResults}
            onEndReachedThreshold={0.3}
            ListFooterComponent={isSearchLoadingMore ? <ActivityIndicator color={colors.primary} style={{ padding: spacing.md }} /> : null}
            contentContainerStyle={{ padding: spacing.md, flexGrow: 1 }}
          />
          {isSearchLoading && searchResults.length === 0 && (
            <View style={[styles.center, styles.searchLoadingOverlay]}>
              <ActivityIndicator color={colors.primary} />
            </View>
          )}
        </View>
      ) : (
      <>
      <View style={styles.listWrap}>
        <FlatList
          ref={flatListRef}
          data={rows}
          inverted
          keyExtractor={(item) => (item.kind === 'msg' ? `m${item.msg.id}` : item.key)}
          onScroll={handleScroll}
          scrollEventThrottle={32}
          maintainVisibleContentPosition={{ minIndexForVisible: 0, autoscrollToTopThreshold: 80 }}
          renderItem={({ item }) => {
            if (item.kind === 'day') return <DaySeparator date={item.date} />;
            const { msg } = item;
            const isOwn = msg.sender_id === user?.id;
            return (
              <MessageBubble
                isOwn={isOwn}
                text={msg.content}
                createdAt={msg.created_at}
                authorName={item.authorName}
                avatarName={item.avatarName}
                avatarUserId={item.avatarUserId}
                showAvatar={item.showAvatar}
                beerTitle={msg.beer_title}
                beerImageUrl={msg.beer_image_url}
                pending={msg.pending}
                showStatus={isOwn}
                grouped={item.grouped}
                showTime={item.showTime}
                reactions={msg.reactions}
                mine={msg.mine}
                onToggleReaction={onReact ? (emoji) => handleToggleReaction(msg, emoji) : undefined}
                onPress={msg.pending ? undefined : () => setSheetMsg(msg)}
                onLongPress={msg.pending ? undefined : () => setSheetMsg(msg)}
              />
            );
          }}
          ListEmptyComponent={
            // Inverted lists render children flipped — flip the empty state back.
            <View style={[styles.center, styles.emptyFlip, { paddingTop: 40 }]}>
              <EmptyState icon="chatbubble-outline" title={t('community.noMessages')} />
            </View>
          }
          onEndReached={loadOlder}
          onEndReachedThreshold={0.3}
          ListFooterComponent={isLoadingMore ? <ActivityIndicator color={colors.primary} style={{ padding: spacing.md }} /> : null}
          contentContainerStyle={{ padding: spacing.md, flexGrow: 1 }}
        />

        {unreadCount > 0 && (
          <Pressable
            style={({ pressed }) => [styles.unreadPill, pressed && { opacity: 0.85 }]}
            onPress={scrollToBottom}
          >
            <Ionicons name="arrow-down" size={13} color={colors.background} />
            <Text style={styles.unreadPillText}>
              {unreadCount === 1
                ? t('community.newMessage')
                : t('community.newMessages', { count: unreadCount })}
            </Text>
          </Pressable>
        )}
      </View>

      <MessageComposer
        value={text}
        onChangeText={setText}
        onSend={handleSend}
        sending={isSending}
        maxLength={1000}
        placeholder={t('community.messagePlaceholder')}
      />
      </>
      )}

      <ReactionSheet
        visible={sheetMsg !== null}
        onClose={() => setSheetMsg(null)}
        mine={sheetMsg?.mine}
        onReact={(emoji) => { if (sheetMsg) handleToggleReaction(sheetMsg, emoji); }}
        onCopy={() => { if (sheetMsg) handleCopy(sheetMsg); }}
        onReplyPrivately={canReplyPrivately && sheetMsg
          ? () => handleReplyPrivately(sheetMsg)
          : undefined}
        onDelete={sheetMsg && (sheetIsOwn || isStaff)
          ? () => handleDelete(sheetMsg)
          : undefined}
      />
      </ContentColumn>
    </KeyboardAvoidingView>
  );
}

// Wide-screen cap for the message column (desktop PWA); inert on phones.
const CHAT_MAX_WIDTH = 760;

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: colors.background },
  center: { justifyContent: 'center', alignItems: 'center' },
  skeletonWrap: { flex: 1, justifyContent: 'flex-end', padding: spacing.md },
  listWrap: { flex: 1 },
  chatHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm,
    minHeight: 48,
    gap: spacing.sm,
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: colors.border,
  },
  headerAvatar: { marginRight: 2 },
  chatTitle: {
    fontFamily: fonts.heading,
    fontSize: 17,
    letterSpacing: 0.4,
    color: colors.text,
    flex: 1,
  },
  headerIconBtn: {
    minWidth: 40,
    minHeight: 40,
    alignItems: 'center',
    justifyContent: 'center',
  },
  headerSearchBar: { flex: 1 },
  searchLoadingOverlay: {
    position: 'absolute',
    top: 0, left: 0, right: 0, bottom: 0,
  },
  searchResultRow: {
    backgroundColor: colors.surface,
    borderRadius: borderRadius.lg,
    padding: spacing.md,
    marginBottom: spacing.sm,
  },
  searchResultHeader: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: spacing.xs,
  },
  searchResultSender: {
    fontFamily: fonts.heading,
    fontSize: 13,
    letterSpacing: 0.3,
    color: colors.text,
  },
  searchResultDate: { color: colors.textMuted, fontSize: 12 },
  searchResultContent: { color: colors.text, fontSize: 14, lineHeight: 20 },
  searchResultBeer: { color: colors.textMuted, fontSize: 12, marginTop: 4 },
  searchHighlight: {
    color: colors.primary,
    backgroundColor: colors.primary + '1f',
  },
  unreadPill: {
    position: 'absolute',
    bottom: spacing.sm,
    alignSelf: 'center',
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    backgroundColor: colors.primary,
    paddingHorizontal: spacing.md,
    paddingVertical: 6,
    borderRadius: borderRadius.pill,
  },
  unreadPillText: {
    fontFamily: fonts.heading,
    color: colors.background,
    fontSize: 12,
    letterSpacing: 0.6,
    textTransform: 'uppercase',
  },
  emptyFlip: { transform: [{ scaleY: -1 }] },
});
