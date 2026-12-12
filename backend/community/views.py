import logging
from django.db import IntegrityError
from django.db.models import Count, Exists, F, OuterRef, Prefetch, Q
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView
from rest_framework.pagination import CursorPagination, PageNumberPagination

from .models import (
    ALLOWED_REACTIONS,
    CommunityProfile, Post, PostLike, PostComment,
    Conversation, Message, CachedBeerCheckin,
    Group, GroupMembership, GroupMessage,
    Suggestion, SuggestionVote, SuggestionComment, SuggestionCommentVote,
)
from .reactions import reaction_map, toggle_reaction
from .serializers import (
    CommunityProfileSerializer, MemberDetailSerializer,
    PostSerializer, CreatePostSerializer, CommentSerializer, CommentReplySerializer,
    ConversationSerializer, MessageSerializer, SendMessageSerializer,
    CachedBeerCheckinSerializer,
    GroupSerializer, GroupDetailSerializer, GroupMessageSerializer,
    SuggestionSerializer, CreateSuggestionSerializer, SuggestionCommentSerializer,
)

logger = logging.getLogger(__name__)


def _may_moderate(user, author_id):
    """Author of the content, or staff (staff can moderate ALL community content)."""
    return user.is_staff or author_id == user.id


# --- DM push notifications ---
#
# DMs are the only community activity that pushes (owner decision — no pushes
# for group messages, feed posts, comments or forum/suggestion activity).

DM_PREVIEW_LIMIT = 120


def _dm_message_preview(message):
    """Push body: the message content truncated on a word boundary, or a
    short fallback when there is no (or no usable) content, e.g. a beer
    share sent without a caption."""
    content = (message.content or '').strip()
    if content:
        if len(content) <= DM_PREVIEW_LIMIT:
            return content
        truncated = content[:DM_PREVIEW_LIMIT]
        last_space = truncated.rfind(' ')
        if last_space > 0:
            truncated = truncated[:last_space]
        return truncated.rstrip() + '...'
    if message.beer_id:
        return 'heeft een bier gedeeld'
    return 'heeft je een bericht gestuurd'


def _notify_dm_recipient(conversation, message):
    """Push the other participant about a new DM.

    Fires inline in the request (same convention as the service-to-service
    grant notification in loyalty/services/grants.py — a per-user event push
    triggered from a request path sends synchronously through the outbox
    rather than via a Celery task). Never raises: a notification hiccup must
    never fail sending the message itself.
    """
    try:
        from urllib.parse import quote

        from notifications.services import send_notification

        recipient = conversation.get_other_user(message.sender)
        if not recipient.is_active:
            return

        sender_profile = getattr(message.sender, 'community_profile', None)
        sender_name = (
            sender_profile.get_display_name() if sender_profile
            else message.sender.first_name or 'Member'
        )
        send_notification(
            recipient,
            kind='community',
            title=sender_name,
            body=_dm_message_preview(message),
            data={
                'url': f'/conversation?conversationId={conversation.id}'
                       f'&name={quote(sender_name)}',
            },
            dedupe_key=f'dm-message:{message.id}',
            # Per-conversation, not per-message: a rapid back-and-forth
            # replaces one tray notification instead of stacking.
            tag=f'dm-conversation:{conversation.id}',
        )
    except Exception:
        logger.exception(
            f"DM push notification failed for conversation {conversation.id}, "
            f"message {message.id}"
        )


class FeedCursorPagination(CursorPagination):
    page_size = 20
    ordering = ('-created_at', '-id')
    cursor_query_param = 'cursor'


class MessagePagination(PageNumberPagination):
    page_size = 30


class MemberPagination(PageNumberPagination):
    page_size = 20


# --- Rate limiting ---
#
# `rate` is set directly on each class (events.views follows the same idiom)
# so no DEFAULT_THROTTLE_RATES settings entry is required.

class CommunityMessageRateThrottle(UserRateThrottle):
    """Per-user rate limit for sending a DM or group chat message."""
    scope = 'community-message'
    rate = '15/min'


class CommunityPostRateThrottle(UserRateThrottle):
    """Per-user rate limit for creating posts, comments and suggestions."""
    scope = 'community-post'
    rate = '10/min'


class CommunityReactRateThrottle(UserRateThrottle):
    """Per-user rate limit for likes, reactions and votes."""
    scope = 'community-react'
    rate = '60/min'


# --- Community Profile ---

