import React, { useCallback } from 'react';
import { useLocalSearchParams } from 'expo-router';
import ChatScreen from '../../../src/components/ChatScreen';
import {
  getMessages, sendMessage, deleteMessage, markConversationRead,
  toggleMessageReaction,
} from '../../../src/api/community';

export default function ConversationScreen() {
  const { conversationId, name, prefill } = useLocalSearchParams<{
    conversationId: string; name: string; prefill?: string;
  }>();
  const convId = parseInt(conversationId || '0', 10);

  const fetchMessages = useCallback(
    (page: number, search?: string) => getMessages(convId, page, search),
    [convId]
  );
  const handleSend = useCallback((content: string) => sendMessage(convId, { content }), [convId]);
  const handleDelete = useCallback((messageId: number) => deleteMessage(convId, messageId), [convId]);
  const handleReact = useCallback(
    (messageId: number, emoji: string) => toggleMessageReaction(convId, messageId, emoji),
    [convId]
  );
  const markRead = useCallback(() => markConversationRead(convId), [convId]);

  return (
    <ChatScreen
      title={name || ''}
      prefill={prefill}
      fetchMessages={fetchMessages}
      onSend={handleSend}
      onDeleteMessage={handleDelete}
      onReact={handleReact}
      markRead={markRead}
    />
  );
}