class CommunityProfileView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        profile, _ = CommunityProfile.objects.get_or_create(user=request.user)
        serializer = CommunityProfileSerializer(profile)
        return Response(serializer.data)

    def patch(self, request):
        profile, _ = CommunityProfile.objects.get_or_create(user=request.user)
        serializer = CommunityProfileSerializer(profile, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()

        if 'is_visible' in request.data:
            from analytics.tracker import track
            track('community_visibility_toggle', user=request.user,
                  visible=serializer.validated_data.get('is_visible'))

        return Response(serializer.data)


# --- Members ---

class MembersListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        profiles = (
            CommunityProfile.objects
            .filter(is_visible=True, user__is_active=True)
            .select_related('user', 'user__untappd_profile')
            .annotate(
                favorite_count_annotated=Count('user__favorite_beers', distinct=True),
                checkin_count_annotated=Count('user__cached_checkins', distinct=True),
            )
            .order_by('-created_at')
        )

        search = request.query_params.get('search', '').strip()
        if search:
            profiles = profiles.filter(
                Q(display_name__icontains=search) |
                Q(user__first_name__icontains=search) |
                Q(user__last_name__icontains=search)
            )

        paginator = MemberPagination()
        page = paginator.paginate_queryset(profiles, request)
        serializer = MemberDetailSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class MemberDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, user_id):
        try:
            profile = (
                CommunityProfile.objects
                .select_related('user')
                .get(user_id=user_id, is_visible=True, user__is_active=True)
            )
        except CommunityProfile.DoesNotExist:
            return Response({'error': 'Member not found'}, status=status.HTTP_404_NOT_FOUND)

        profile_data = MemberDetailSerializer(profile).data

        posts = _annotate_posts(Post.objects.filter(author_id=user_id), request.user)[:10]
        posts_data = PostSerializer(posts, many=True).data

        checkins = CachedBeerCheckin.objects.filter(user_id=user_id)[:20]
        checkins_data = CachedBeerCheckinSerializer(checkins, many=True).data

        from recommendations.models import Favorite
        from recommendations.serializers import FavoriteSerializer
        favorites = Favorite.objects.filter(user_id=user_id)
        favorites_data = FavoriteSerializer(favorites, many=True).data

        from analytics.tracker import track
        track('community_profile_view', user=request.user, viewed_user_id=user_id)

        return Response({
            'profile': profile_data,
            'posts': posts_data,
            'checkins': checkins_data,
            'favorites': favorites_data,
        })


# --- Feed ---

class FeedView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        visible_users = CommunityProfile.objects.filter(
            is_visible=True
        ).values_list('user_id', flat=True)

        posts = _annotate_posts(
            Post.objects.filter(
                Q(author_id__in=visible_users) | Q(author=request.user)
            ).filter(author__is_active=True),
            request.user,
        )

        search = request.query_params.get('search', '').strip()
        if search:
            posts = posts.filter(
                Q(content__icontains=search) | Q(beer_title__icontains=search)
            )

        paginator = FeedCursorPagination()
        page = paginator.paginate_queryset(posts, request)
        serializer = PostSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class PostCreateView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [CommunityPostRateThrottle]

    def post(self, request):
        serializer = CreatePostSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        post = serializer.save(author=request.user)

        from analytics.tracker import track
        track('community_post', user=request.user, post_type=post.post_type)

        annotated = _annotate_posts(Post.objects.filter(id=post.id), request.user).first()
        return Response(PostSerializer(annotated).data, status=status.HTTP_201_CREATED)


class PostDeleteView(APIView):
    """Delete (author or staff) or edit (author or staff) a post."""
    permission_classes = [IsAuthenticated]

    def delete(self, request, post_id):
        try:
            post = Post.objects.get(id=post_id)
        except Post.DoesNotExist:
            return Response({'error': 'Post not found'}, status=status.HTTP_404_NOT_FOUND)
        if not _may_moderate(request.user, post.author_id):
            return Response({'error': 'You can only delete your own posts'},
                            status=status.HTTP_403_FORBIDDEN)
        post.delete()
        return Response({'success': True})

    def patch(self, request, post_id):
        try:
            post = Post.objects.get(id=post_id)
        except Post.DoesNotExist:
            return Response({'error': 'Post not found'}, status=status.HTTP_404_NOT_FOUND)
        if not _may_moderate(request.user, post.author_id):
            return Response({'error': 'You can only edit your own posts'},
                            status=status.HTTP_403_FORBIDDEN)

        content = (request.data.get('content') or '').strip()
        if not content:
            return Response({'error': 'Content is required'}, status=status.HTTP_400_BAD_REQUEST)
        if len(content) > 1000:
            return Response({'error': 'Content is too long (max 1000 characters)'},
                            status=status.HTTP_400_BAD_REQUEST)

        post.content = content
        post.edited_at = timezone.now()
        post.save(update_fields=['content', 'edited_at', 'updated_at'])

        annotated = _annotate_posts(Post.objects.filter(id=post.id), request.user).first()
        return Response(PostSerializer(annotated).data)


class PostLikeView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [CommunityReactRateThrottle]

    def post(self, request, post_id):
        try:
            post = Post.objects.get(id=post_id)
        except Post.DoesNotExist:
            return Response({'error': 'Post not found'}, status=status.HTTP_404_NOT_FOUND)

        try:
            like, created = PostLike.objects.get_or_create(post=post, user=request.user)
        except IntegrityError:
            like, created = PostLike.objects.get(post=post, user=request.user), False
        if not created:
            like.delete()
            liked = False
        else:
            liked = True
            from analytics.tracker import track
            track('community_like', user=request.user, post_id=post_id)

        return Response({'liked': liked, 'like_count': post.likes.count()})


# --- Comments (nested) ---

class PostCommentsView(APIView):
    permission_classes = [IsAuthenticated]

    def get_throttles(self):
        # Only throttle comment creation, never reads
        if self.request.method == 'POST':
            return [CommunityPostRateThrottle()]
        return []

    def get(self, request, post_id):
        if not Post.objects.filter(id=post_id).exists():
            return Response({'error': 'Post not found'}, status=status.HTTP_404_NOT_FOUND)

        comments = (
            PostComment.objects
            .filter(post_id=post_id, parent__isnull=True, author__is_active=True)
            .select_related('author')
            .prefetch_related(
                Prefetch(
                    'replies',
                    queryset=PostComment.objects.filter(author__is_active=True)
                    .select_related('author').order_by('created_at'),
                )
            )
        )
        serializer = CommentSerializer(comments, many=True)
        return Response({'comments': serializer.data})

    def post(self, request, post_id):
        try:
            post = Post.objects.get(id=post_id)
        except Post.DoesNotExist:
            return Response({'error': 'Post not found'}, status=status.HTTP_404_NOT_FOUND)

        content = request.data.get('content', '').strip()
        if not content:
            return Response({'error': 'Content is required'}, status=status.HTTP_400_BAD_REQUEST)
        if len(content) > 500:
            return Response({'error': 'Content is too long (max 500 characters)'},
                            status=status.HTTP_400_BAD_REQUEST)

        parent = None
        parent_id = request.data.get('parent_id')
        if parent_id:
            try:
                parent = PostComment.objects.get(id=parent_id, post_id=post_id, parent__isnull=True)
            except PostComment.DoesNotExist:
                return Response({'error': 'Invalid parent comment'}, status=status.HTTP_400_BAD_REQUEST)

        comment = PostComment.objects.create(
            post=post, author=request.user, content=content, parent=parent,
        )

        from analytics.tracker import track
        track('community_comment', user=request.user, post_id=post_id)

        serializer = CommentReplySerializer(comment) if parent else CommentSerializer(comment)
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class CommentDeleteView(APIView):
    """Delete or edit a post comment. Author or staff."""
    permission_classes = [IsAuthenticated]

    def delete(self, request, comment_id):
        try:
            comment = PostComment.objects.get(id=comment_id)
        except PostComment.DoesNotExist:
            return Response({'error': 'Comment not found'}, status=status.HTTP_404_NOT_FOUND)
        if not _may_moderate(request.user, comment.author_id):
            return Response({'error': 'You can only delete your own comments'},
                            status=status.HTTP_403_FORBIDDEN)
        comment.delete()
        return Response({'success': True})

    def patch(self, request, comment_id):
        try:
            comment = PostComment.objects.get(id=comment_id)
        except PostComment.DoesNotExist:
            return Response({'error': 'Comment not found'}, status=status.HTTP_404_NOT_FOUND)
        if not _may_moderate(request.user, comment.author_id):
            return Response({'error': 'You can only edit your own comments'},
                            status=status.HTTP_403_FORBIDDEN)

        content = (request.data.get('content') or '').strip()
        if not content:
            return Response({'error': 'Content is required'}, status=status.HTTP_400_BAD_REQUEST)
        if len(content) > 500:
            return Response({'error': 'Content is too long (max 500 characters)'},
                            status=status.HTTP_400_BAD_REQUEST)

        comment.content = content
        comment.edited_at = timezone.now()
        comment.save(update_fields=['content', 'edited_at'])

        serializer = CommentReplySerializer(comment) if comment.parent_id else CommentSerializer(comment)
        return Response(serializer.data)


# --- Messaging ---

class ConversationsListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        conversations = (
            Conversation.objects
            .filter(Q(participant_1=request.user) | Q(participant_2=request.user))
            .select_related(
                'participant_1', 'participant_1__untappd_profile',
                'participant_2', 'participant_2__untappd_profile',
            )
            .prefetch_related(
                Prefetch(
                    'messages',
                    queryset=Message.objects.order_by('-created_at')[:1],
                    to_attr='prefetched_messages',
                ),
            )
            .annotate(
                unread_count_annotated=Count(
                    'messages',
                    filter=Q(messages__is_read=False) & ~Q(messages__sender=request.user),
                    distinct=True,
                ),
            )
            .order_by('-updated_at')
        )
        serializer = ConversationSerializer(
            conversations, many=True, context={'request': request}
        )
        return Response({'conversations': serializer.data})


class ConversationCreateView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            user_id = int(request.data.get('user_id'))
        except (TypeError, ValueError):
            return Response({'error': 'A valid user_id is required'}, status=status.HTTP_400_BAD_REQUEST)

        if user_id == request.user.id:
            return Response({'error': 'Cannot message yourself'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            other_profile = (
                CommunityProfile.objects
                .select_related('user')
                .get(user_id=user_id, is_visible=True)
            )
        except CommunityProfile.DoesNotExist:
            return Response({'error': 'User not found'}, status=status.HTTP_404_NOT_FOUND)

        conversation, created = Conversation.objects.get_or_create_between(
            request.user, other_profile.user,
        )
        serializer = ConversationSerializer(conversation, context={'request': request})
        return Response(serializer.data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class MessagesListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, conversation_id):
        try:
            conversation = Conversation.objects.get(
                Q(participant_1=request.user) | Q(participant_2=request.user),
                id=conversation_id,
            )
        except Conversation.DoesNotExist:
            return Response({'error': 'Conversation not found'}, status=status.HTTP_404_NOT_FOUND)

        # Newest first: page 1 = latest messages (mobile renders via inverted list)
        messages = conversation.messages.select_related('sender').order_by('-created_at', '-id')

        search = request.query_params.get('search', '').strip()
        if search:
            messages = messages.filter(content__icontains=search)

        paginator = MessagePagination()
        page = paginator.paginate_queryset(messages, request)
        serializer = MessageSerializer(page, many=True, context={
            'reaction_map': reaction_map('dm_message', [m.id for m in page], request.user),
        })
        return paginator.get_paginated_response(serializer.data)


class SendMessageView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [CommunityMessageRateThrottle]

    def post(self, request, conversation_id):
        try:
            conversation = Conversation.objects.get(
                Q(participant_1=request.user) | Q(participant_2=request.user),
                id=conversation_id,
            )
        except Conversation.DoesNotExist:
            return Response({'error': 'Conversation not found'}, status=status.HTTP_404_NOT_FOUND)

        serializer = SendMessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        message = Message.objects.create(
            conversation=conversation, sender=request.user, **serializer.validated_data,
        )
        conversation.save()

        from analytics.tracker import track
        track('community_message', user=request.user, conversation_id=conversation_id)

        _notify_dm_recipient(conversation, message)

        return Response(MessageSerializer(message).data, status=status.HTTP_201_CREATED)


class MessageDeleteView(APIView):
    """Delete a DM message. Sender, or staff (moderation — staff need not be a participant)."""
    permission_classes = [IsAuthenticated]

    def delete(self, request, conversation_id, message_id):
        conversations = Conversation.objects.filter(id=conversation_id)
        if not request.user.is_staff:
            conversations = conversations.filter(
                Q(participant_1=request.user) | Q(participant_2=request.user)
            )
        conversation = conversations.first()
        if conversation is None:
            return Response({'error': 'Conversation not found'}, status=status.HTTP_404_NOT_FOUND)

        try:
            message = Message.objects.get(id=message_id, conversation=conversation)
        except Message.DoesNotExist:
            return Response({'error': 'Message not found'}, status=status.HTTP_404_NOT_FOUND)

        if not _may_moderate(request.user, message.sender_id):
            return Response({'error': 'You can only delete your own messages'},
                            status=status.HTTP_403_FORBIDDEN)

        message.delete()
        return Response({'success': True})


class MessageReactView(APIView):
    """Toggle an emoji reaction on a DM message. Participants only."""
    permission_classes = [IsAuthenticated]
    throttle_classes = [CommunityReactRateThrottle]

    def post(self, request, conversation_id, message_id):
        try:
            conversation = Conversation.objects.get(
                Q(participant_1=request.user) | Q(participant_2=request.user),
                id=conversation_id,
            )
        except Conversation.DoesNotExist:
            return Response({'error': 'Conversation not found'}, status=status.HTTP_404_NOT_FOUND)

        try:
            message = Message.objects.get(id=message_id, conversation=conversation)
        except Message.DoesNotExist:
            return Response({'error': 'Message not found'}, status=status.HTTP_404_NOT_FOUND)

        emoji = (request.data.get('emoji') or '').strip()
        if emoji not in ALLOWED_REACTIONS:
            return Response({'error': 'Invalid emoji'}, status=status.HTTP_400_BAD_REQUEST)

        reacted, reactions, mine = toggle_reaction('dm_message', message, request.user, emoji)
        if reacted:
            from analytics.tracker import track
            track('community_message_reaction', user=request.user,
                  conversation_id=conversation_id, emoji=emoji)

        return Response({'reacted': reacted, 'reactions': reactions, 'mine': mine})


class MarkReadView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, conversation_id):
        try:
            conversation = Conversation.objects.get(
                Q(participant_1=request.user) | Q(participant_2=request.user),
                id=conversation_id,
            )
        except Conversation.DoesNotExist:
            return Response({'error': 'Conversation not found'}, status=status.HTTP_404_NOT_FOUND)

        conversation.messages.filter(is_read=False).exclude(sender=request.user).update(is_read=True)
        return Response({'success': True})


class UnreadCountView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        dm_unread = Message.objects.filter(
            Q(conversation__participant_1=request.user) |
            Q(conversation__participant_2=request.user),
            is_read=False,
        ).exclude(sender=request.user).count()

        # One query: per-GroupMembership unread count, summed in Python —
        # same annotation UnifiedChatsView uses, factored out below.
        group_unread = sum(
            m.unread_count_annotated
            for m in _group_unread_annotated_memberships(request.user)
        )

        return Response({
            'unread_count': dm_unread + group_unread,
            'dm_unread': dm_unread,
            'group_unread': group_unread,
        })


# --- Groups ---

class GroupsListView(APIView):
    """List groups the user is a member of."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        # Membership restricted via a subquery (id__in), not a multi-valued
        # join on the annotated queryset itself — joining memberships__user
        # directly here would make Django reuse that join for the
        # member_count_annotated Count('memberships') below, collapsing it
        # to 1 (only the current user's own membership row) for every group.
        groups = _annotate_groups(
            Group.objects.filter(
                is_active=True,
                id__in=GroupMembership.objects.filter(user=request.user).values('group'),
            ),
            request.user,
        )
        serializer = GroupSerializer(groups, many=True, context={'request': request})
        return Response({'groups': serializer.data})


class AvailableGroupsListView(APIView):
    """List all active groups for browsing/joining."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        groups = _annotate_groups(Group.objects.filter(is_active=True), request.user)
        serializer = GroupSerializer(groups, many=True, context={'request': request})
        return Response({'groups': serializer.data})


class GroupDetailView(APIView):
    """Group detail with member list."""
    permission_classes = [IsAuthenticated]

    def get(self, request, group_id):
        try:
            group = _annotate_groups(
                Group.objects.prefetch_related(
                    Prefetch('memberships', queryset=GroupMembership.objects.select_related('user'))
                ),
                request.user,
            ).get(id=group_id, is_active=True)
        except Group.DoesNotExist:
            return Response({'error': 'Group not found'}, status=status.HTTP_404_NOT_FOUND)

        serializer = GroupDetailSerializer(group, context={'request': request})
        return Response(serializer.data)


class GroupJoinView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, group_id):
        try:
            group = Group.objects.get(id=group_id, is_active=True)
        except Group.DoesNotExist:
            return Response({'error': 'Group not found'}, status=status.HTTP_404_NOT_FOUND)

        try:
            _, created = GroupMembership.objects.get_or_create(group=group, user=request.user)
        except IntegrityError:
            created = False
        if not created:
            # Idempotent: already a member is a success
            return Response({'success': True, 'already_member': True})

        from analytics.tracker import track
        track('community_group_join', user=request.user, group_id=group_id)

        return Response({'success': True}, status=status.HTTP_201_CREATED)


class GroupLeaveView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, group_id):
        try:
            membership = GroupMembership.objects.get(group_id=group_id, user=request.user)
        except GroupMembership.DoesNotExist:
            return Response({'error': 'Not a member'}, status=status.HTTP_400_BAD_REQUEST)

        membership.delete()

        from analytics.tracker import track
        track('community_group_leave', user=request.user, group_id=group_id)

        return Response({'success': True})


class GroupMessagesListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, group_id):
        # Existence before membership: a non-member probing a nonexistent
        # group id must get 404, not 403 (403 would confirm the id exists).
        if not Group.objects.filter(id=group_id, is_active=True).exists():
            return Response({'error': 'Group not found'}, status=status.HTTP_404_NOT_FOUND)

        if not GroupMembership.objects.filter(group_id=group_id, user=request.user).exists():
            return Response({'error': 'Not a member'}, status=status.HTTP_403_FORBIDDEN)

        # Newest first: page 1 = latest messages (mobile renders via inverted list)
        messages = (
            GroupMessage.objects
            .filter(group_id=group_id)
            .select_related('sender', 'sender__community_profile')
            .order_by('-created_at', '-id')
        )

        search = request.query_params.get('search', '').strip()
        if search:
            messages = messages.filter(content__icontains=search)

        paginator = MessagePagination()
        page = paginator.paginate_queryset(messages, request)
        serializer = GroupMessageSerializer(page, many=True, context={
            'reaction_map': reaction_map('group_message', [m.id for m in page], request.user),
        })
        return paginator.get_paginated_response(serializer.data)


class GroupSendMessageView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [CommunityMessageRateThrottle]

    def post(self, request, group_id):
        # Existence before membership: a non-member probing a nonexistent
        # group id must get 404, not 403 (403 would confirm the id exists).
        try:
            group = Group.objects.get(id=group_id, is_active=True)
        except Group.DoesNotExist:
            return Response({'error': 'Group not found'}, status=status.HTTP_404_NOT_FOUND)

        if not GroupMembership.objects.filter(group_id=group_id, user=request.user).exists():
            return Response({'error': 'Not a member'}, status=status.HTTP_403_FORBIDDEN)

        serializer = SendMessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        message = GroupMessage.objects.create(
            group=group, sender=request.user, **serializer.validated_data,
        )
        group.save()  # update updated_at

        from analytics.tracker import track
        track('community_group_message', user=request.user, group_id=group_id)

        return Response(GroupMessageSerializer(message).data, status=status.HTTP_201_CREATED)


class GroupMessageDeleteView(APIView):
    """Delete a group message. Sender, or staff (moderation — staff need not be a member)."""
    permission_classes = [IsAuthenticated]

    def delete(self, request, group_id, message_id):
        is_member = GroupMembership.objects.filter(group_id=group_id, user=request.user).exists()
        if not is_member and not request.user.is_staff:
            return Response({'error': 'Not a member'}, status=status.HTTP_403_FORBIDDEN)

        try:
            message = GroupMessage.objects.get(id=message_id, group_id=group_id)
        except GroupMessage.DoesNotExist:
            return Response({'error': 'Message not found'}, status=status.HTTP_404_NOT_FOUND)

        if not _may_moderate(request.user, message.sender_id):
            return Response({'error': 'You can only delete your own messages'},
                            status=status.HTTP_403_FORBIDDEN)

        message.delete()
        return Response({'success': True})


class GroupMessageReactView(APIView):
    """Toggle an emoji reaction on a group message. Members only."""
    permission_classes = [IsAuthenticated]
    throttle_classes = [CommunityReactRateThrottle]

    def post(self, request, group_id, message_id):
        if not GroupMembership.objects.filter(group_id=group_id, user=request.user).exists():
            return Response({'error': 'Not a member'}, status=status.HTTP_403_FORBIDDEN)

        try:
            message = GroupMessage.objects.get(id=message_id, group_id=group_id)
        except GroupMessage.DoesNotExist:
            return Response({'error': 'Message not found'}, status=status.HTTP_404_NOT_FOUND)

        emoji = (request.data.get('emoji') or '').strip()
        if emoji not in ALLOWED_REACTIONS:
            return Response({'error': 'Invalid emoji'}, status=status.HTTP_400_BAD_REQUEST)

        reacted, reactions, mine = toggle_reaction('group_message', message, request.user, emoji)
        if reacted:
            from analytics.tracker import track
            track('community_group_message_reaction', user=request.user,
                  group_id=group_id, emoji=emoji)

        return Response({'reacted': reacted, 'reactions': reactions, 'mine': mine})


class GroupMarkReadView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, group_id):
        try:
            membership = GroupMembership.objects.get(group_id=group_id, user=request.user)
        except GroupMembership.DoesNotExist:
            return Response({'error': 'Not a member'}, status=status.HTTP_403_FORBIDDEN)

        membership.last_read_at = timezone.now()
        membership.save(update_fields=['last_read_at'])
        return Response({'success': True})


# --- Unified Chats ---

class UnifiedChatsView(APIView):
    """Combined list of DM conversations + group chats, sorted by last activity."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        items = []

        # DM conversations — prefetch last message and profiles to avoid N+1
        conversations = (
            Conversation.objects
            .filter(Q(participant_1=user) | Q(participant_2=user))
            .select_related(
                'participant_1', 'participant_1__community_profile',
                'participant_2', 'participant_2__community_profile',
            )
            .prefetch_related(
                Prefetch(
                    'messages',
                    queryset=Message.objects.order_by('-created_at')[:1],
                    to_attr='prefetched_messages',
                ),
            )
            .annotate(
                unread_count_annotated=Count(
                    'messages',
                    filter=Q(messages__is_read=False) & ~Q(messages__sender=user),
                    distinct=True,
                ),
            )
        )
        for conv in conversations:
            last_msg = conv.prefetched_messages[0] if conv.prefetched_messages else None
            other = conv.get_other_user(user)
            profile = getattr(other, 'community_profile', None)
            display_name = (
                profile.get_display_name() if profile
                else other.first_name or 'Member'
            )
            items.append({
                'type': 'dm',
                'id': conv.id,
                'name': display_name,
                'image_url': None,
                'last_message': {
                    'content': last_msg.content,
                    'sender_id': last_msg.sender_id,
                    'created_at': last_msg.created_at,
                    'has_beer': bool(last_msg.beer_id),
                } if last_msg else None,
                'unread_count': conv.unread_count_annotated,
                'updated_at': conv.updated_at,
                'other_user_id': other.id,
                'member_count': None,
            })

        # Group chats — prefetch last message and annotate member count
        # (unread_count_annotated comes from the shared helper below, also
        # used by UnreadCountView for the badge total).
        memberships = (
            _group_unread_annotated_memberships(user)
            .select_related('group')
            .prefetch_related(
                Prefetch(
                    'group__messages',
                    queryset=GroupMessage.objects.order_by('-created_at')[:1],
                    to_attr='prefetched_messages',
                ),
            )
            .annotate(
                group_member_count=Count('group__memberships', distinct=True),
            )
        )
        for membership in memberships:
            group = membership.group
            last_msg = group.prefetched_messages[0] if group.prefetched_messages else None
            items.append({
                'type': 'group',
                'id': group.id,
                'name': group.name,
                'image_url': group.image_url or None,
                'last_message': {
                    'content': last_msg.content,
                    'sender_id': last_msg.sender_id,
                    'created_at': last_msg.created_at,
                    'has_beer': bool(last_msg.beer_id),
                } if last_msg else None,
                'unread_count': membership.unread_count_annotated,
                'updated_at': group.updated_at,
                'other_user_id': None,
                'member_count': membership.group_member_count,
            })

        items.sort(key=lambda x: x['updated_at'], reverse=True)
        return Response({'chats': items})


# --- Checkins ---

class MemberCheckinsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, user_id):
        if not CommunityProfile.objects.filter(user_id=user_id, is_visible=True).exists():
            return Response({'error': 'Member not found'}, status=status.HTTP_404_NOT_FOUND)

        checkins = CachedBeerCheckin.objects.filter(user_id=user_id)[:30]
        serializer = CachedBeerCheckinSerializer(checkins, many=True)
        return Response({'checkins': serializer.data})


# --- Helpers ---

# --- Suggestions (Forum) ---

class SuggestionPagination(PageNumberPagination):
    page_size = 20


class SuggestionsListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        sort = request.query_params.get('sort', 'top')
        suggestions = _annotate_suggestions(
            Suggestion.objects.filter(author__is_active=True), request.user,
        )

        search = request.query_params.get('search', '').strip()
        if search:
            suggestions = suggestions.filter(
                Q(title__icontains=search) | Q(content__icontains=search)
            )

        if sort == 'new':
            suggestions = suggestions.order_by('-created_at')
        else:
            suggestions = suggestions.order_by('-vote_count', '-created_at')

        paginator = SuggestionPagination()
        page = paginator.paginate_queryset(suggestions, request)
        serializer = SuggestionSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class SuggestionCreateView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [CommunityPostRateThrottle]

    def post(self, request):
        serializer = CreateSuggestionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        suggestion = serializer.save(author=request.user)

        from analytics.tracker import track
        track('community_suggestion', user=request.user, suggestion_id=suggestion.id)

        annotated = _annotate_suggestions(
            Suggestion.objects.filter(id=suggestion.id), request.user,
        ).first()
        return Response(SuggestionSerializer(annotated).data, status=status.HTTP_201_CREATED)


class SuggestionDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, suggestion_id):
        suggestion = _annotate_suggestions(
            Suggestion.objects.filter(id=suggestion_id, author__is_active=True), request.user,
        ).first()
        if suggestion is None:
            return Response({'error': 'Suggestion not found'}, status=status.HTTP_404_NOT_FOUND)
        return Response(SuggestionSerializer(suggestion).data)


class SuggestionDeleteView(APIView):
    """Delete or edit (title/content) a suggestion. Author or staff."""
    permission_classes = [IsAuthenticated]

    def delete(self, request, suggestion_id):
        try:
            suggestion = Suggestion.objects.get(id=suggestion_id)
        except Suggestion.DoesNotExist:
            return Response({'error': 'Suggestion not found'}, status=status.HTTP_404_NOT_FOUND)
        if not _may_moderate(request.user, suggestion.author_id):
            return Response({'error': 'You can only delete your own suggestions'},
                            status=status.HTTP_403_FORBIDDEN)
        suggestion.delete()
        return Response({'success': True})

    def patch(self, request, suggestion_id):
        try:
            suggestion = Suggestion.objects.get(id=suggestion_id)
        except Suggestion.DoesNotExist:
            return Response({'error': 'Suggestion not found'}, status=status.HTTP_404_NOT_FOUND)
        if not _may_moderate(request.user, suggestion.author_id):
            return Response({'error': 'You can only edit your own suggestions'},
                            status=status.HTTP_403_FORBIDDEN)

        update_fields = []
        if 'title' in request.data:
            title = (request.data.get('title') or '').strip()
            if not title:
                return Response({'error': 'Title is required'}, status=status.HTTP_400_BAD_REQUEST)
            if len(title) > 200:
                return Response({'error': 'Title is too long (max 200 characters)'},
                                status=status.HTTP_400_BAD_REQUEST)
            suggestion.title = title
            update_fields.append('title')
        if 'content' in request.data:
            content = (request.data.get('content') or '').strip()
            if not content:
                return Response({'error': 'Content is required'}, status=status.HTTP_400_BAD_REQUEST)
            if len(content) > 1000:
                return Response({'error': 'Content is too long (max 1000 characters)'},
                                status=status.HTTP_400_BAD_REQUEST)
            suggestion.content = content
            update_fields.append('content')

        if not update_fields:
            return Response({'error': 'Nothing to update'}, status=status.HTTP_400_BAD_REQUEST)

        suggestion.edited_at = timezone.now()
        suggestion.save(update_fields=update_fields + ['edited_at', 'updated_at'])

        annotated = _annotate_suggestions(
            Suggestion.objects.filter(id=suggestion.id), request.user,
        ).first()
        return Response(SuggestionSerializer(annotated).data)


class SuggestionVoteView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [CommunityReactRateThrottle]

    def post(self, request, suggestion_id):
        try:
            suggestion = Suggestion.objects.get(id=suggestion_id)
        except Suggestion.DoesNotExist:
            return Response({'error': 'Suggestion not found'}, status=status.HTTP_404_NOT_FOUND)

        try:
            vote, created = SuggestionVote.objects.get_or_create(
                suggestion=suggestion, user=request.user,
            )
        except IntegrityError:
            vote, created = SuggestionVote.objects.get(
                suggestion=suggestion, user=request.user,
            ), False
        if not created:
            vote.delete()
            voted = False
        else:
            voted = True
            from analytics.tracker import track
            track('community_suggestion_vote', user=request.user, suggestion_id=suggestion_id)

        return Response({'voted': voted, 'vote_count': suggestion.votes.count()})


class SuggestionCommentsView(APIView):
    permission_classes = [IsAuthenticated]

    def get_throttles(self):
        # Only throttle comment creation, never reads
        if self.request.method == 'POST':
            return [CommunityPostRateThrottle()]
        return []

    def get(self, request, suggestion_id):
        if not Suggestion.objects.filter(id=suggestion_id).exists():
            return Response({'error': 'Suggestion not found'}, status=status.HTTP_404_NOT_FOUND)

        comments = _annotate_suggestion_comments(
            SuggestionComment.objects.filter(suggestion_id=suggestion_id, author__is_active=True),
            request.user,
        )
        serializer = SuggestionCommentSerializer(comments, many=True)
        return Response({'comments': serializer.data})

    def post(self, request, suggestion_id):
        try:
            suggestion = Suggestion.objects.get(id=suggestion_id)
        except Suggestion.DoesNotExist:
            return Response({'error': 'Suggestion not found'}, status=status.HTTP_404_NOT_FOUND)

        content = request.data.get('content', '').strip()
        if not content:
            return Response({'error': 'Content is required'}, status=status.HTTP_400_BAD_REQUEST)
        if len(content) > 500:
            return Response({'error': 'Content is too long (max 500 characters)'},
                            status=status.HTTP_400_BAD_REQUEST)

        comment = SuggestionComment.objects.create(
            suggestion=suggestion, author=request.user, content=content,
        )

        from analytics.tracker import track
        track('community_suggestion_comment', user=request.user, suggestion_id=suggestion_id)

        annotated = _annotate_suggestion_comments(
            SuggestionComment.objects.filter(id=comment.id), request.user,
        ).first()
        serializer = SuggestionCommentSerializer(annotated)
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class SuggestionCommentVoteView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [CommunityReactRateThrottle]

    def post(self, request, comment_id):
        try:
            comment = SuggestionComment.objects.get(id=comment_id)
        except SuggestionComment.DoesNotExist:
            return Response({'error': 'Comment not found'}, status=status.HTTP_404_NOT_FOUND)

        try:
            vote, created = SuggestionCommentVote.objects.get_or_create(
                comment=comment, user=request.user,
            )
        except IntegrityError:
            vote, created = SuggestionCommentVote.objects.get(
                comment=comment, user=request.user,
            ), False
        if not created:
            vote.delete()
            voted = False
        else:
            voted = True

        return Response({'voted': voted, 'vote_count': comment.votes.count()})


class SuggestionCommentDeleteView(APIView):
    """Delete or edit a suggestion comment. Author or staff."""
    permission_classes = [IsAuthenticated]

    def delete(self, request, comment_id):
        try:
            comment = SuggestionComment.objects.get(id=comment_id)
        except SuggestionComment.DoesNotExist:
            return Response({'error': 'Comment not found'}, status=status.HTTP_404_NOT_FOUND)
        if not _may_moderate(request.user, comment.author_id):
            return Response({'error': 'You can only delete your own comments'},
                            status=status.HTTP_403_FORBIDDEN)
        comment.delete()
        return Response({'success': True})

    def patch(self, request, comment_id):
        try:
            comment = SuggestionComment.objects.get(id=comment_id)
        except SuggestionComment.DoesNotExist:
            return Response({'error': 'Comment not found'}, status=status.HTTP_404_NOT_FOUND)
        if not _may_moderate(request.user, comment.author_id):
            return Response({'error': 'You can only edit your own comments'},
                            status=status.HTTP_403_FORBIDDEN)

        content = (request.data.get('content') or '').strip()
        if not content:
            return Response({'error': 'Content is required'}, status=status.HTTP_400_BAD_REQUEST)
        if len(content) > 500:
            return Response({'error': 'Content is too long (max 500 characters)'},
                            status=status.HTTP_400_BAD_REQUEST)

        comment.content = content
        comment.edited_at = timezone.now()
        comment.save(update_fields=['content', 'edited_at'])

        annotated = _annotate_suggestion_comments(
            SuggestionComment.objects.filter(id=comment.id), request.user,
        ).first()
        return Response(SuggestionCommentSerializer(annotated).data)


# --- Helpers ---

def _annotate_suggestion_comments(queryset, request_user):
    return queryset.select_related(
        'author', 'author__community_profile', 'author__untappd_profile',
    ).annotate(
        vote_count=Count('votes', distinct=True),
        is_voted=Exists(
            SuggestionCommentVote.objects.filter(comment=OuterRef('pk'), user=request_user)
        ),
    )


def _annotate_suggestions(queryset, request_user):
    return queryset.select_related(
        'author', 'author__community_profile', 'author__untappd_profile',
    ).annotate(
        vote_count=Count('votes', distinct=True),
        comment_count=Count('comments', distinct=True),
        is_voted=Exists(
            SuggestionVote.objects.filter(suggestion=OuterRef('pk'), user=request_user)
        ),
    )


def _annotate_groups(queryset, request_user):
    return queryset.annotate(
        member_count_annotated=Count('memberships', distinct=True),
        is_member_annotated=Exists(
            GroupMembership.objects.filter(group=OuterRef('pk'), user=request_user)
        ),
    )


def _group_unread_annotated_memberships(user):
    """`user`'s GroupMembership rows (active groups only), each annotated
    with `unread_count_annotated`: GroupMessages in that group created after
    last_read_at (or joined_at when never read), excluding the user's own
    messages. One query regardless of how many groups the user is in — shared
    by UnifiedChatsView (per-group display) and UnreadCountView (summed for
    the badge total)."""
    return GroupMembership.objects.filter(
        user=user, group__is_active=True,
    ).annotate(
        unread_count_annotated=Count(
            'group__messages',
            filter=(
                Q(group__messages__created_at__gt=Coalesce(F('last_read_at'), F('joined_at')))
                & ~Q(group__messages__sender=user)
            ),
            distinct=True,
        ),
    )


def _annotate_posts(queryset, request_user):
    return queryset.select_related(
        'author', 'author__community_profile', 'author__untappd_profile',
    ).annotate(
        like_count=Count('likes', distinct=True),
        comment_count=Count('comments', distinct=True),
        is_liked=Exists(
            PostLike.objects.filter(post=OuterRef('pk'), user=request_user)
        ),
    )
