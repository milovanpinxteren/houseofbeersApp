from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError, connection
from django.test.utils import CaptureQueriesContext, override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from .models import (
    CachedBeerCheckin, Conversation, Group, GroupMembership, GroupMessage,
    Message, Post, PostComment, Suggestion, SuggestionComment, SuggestionVote,
)

User = get_user_model()


def make_user(tag, visible=True, display_name=''):
    """Create a user; the post_save signal auto-creates a CommunityProfile."""
    user = User.objects.create_user(
        username=f'user_{tag}',
        email=f'{tag}@example.com',
        password='test-pass-123',
        first_name=tag.capitalize(),
    )
    profile = user.community_profile
    if not visible or display_name:
        profile.is_visible = visible
        profile.display_name = display_name
        profile.save()
    return user


def auth_client(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def make_staff(tag):
    user = make_user(tag)
    user.is_staff = True
    user.save(update_fields=['is_staff'])
    return user


def deactivate(user):
    user.is_active = False
    user.save(update_fields=['is_active'])
    return user


class MessageOrderingTests(APITestCase):
    """Page 1 must return the NEWEST 30 messages (the pre-fix behavior returned
    the oldest 30, freezing chats past 30 messages)."""

    def setUp(self):
        self.a = make_user('alice')
        self.b = make_user('bob')
        self.client = auth_client(self.a)

    def _spread_timestamps(self, model, objs):
        """Give each message a distinct, increasing created_at (auto_now_add
        can collide within one test run)."""
        base = timezone.now() - timedelta(hours=1)
        for i, obj in enumerate(objs):
            model.objects.filter(id=obj.id).update(created_at=base + timedelta(seconds=i))

    def test_dm_messages_page1_is_newest_30(self):
        conv, _ = Conversation.objects.get_or_create_between(self.a, self.b)
        msgs = [
            Message.objects.create(conversation=conv, sender=self.a, content=f'msg-{i}')
            for i in range(1, 36)
        ]
        self._spread_timestamps(Message, msgs)

        page1 = self.client.get(f'/api/community/conversations/{conv.id}/messages/')
        self.assertEqual(page1.status_code, 200)
        results = page1.data['results']
        self.assertEqual(len(results), 30)
        self.assertEqual(results[0]['content'], 'msg-35')  # newest first
        self.assertEqual(results[-1]['content'], 'msg-6')

        page2 = self.client.get(f'/api/community/conversations/{conv.id}/messages/?page=2')
        self.assertEqual(page2.status_code, 200)
        self.assertEqual(
            [m['content'] for m in page2.data['results']],
            ['msg-5', 'msg-4', 'msg-3', 'msg-2', 'msg-1'],
        )

    def test_group_messages_page1_is_newest_30(self):
        group = Group.objects.create(name='Stout Lovers')
        GroupMembership.objects.create(group=group, user=self.a)
        msgs = [
            GroupMessage.objects.create(group=group, sender=self.a, content=f'gmsg-{i}')
            for i in range(1, 36)
        ]
        self._spread_timestamps(GroupMessage, msgs)

        page1 = self.client.get(f'/api/community/groups/{group.id}/messages/')
        self.assertEqual(page1.status_code, 200)
        results = page1.data['results']
        self.assertEqual(len(results), 30)
        self.assertEqual(results[0]['content'], 'gmsg-35')
        self.assertEqual(results[-1]['content'], 'gmsg-6')

        page2 = self.client.get(f'/api/community/groups/{group.id}/messages/?page=2')
        self.assertEqual(
            [m['content'] for m in page2.data['results']],
            ['gmsg-5', 'gmsg-4', 'gmsg-3', 'gmsg-2', 'gmsg-1'],
        )


class MessageDeleteTests(APITestCase):
    def setUp(self):
        self.a = make_user('alice')
        self.b = make_user('bob')
        self.outsider = make_user('carol')
        self.conv, _ = Conversation.objects.get_or_create_between(self.a, self.b)
        self.group = Group.objects.create(name='IPA Fans')
        GroupMembership.objects.create(group=self.group, user=self.a)
        GroupMembership.objects.create(group=self.group, user=self.b)

    def test_delete_own_dm_message(self):
        msg = Message.objects.create(conversation=self.conv, sender=self.a, content='mine')
        resp = auth_client(self.a).delete(
            f'/api/community/conversations/{self.conv.id}/messages/{msg.id}/'
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Message.objects.filter(id=msg.id).exists())

    def test_cannot_delete_other_users_dm_message(self):
        msg = Message.objects.create(conversation=self.conv, sender=self.b, content='bobs')
        resp = auth_client(self.a).delete(
            f'/api/community/conversations/{self.conv.id}/messages/{msg.id}/'
        )
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(Message.objects.filter(id=msg.id).exists())

    def test_non_participant_gets_404_for_dm_message(self):
        msg = Message.objects.create(conversation=self.conv, sender=self.a, content='hi')
        resp = auth_client(self.outsider).delete(
            f'/api/community/conversations/{self.conv.id}/messages/{msg.id}/'
        )
        self.assertEqual(resp.status_code, 404)
        self.assertTrue(Message.objects.filter(id=msg.id).exists())

    def test_delete_own_group_message(self):
        msg = GroupMessage.objects.create(group=self.group, sender=self.a, content='mine')
        resp = auth_client(self.a).delete(
            f'/api/community/groups/{self.group.id}/messages/{msg.id}/'
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(GroupMessage.objects.filter(id=msg.id).exists())

    def test_cannot_delete_other_members_group_message(self):
        msg = GroupMessage.objects.create(group=self.group, sender=self.b, content='bobs')
        resp = auth_client(self.a).delete(
            f'/api/community/groups/{self.group.id}/messages/{msg.id}/'
        )
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(GroupMessage.objects.filter(id=msg.id).exists())

    def test_non_member_cannot_delete_group_message(self):
        msg = GroupMessage.objects.create(group=self.group, sender=self.a, content='hi')
        resp = auth_client(self.outsider).delete(
            f'/api/community/groups/{self.group.id}/messages/{msg.id}/'
        )
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(GroupMessage.objects.filter(id=msg.id).exists())


class GroupUnreadCountTests(APITestCase):
    def setUp(self):
        self.a = make_user('alice')
        self.b = make_user('bob')
        self.group = Group.objects.create(name='Lambic Lounge')
        GroupMembership.objects.create(group=self.group, user=self.a)
        GroupMembership.objects.create(group=self.group, user=self.b)
        # auto_now_add timestamps can collide on coarse clocks (Windows ~1ms),
        # so make join-before-message ordering explicit.
        GroupMembership.objects.update(joined_at=timezone.now() - timedelta(minutes=10))
        base = timezone.now() - timedelta(minutes=5)
        for i in range(3):
            msg = GroupMessage.objects.create(group=self.group, sender=self.a, content=f'm{i}')
            GroupMessage.objects.filter(id=msg.id).update(created_at=base + timedelta(seconds=i))

    def _group_chat(self, user):
        resp = auth_client(user).get('/api/community/chats/')
        self.assertEqual(resp.status_code, 200)
        groups = [c for c in resp.data['chats'] if c['type'] == 'group']
        self.assertEqual(len(groups), 1)
        return groups[0]

    def test_never_read_member_counts_since_joined(self):
        # B has last_read_at=None → falls back to joined_at → all 3 unread
        self.assertIsNone(GroupMembership.objects.get(user=self.b).last_read_at)
        self.assertEqual(self._group_chat(self.b)['unread_count'], 3)

    def test_own_messages_never_count_as_unread(self):
        self.assertEqual(self._group_chat(self.a)['unread_count'], 0)

    def test_mark_read_resets_unread(self):
        resp = auth_client(self.b).post(f'/api/community/groups/{self.group.id}/read/')
        self.assertEqual(resp.status_code, 200)
        self.assertIsNotNone(GroupMembership.objects.get(user=self.b).last_read_at)
        self.assertEqual(self._group_chat(self.b)['unread_count'], 0)

        # A new message after reading becomes unread again (created_at pushed
        # past last_read_at so a coarse clock cannot make them collide)
        msg = GroupMessage.objects.create(group=self.group, sender=self.a, content='new')
        GroupMessage.objects.filter(id=msg.id).update(
            created_at=timezone.now() + timedelta(seconds=10),
        )
        self.assertEqual(self._group_chat(self.b)['unread_count'], 1)

    def test_messages_before_join_do_not_count(self):
        late = make_user('dave')
        GroupMembership.objects.create(group=self.group, user=late)  # joins after the 3 messages
        self.assertEqual(self._group_chat(late)['unread_count'], 0)

    def test_mark_read_requires_membership(self):
        outsider = make_user('carol')
        resp = auth_client(outsider).post(f'/api/community/groups/{self.group.id}/read/')
        self.assertEqual(resp.status_code, 403)


class CheckinPrivacyTests(APITestCase):
    def setUp(self):
        self.viewer = make_user('viewer')
        self.hidden = make_user('hidden', visible=False)
        self.visible = make_user('shown')
        for user in (self.hidden, self.visible):
            CachedBeerCheckin.objects.create(user=user, beer_title='Westvleteren 12')
        self.client = auth_client(self.viewer)

    def test_hidden_user_checkins_404(self):
        resp = self.client.get(f'/api/community/members/{self.hidden.id}/checkins/')
        self.assertEqual(resp.status_code, 404)

    def test_visible_user_checkins_200(self):
        resp = self.client.get(f'/api/community/members/{self.visible.id}/checkins/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['checkins']), 1)
        self.assertEqual(resp.data['checkins'][0]['beer_title'], 'Westvleteren 12')


class MemberSearchPrivacyTests(APITestCase):
    def setUp(self):
        self.viewer = make_user('viewer')
        # Email contains a unique token that appears nowhere in the names
        self.target = User.objects.create_user(
            username='user_target',
            email='zq7xtoken@example.com',
            password='test-pass-123',
            first_name='Frank',
        )
        profile = self.target.community_profile
        profile.display_name = 'HopHead'
        profile.save()
        self.client = auth_client(self.viewer)

    def _search_ids(self, term):
        resp = self.client.get(f'/api/community/members/?search={term}')
        self.assertEqual(resp.status_code, 200)
        return [m['user_id'] for m in resp.data['results']]

    def test_search_does_not_match_email(self):
        self.assertNotIn(self.target.id, self._search_ids('zq7xtoken'))

    def test_search_matches_display_name(self):
        self.assertIn(self.target.id, self._search_ids('HopHead'))

    def test_search_matches_first_name(self):
        self.assertIn(self.target.id, self._search_ids('Frank'))


class ConversationCreateTests(APITestCase):
    def setUp(self):
        self.a = make_user('alice')
        self.hidden = make_user('hidden', visible=False)
        self.visible = make_user('bob')
        self.client = auth_client(self.a)

    def test_non_int_user_id_is_400_not_500(self):
        resp = self.client.post('/api/community/conversations/create/', {'user_id': 'abc'})
        self.assertEqual(resp.status_code, 400)

    def test_missing_user_id_is_400(self):
        resp = self.client.post('/api/community/conversations/create/', {})
        self.assertEqual(resp.status_code, 400)

    def test_hidden_user_is_404(self):
        resp = self.client.post(
            '/api/community/conversations/create/', {'user_id': self.hidden.id},
        )
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(Conversation.objects.count(), 0)

    def test_visible_user_creates_conversation(self):
        resp = self.client.post(
            '/api/community/conversations/create/', {'user_id': self.visible.id},
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(Conversation.objects.count(), 1)
        self.assertEqual(resp.data['other_user']['user_id'], self.visible.id)


class SuggestionDetailTests(APITestCase):
    def setUp(self):
        self.a = make_user('alice')
        self.b = make_user('bob')
        self.suggestion = Suggestion.objects.create(
            author=self.a, title='More sours', content='Please stock more sours',
        )
        SuggestionVote.objects.create(suggestion=self.suggestion, user=self.b)
        SuggestionComment.objects.create(
            suggestion=self.suggestion, author=self.b, content='Yes please',
        )

    def test_detail_returns_annotated_suggestion(self):
        resp = auth_client(self.b).get(
            f'/api/community/suggestions/{self.suggestion.id}/detail/'
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['id'], self.suggestion.id)
        self.assertEqual(resp.data['title'], 'More sours')
        self.assertEqual(resp.data['vote_count'], 1)
        self.assertEqual(resp.data['comment_count'], 1)
        self.assertTrue(resp.data['is_voted'])  # B voted

    def test_detail_is_voted_false_for_non_voter(self):
        resp = auth_client(self.a).get(
            f'/api/community/suggestions/{self.suggestion.id}/detail/'
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.data['is_voted'])

    def test_unknown_id_is_404(self):
        resp = auth_client(self.a).get('/api/community/suggestions/999999/detail/')
        self.assertEqual(resp.status_code, 404)


class GroupJoinIdempotencyTests(APITestCase):
    def setUp(self):
        self.a = make_user('alice')
        self.group = Group.objects.create(name='Quadrupel Quorum')
        self.client = auth_client(self.a)

    def test_joining_twice_succeeds_with_one_membership(self):
        first = self.client.post(f'/api/community/groups/{self.group.id}/join/')
        self.assertIn(first.status_code, (200, 201))

        second = self.client.post(f'/api/community/groups/{self.group.id}/join/')
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.data.get('success'))

        self.assertEqual(
            GroupMembership.objects.filter(group=self.group, user=self.a).count(), 1,
        )


class PostValidationTests(APITestCase):
    def setUp(self):
        self.a = make_user('alice')
        self.client = auth_client(self.a)

    def test_beer_rating_above_5_rejected(self):
        resp = self.client.post('/api/community/posts/', {
            'post_type': 'review', 'content': 'Amazing', 'beer_rating': '9.99',
        })
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Post.objects.count(), 0)

    def test_beer_rating_valid_accepted(self):
        resp = self.client.post('/api/community/posts/', {
            'post_type': 'review', 'content': 'Amazing', 'beer_rating': '4.5',
        })
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(Post.objects.count(), 1)
        self.assertEqual(float(Post.objects.get().beer_rating), 4.5)


class CommentsNotFoundTests(APITestCase):
    def setUp(self):
        self.a = make_user('alice')
        self.client = auth_client(self.a)

    def test_comments_on_nonexistent_post_404(self):
        resp = self.client.get('/api/community/posts/999999/comments/')
        self.assertEqual(resp.status_code, 404)

    def test_comments_on_nonexistent_suggestion_404(self):
        resp = self.client.get('/api/community/suggestions/999999/comments/')
        self.assertEqual(resp.status_code, 404)

    def test_comments_on_existing_post_200(self):
        post = Post.objects.create(author=self.a, content='hello')
        resp = self.client.get(f'/api/community/posts/{post.id}/comments/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['comments'], [])


class StaffModerationTests(APITestCase):
    """Staff (is_staff) may delete ALL community content; regular users only their own."""

    def setUp(self):
        self.author = make_user('alice')
        self.other = make_user('bob')
        self.staff = make_staff('moderator')
        self.post = Post.objects.create(author=self.author, content='my post')
        self.comment = PostComment.objects.create(
            post=self.post, author=self.author, content='my comment',
        )
        self.suggestion = Suggestion.objects.create(
            author=self.author, title='More stouts', content='Please',
        )
        self.sugg_comment = SuggestionComment.objects.create(
            suggestion=self.suggestion, author=self.author, content='agree',
        )
        self.conv, _ = Conversation.objects.get_or_create_between(self.author, self.other)
        self.dm = Message.objects.create(conversation=self.conv, sender=self.author, content='hi')
        self.group = Group.objects.create(name='Tripel Trouble')
        GroupMembership.objects.create(group=self.group, user=self.author)
        self.gmsg = GroupMessage.objects.create(group=self.group, sender=self.author, content='hi')

    # --- Staff can delete others' content ---

    def test_staff_can_delete_others_post(self):
        resp = auth_client(self.staff).delete(f'/api/community/posts/{self.post.id}/')
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Post.objects.filter(id=self.post.id).exists())

    def test_staff_can_delete_others_comment(self):
        resp = auth_client(self.staff).delete(f'/api/community/comments/{self.comment.id}/')
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(PostComment.objects.filter(id=self.comment.id).exists())

    def test_staff_can_delete_dm_message_without_being_participant(self):
        resp = auth_client(self.staff).delete(
            f'/api/community/conversations/{self.conv.id}/messages/{self.dm.id}/'
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Message.objects.filter(id=self.dm.id).exists())

    def test_staff_can_delete_group_message_without_being_member(self):
        resp = auth_client(self.staff).delete(
            f'/api/community/groups/{self.group.id}/messages/{self.gmsg.id}/'
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(GroupMessage.objects.filter(id=self.gmsg.id).exists())

    def test_staff_can_delete_others_suggestion(self):
        resp = auth_client(self.staff).delete(f'/api/community/suggestions/{self.suggestion.id}/')
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Suggestion.objects.filter(id=self.suggestion.id).exists())

    def test_staff_can_delete_others_suggestion_comment(self):
        resp = auth_client(self.staff).delete(
            f'/api/community/suggestions/comments/{self.sugg_comment.id}/'
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(SuggestionComment.objects.filter(id=self.sugg_comment.id).exists())

    # --- Regular users cannot delete others' content (403, object survives) ---

    def test_non_staff_cannot_delete_others_post(self):
        resp = auth_client(self.other).delete(f'/api/community/posts/{self.post.id}/')
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(Post.objects.filter(id=self.post.id).exists())

    def test_non_staff_cannot_delete_others_comment(self):
        resp = auth_client(self.other).delete(f'/api/community/comments/{self.comment.id}/')
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(PostComment.objects.filter(id=self.comment.id).exists())

    def test_non_staff_cannot_delete_others_dm_message(self):
        resp = auth_client(self.other).delete(
            f'/api/community/conversations/{self.conv.id}/messages/{self.dm.id}/'
        )
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(Message.objects.filter(id=self.dm.id).exists())

    def test_non_staff_cannot_delete_others_suggestion(self):
        resp = auth_client(self.other).delete(f'/api/community/suggestions/{self.suggestion.id}/')
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(Suggestion.objects.filter(id=self.suggestion.id).exists())

    def test_delete_nonexistent_post_is_404(self):
        resp = auth_client(self.staff).delete('/api/community/posts/999999/')
        self.assertEqual(resp.status_code, 404)

    def test_me_endpoint_exposes_is_staff(self):
        resp = auth_client(self.staff).get('/api/users/me/')
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.data['is_staff'])

        resp = auth_client(self.other).get('/api/users/me/')
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.data['is_staff'])


class EditEndpointTests(APITestCase):
    """PATCH edit endpoints: author or staff, edited_at gets set, others get 403."""

    def setUp(self):
        self.author = make_user('alice')
        self.other = make_user('bob')
        self.staff = make_staff('moderator')
        self.post = Post.objects.create(author=self.author, content='original')
        self.comment = PostComment.objects.create(
            post=self.post, author=self.author, content='original comment',
        )
        self.suggestion = Suggestion.objects.create(
            author=self.author, title='Old title', content='Old content',
        )
        self.sugg_comment = SuggestionComment.objects.create(
            suggestion=self.suggestion, author=self.author, content='original',
        )

    def test_author_can_edit_own_post(self):
        resp = auth_client(self.author).patch(
            f'/api/community/posts/{self.post.id}/', {'content': 'updated'},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['content'], 'updated')
        self.assertIsNotNone(resp.data['edited_at'])
        self.post.refresh_from_db()
        self.assertEqual(self.post.content, 'updated')
        self.assertIsNotNone(self.post.edited_at)

    def test_staff_can_edit_others_post(self):
        resp = auth_client(self.staff).patch(
            f'/api/community/posts/{self.post.id}/', {'content': 'moderated'},
        )
        self.assertEqual(resp.status_code, 200)
        self.post.refresh_from_db()
        self.assertEqual(self.post.content, 'moderated')

    def test_non_author_non_staff_cannot_edit_post(self):
        resp = auth_client(self.other).patch(
            f'/api/community/posts/{self.post.id}/', {'content': 'hacked'},
        )
        self.assertEqual(resp.status_code, 403)
        self.post.refresh_from_db()
        self.assertEqual(self.post.content, 'original')
        self.assertIsNone(self.post.edited_at)

    def test_edit_post_empty_content_is_400(self):
        resp = auth_client(self.author).patch(
            f'/api/community/posts/{self.post.id}/', {'content': '   '},
        )
        self.assertEqual(resp.status_code, 400)

    def test_edit_post_too_long_is_400(self):
        resp = auth_client(self.author).patch(
            f'/api/community/posts/{self.post.id}/', {'content': 'x' * 1001},
        )
        self.assertEqual(resp.status_code, 400)

    def test_edit_nonexistent_post_is_404(self):
        resp = auth_client(self.author).patch(
            '/api/community/posts/999999/', {'content': 'x'},
        )
        self.assertEqual(resp.status_code, 404)

    def test_author_can_edit_own_comment_sets_edited_at(self):
        resp = auth_client(self.author).patch(
            f'/api/community/comments/{self.comment.id}/', {'content': 'edited comment'},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['content'], 'edited comment')
        self.assertIsNotNone(resp.data['edited_at'])

    def test_non_author_cannot_edit_comment(self):
        resp = auth_client(self.other).patch(
            f'/api/community/comments/{self.comment.id}/', {'content': 'nope'},
        )
        self.assertEqual(resp.status_code, 403)

    def test_edit_comment_over_500_is_400(self):
        resp = auth_client(self.author).patch(
            f'/api/community/comments/{self.comment.id}/', {'content': 'y' * 600},
        )
        self.assertEqual(resp.status_code, 400)
        self.comment.refresh_from_db()
        self.assertEqual(self.comment.content, 'original comment')

    def test_author_can_edit_suggestion_title_and_content(self):
        resp = auth_client(self.author).patch(
            f'/api/community/suggestions/{self.suggestion.id}/',
            {'title': 'New title', 'content': 'New content'},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['title'], 'New title')
        self.assertEqual(resp.data['content'], 'New content')
        self.assertIsNotNone(resp.data['edited_at'])

    def test_edit_suggestion_title_only(self):
        resp = auth_client(self.author).patch(
            f'/api/community/suggestions/{self.suggestion.id}/', {'title': 'Only title'},
        )
        self.assertEqual(resp.status_code, 200)
        self.suggestion.refresh_from_db()
        self.assertEqual(self.suggestion.title, 'Only title')
        self.assertEqual(self.suggestion.content, 'Old content')

    def test_edit_suggestion_without_fields_is_400(self):
        resp = auth_client(self.author).patch(
            f'/api/community/suggestions/{self.suggestion.id}/', {},
        )
        self.assertEqual(resp.status_code, 400)

    def test_staff_can_edit_others_suggestion(self):
        resp = auth_client(self.staff).patch(
            f'/api/community/suggestions/{self.suggestion.id}/', {'content': 'moderated'},
        )
        self.assertEqual(resp.status_code, 200)

    def test_non_author_cannot_edit_suggestion(self):
        resp = auth_client(self.other).patch(
            f'/api/community/suggestions/{self.suggestion.id}/', {'content': 'nope'},
        )
        self.assertEqual(resp.status_code, 403)

    def test_author_can_edit_suggestion_comment(self):
        resp = auth_client(self.author).patch(
            f'/api/community/suggestions/comments/{self.sugg_comment.id}/',
            {'content': 'edited'},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['content'], 'edited')
        self.assertIsNotNone(resp.data['edited_at'])

    def test_non_author_cannot_edit_suggestion_comment(self):
        resp = auth_client(self.other).patch(
            f'/api/community/suggestions/comments/{self.sugg_comment.id}/',
            {'content': 'nope'},
        )
        self.assertEqual(resp.status_code, 403)

    def test_chat_messages_have_no_edit_endpoint(self):
        conv, _ = Conversation.objects.get_or_create_between(self.author, self.other)
        msg = Message.objects.create(conversation=conv, sender=self.author, content='hi')
        resp = auth_client(self.author).patch(
            f'/api/community/conversations/{conv.id}/messages/{msg.id}/', {'content': 'x'},
        )
        self.assertEqual(resp.status_code, 405)

        group = Group.objects.create(name='No Edit Club')
        GroupMembership.objects.create(group=group, user=self.author)
        gmsg = GroupMessage.objects.create(group=group, sender=self.author, content='hi')
        resp = auth_client(self.author).patch(
            f'/api/community/groups/{group.id}/messages/{gmsg.id}/', {'content': 'x'},
        )
        self.assertEqual(resp.status_code, 405)


class QueryCountRegressionTests(APITestCase):
    """The query count of the list endpoints must not scale with row count —
    this is the guard for the N+1 fixes at ~1000 users."""

    def setUp(self):
        self.user = make_user('main')

    def _seed_conversations_and_group(self, tag, n_conversations):
        for i in range(n_conversations):
            other = make_user(f'{tag}peer{i}')
            conv, _ = Conversation.objects.get_or_create_between(self.user, other)
            Message.objects.create(conversation=conv, sender=other, content=f'hi {i}')
        group = Group.objects.create(name=f'Group {tag}')
        GroupMembership.objects.create(group=group, user=self.user)
        other = make_user(f'{tag}gsender')
        GroupMembership.objects.create(group=group, user=other)
        GroupMessage.objects.create(group=group, sender=other, content='hello group')

    def _count_queries(self, path):
        client = auth_client(self.user)
        with CaptureQueriesContext(connection) as ctx:
            resp = client.get(path)
        self.assertEqual(resp.status_code, 200)
        return len(ctx), resp

    def test_chats_query_count_is_constant(self):
        self._seed_conversations_and_group('a', 5)
        small_count, small_resp = self._count_queries('/api/community/chats/')
        self.assertEqual(len(small_resp.data['chats']), 6)  # 5 DMs + 1 group

        self._seed_conversations_and_group('b', 10)
        large_count, large_resp = self._count_queries('/api/community/chats/')
        self.assertEqual(len(large_resp.data['chats']), 17)  # 15 DMs + 2 groups

        self.assertEqual(
            small_count, large_count,
            f'/chats/ query count scales with rows ({small_count} -> {large_count})',
        )
        self.assertLessEqual(large_count, 8)

    def test_members_query_count_is_constant(self):
        for i in range(5):
            make_user(f'ma{i}')
        small_count, small_resp = self._count_queries('/api/community/members/')
        self.assertEqual(len(small_resp.data['results']), 6)  # 5 + self

        for i in range(10):
            make_user(f'mb{i}')
        large_count, large_resp = self._count_queries('/api/community/members/')
        self.assertEqual(len(large_resp.data['results']), 16)

        self.assertEqual(
            small_count, large_count,
            f'/members/ query count scales with rows ({small_count} -> {large_count})',
        )
        self.assertLessEqual(large_count, 5)


# --- Message reactions (DM + group) ---

from .models import ALLOWED_REACTIONS, MessageReaction  # noqa: E402

BEER = ALLOWED_REACTIONS[0]   # beer emoji
FIRE = ALLOWED_REACTIONS[1]   # fire emoji


class DmReactionTests(APITestCase):
    def setUp(self):
        self.alice = make_user('ralice')
        self.bob = make_user('rbob')
        self.conv, _ = Conversation.objects.get_or_create_between(self.alice, self.bob)
        self.msg = Message.objects.create(
            conversation=self.conv, sender=self.bob, content='proost',
        )
        self.client = auth_client(self.alice)
        self.url = (
            f'/api/community/conversations/{self.conv.id}'
            f'/messages/{self.msg.id}/react/'
        )

    def test_toggle_on_then_off(self):
        response = self.client.post(self.url, {'emoji': BEER}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['reacted'])
        self.assertEqual(response.data['reactions'], {BEER: 1})
        self.assertEqual(response.data['mine'], [BEER])

        response = self.client.post(self.url, {'emoji': BEER}, format='json')
        self.assertFalse(response.data['reacted'])
        # Toggle response is the reconciliation source: empty but present.
        self.assertEqual(response.data['reactions'], {})
        self.assertEqual(response.data['mine'], [])
        self.assertEqual(MessageReaction.objects.count(), 0)

    def test_multiple_distinct_emoji_per_user(self):
        self.client.post(self.url, {'emoji': BEER}, format='json')
        response = self.client.post(self.url, {'emoji': FIRE}, format='json')
        self.assertEqual(response.data['reactions'], {BEER: 1, FIRE: 1})
        self.assertEqual(sorted(response.data['mine']), sorted([BEER, FIRE]))

    def test_invalid_emoji_rejected(self):
        response = self.client.post(self.url, {'emoji': '🦅'}, format='json')
        self.assertEqual(response.status_code, 400)
        response = self.client.post(self.url, {}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_non_participant_cannot_react(self):
        charlie = make_user('rcharlie')
        response = auth_client(charlie).post(self.url, {'emoji': BEER}, format='json')
        self.assertEqual(response.status_code, 404)
        self.assertEqual(MessageReaction.objects.count(), 0)

    def test_messages_page_carries_reactions_and_omits_when_empty(self):
        other_msg = Message.objects.create(
            conversation=self.conv, sender=self.alice, content='santé',
        )
        self.client.post(self.url, {'emoji': BEER}, format='json')
        auth_client(self.bob).post(self.url, {'emoji': BEER}, format='json')

        response = self.client.get(
            f'/api/community/conversations/{self.conv.id}/messages/'
        )
        by_id = {m['id']: m for m in response.data['results']}
        self.assertEqual(by_id[self.msg.id]['reactions'], {BEER: 2})
        self.assertEqual(by_id[self.msg.id]['mine'], [BEER])
        self.assertNotIn('reactions', by_id[other_msg.id])
        self.assertNotIn('mine', by_id[other_msg.id])

    def test_messages_page_query_count_constant_in_reactions(self):
        """The reaction map is two grouped queries per page, never per-row."""
        msgs = [
            Message.objects.create(conversation=self.conv, sender=self.bob, content=f'm{i}')
            for i in range(5)
        ]
        url = f'/api/community/conversations/{self.conv.id}/messages/'

        MessageReaction.objects.create(dm_message=msgs[0], user=self.alice, emoji=BEER)
        with CaptureQueriesContext(connection) as small:
            self.client.get(url)

        for m in msgs:
            MessageReaction.objects.get_or_create(dm_message=m, user=self.alice, emoji=FIRE)
            MessageReaction.objects.get_or_create(dm_message=m, user=self.bob, emoji=BEER)
        with CaptureQueriesContext(connection) as large:
            self.client.get(url)

        self.assertEqual(
            len(small), len(large),
            f'messages query count scales with reactions ({len(small)} -> {len(large)})',
        )


class GroupReactionTests(APITestCase):
    def setUp(self):
        self.alice = make_user('galice')
        self.bob = make_user('gbob')
        self.group = Group.objects.create(name='Stouts', created_by=self.alice)
        GroupMembership.objects.create(group=self.group, user=self.alice)
        GroupMembership.objects.create(group=self.group, user=self.bob)
        self.msg = GroupMessage.objects.create(
            group=self.group, sender=self.bob, content='proost',
        )
        self.client = auth_client(self.alice)
        self.url = (
            f'/api/community/groups/{self.group.id}'
            f'/messages/{self.msg.id}/react/'
        )

    def test_toggle_works_for_member(self):
        response = self.client.post(self.url, {'emoji': BEER}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['reacted'])
        self.assertEqual(response.data['reactions'], {BEER: 1})

    def test_non_member_rejected(self):
        charlie = make_user('gcharlie')
        response = auth_client(charlie).post(self.url, {'emoji': BEER}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(MessageReaction.objects.count(), 0)

    def test_group_messages_page_carries_reactions(self):
        self.client.post(self.url, {'emoji': FIRE}, format='json')
        response = self.client.get(
            f'/api/community/groups/{self.group.id}/messages/'
        )
        by_id = {m['id']: m for m in response.data['results']}
        self.assertEqual(by_id[self.msg.id]['reactions'], {FIRE: 1})
        self.assertEqual(by_id[self.msg.id]['mine'], [FIRE])


# --- Unread count contract: {unread_count, dm_unread, group_unread} ---

class UnreadCountContractTests(APITestCase):
    def setUp(self):
        self.a = make_user('ucalice')
        self.b = make_user('ucbob')
        self.client = auth_client(self.a)

    def _unread(self):
        resp = self.client.get('/api/community/unread-count/')
        self.assertEqual(resp.status_code, 200)
        return resp.data

    def test_dm_only(self):
        conv, _ = Conversation.objects.get_or_create_between(self.a, self.b)
        Message.objects.create(conversation=conv, sender=self.b, content='hi')
        Message.objects.create(conversation=conv, sender=self.b, content='hi again')
        data = self._unread()
        self.assertEqual(data['dm_unread'], 2)
        self.assertEqual(data['group_unread'], 0)
        self.assertEqual(data['unread_count'], 2)

    def test_group_only(self):
        group = Group.objects.create(name='Hop Heads')
        GroupMembership.objects.create(group=group, user=self.a)
        GroupMembership.objects.create(group=group, user=self.b)
        # auto_now_add timestamps can collide on coarse clocks (Windows
        # ~1ms), so make join-before-message ordering explicit.
        GroupMembership.objects.update(joined_at=timezone.now() - timedelta(minutes=10))
        GroupMessage.objects.create(group=group, sender=self.b, content='m1')
        GroupMessage.objects.create(group=group, sender=self.b, content='m2')
        data = self._unread()
        self.assertEqual(data['dm_unread'], 0)
        self.assertEqual(data['group_unread'], 2)
        self.assertEqual(data['unread_count'], 2)

    def test_mixed_dm_and_group(self):
        conv, _ = Conversation.objects.get_or_create_between(self.a, self.b)
        Message.objects.create(conversation=conv, sender=self.b, content='hi')
        group = Group.objects.create(name='Sour Squad')
        GroupMembership.objects.create(group=group, user=self.a)
        GroupMembership.objects.create(group=group, user=self.b)
        GroupMembership.objects.update(joined_at=timezone.now() - timedelta(minutes=10))
        GroupMessage.objects.create(group=group, sender=self.b, content='m1')
        data = self._unread()
        self.assertEqual(data['dm_unread'], 1)
        self.assertEqual(data['group_unread'], 1)
        self.assertEqual(data['unread_count'], 2)

    def test_group_last_read_at_null_counts_all_since_joined(self):
        group = Group.objects.create(name='Never Read')
        membership = GroupMembership.objects.create(group=group, user=self.a)
        GroupMembership.objects.create(group=group, user=self.b)
        # a joined before the messages so both count as unread
        GroupMembership.objects.filter(id=membership.id).update(
            joined_at=timezone.now() - timedelta(minutes=10),
        )
        GroupMessage.objects.create(group=group, sender=self.b, content='m1')
        GroupMessage.objects.create(group=group, sender=self.b, content='m2')
        self.assertIsNone(GroupMembership.objects.get(id=membership.id).last_read_at)

        data = self._unread()
        self.assertEqual(data['group_unread'], 2)
        self.assertEqual(data['unread_count'], 2)

    def test_own_messages_excluded_from_both_counts(self):
        conv, _ = Conversation.objects.get_or_create_between(self.a, self.b)
        Message.objects.create(conversation=conv, sender=self.a, content='mine')
        group = Group.objects.create(name='Own Msgs')
        GroupMembership.objects.create(group=group, user=self.a)
        GroupMembership.objects.create(group=group, user=self.b)
        GroupMessage.objects.create(group=group, sender=self.a, content='mine too')

        data = self._unread()
        self.assertEqual(data['dm_unread'], 0)
        self.assertEqual(data['group_unread'], 0)
        self.assertEqual(data['unread_count'], 0)


# --- Rate limiting on community writes ---

from .views import (  # noqa: E402
    CommunityMessageRateThrottle, CommunityPostRateThrottle, CommunityReactRateThrottle,
)


class CommunityThrottleTests(APITestCase):
    """One test per scope. Real limits are 15/10/60 per minute; each test
    temporarily shrinks its throttle's `rate` so the test stays fast."""

    def setUp(self):
        cache.clear()
        self.user = make_user('throttle_user')
        self.other = make_user('throttle_other')
        self.client = auth_client(self.user)

    def tearDown(self):
        cache.clear()

    def test_message_scope_throttles_dm_send(self):
        conv, _ = Conversation.objects.get_or_create_between(self.user, self.other)
        url = f'/api/community/conversations/{conv.id}/messages/send/'
        with patch.object(CommunityMessageRateThrottle, 'rate', '2/min'):
            for i in range(2):
                resp = self.client.post(url, {'content': f'hi {i}'}, format='json')
                self.assertEqual(resp.status_code, 201)
            resp = self.client.post(url, {'content': 'one too many'}, format='json')
            self.assertEqual(resp.status_code, 429)
        self.assertEqual(Message.objects.count(), 2)

    def test_post_scope_throttles_post_create(self):
        url = '/api/community/posts/'
        with patch.object(CommunityPostRateThrottle, 'rate', '2/min'):
            for i in range(2):
                resp = self.client.post(
                    url, {'post_type': 'text', 'content': f'post {i}'}, format='json',
                )
                self.assertEqual(resp.status_code, 201)
            resp = self.client.post(
                url, {'post_type': 'text', 'content': 'one too many'}, format='json',
            )
            self.assertEqual(resp.status_code, 429)
        self.assertEqual(Post.objects.count(), 2)

    def test_react_scope_throttles_like_toggle(self):
        post = Post.objects.create(author=self.other, content='likeable')
        url = f'/api/community/posts/{post.id}/like/'
        with patch.object(CommunityReactRateThrottle, 'rate', '2/min'):
            for i in range(2):
                resp = self.client.post(url, format='json')
                self.assertEqual(resp.status_code, 200)
            resp = self.client.post(url, format='json')
            self.assertEqual(resp.status_code, 429)


# --- Comment length validation: over-limit content must 400, not truncate ---

class CommentLengthValidationTests(APITestCase):
    def setUp(self):
        self.author = make_user('cl_author')
        self.client = auth_client(self.author)
        self.post = Post.objects.create(author=self.author, content='base post')
        self.suggestion = Suggestion.objects.create(
            author=self.author, title='Idea', content='Please',
        )

    def test_post_comment_over_500_is_400(self):
        resp = self.client.post(
            f'/api/community/posts/{self.post.id}/comments/', {'content': 'z' * 501},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(PostComment.objects.count(), 0)

    def test_post_comment_at_500_is_accepted(self):
        resp = self.client.post(
            f'/api/community/posts/{self.post.id}/comments/', {'content': 'z' * 500},
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(PostComment.objects.get().content, 'z' * 500)

    def test_suggestion_comment_over_500_is_400(self):
        resp = self.client.post(
            f'/api/community/suggestions/{self.suggestion.id}/comments/', {'content': 'z' * 501},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(SuggestionComment.objects.count(), 0)

    def test_suggestion_comment_edit_over_500_is_400(self):
        comment = SuggestionComment.objects.create(
            suggestion=self.suggestion, author=self.author, content='original',
        )
        resp = self.client.patch(
            f'/api/community/suggestions/comments/{comment.id}/', {'content': 'z' * 501},
        )
        self.assertEqual(resp.status_code, 400)
        comment.refresh_from_db()
        self.assertEqual(comment.content, 'original')


# --- Reaction toggle race: IntegrityError fallback inside transaction.atomic ---

class ReactionToggleRaceTests(APITestCase):
    """toggle_reaction wraps get_or_create+delete in one atomic block; the
    IntegrityError fallback (another request's identical toggle won the
    race) must still resolve cleanly inside that block."""

    def setUp(self):
        self.alice = make_user('race_alice')
        self.bob = make_user('race_bob')
        self.conv, _ = Conversation.objects.get_or_create_between(self.alice, self.bob)
        self.msg = Message.objects.create(conversation=self.conv, sender=self.bob, content='hi')

    def test_integrity_error_fallback_still_resolves_inside_atomic(self):
        from .reactions import toggle_reaction

        real_get_or_create = MessageReaction.objects.get_or_create
        call_count = {'n': 0}

        def flaky_get_or_create(**kwargs):
            call_count['n'] += 1
            if call_count['n'] == 1:
                # Simulate a concurrent identical toggle winning the race:
                # the row gets created underneath us, then we "discover"
                # the collision via IntegrityError.
                real_get_or_create(**kwargs)
                raise IntegrityError('duplicate')
            return real_get_or_create(**kwargs)

        with patch.object(MessageReaction.objects, 'get_or_create', side_effect=flaky_get_or_create):
            reacted, reactions, mine = toggle_reaction('dm_message', self.msg, self.alice, BEER)

        # Fallback path always reports created=False (toggle semantics: this
        # call observes a reaction that already exists, so it removes it).
        self.assertFalse(reacted)
        self.assertEqual(reactions, {})
        self.assertEqual(mine, [])
        self.assertEqual(MessageReaction.objects.count(), 0)


# --- Deactivated (is_active=False) authors must disappear from content ---

class DeactivatedAuthorVisibilityTests(APITestCase):
    """Content authored by an is_active=False user must disappear from the
    feed, comment lists (incl. nested replies), suggestions, suggestion
    comments, the member directory and member detail. Must NOT change
    CommunityProfile.is_visible semantics or touch DM/group chat history."""

    def setUp(self):
        self.viewer = make_user('dv_viewer')
        self.inactive = make_user('dv_inactive')
        self.active = make_user('dv_active')
        self.client = auth_client(self.viewer)

    def test_feed_excludes_inactive_author_posts(self):
        Post.objects.create(author=self.inactive, content='from inactive')
        Post.objects.create(author=self.active, content='from active')
        deactivate(self.inactive)

        resp = self.client.get('/api/community/feed/')
        self.assertEqual(resp.status_code, 200)
        contents = [p['content'] for p in resp.data['results']]
        self.assertIn('from active', contents)
        self.assertNotIn('from inactive', contents)

    def test_post_comments_exclude_inactive_author_top_level_and_replies(self):
        post = Post.objects.create(author=self.active, content='a post')
        top = PostComment.objects.create(
            post=post, author=self.inactive, content='top from inactive',
        )
        PostComment.objects.create(
            post=post, author=self.active, content='reply from active', parent=top,
        )
        visible_top = PostComment.objects.create(
            post=post, author=self.active, content='visible top',
        )
        PostComment.objects.create(
            post=post, author=self.inactive, content='reply from inactive', parent=visible_top,
        )
        deactivate(self.inactive)

        resp = self.client.get(f'/api/community/posts/{post.id}/comments/')
        self.assertEqual(resp.status_code, 200)
        top_contents = [c['content'] for c in resp.data['comments']]
        self.assertNotIn('top from inactive', top_contents)
        self.assertIn('visible top', top_contents)

        visible_entry = next(c for c in resp.data['comments'] if c['content'] == 'visible top')
        reply_contents = [r['content'] for r in visible_entry['replies']]
        self.assertNotIn('reply from inactive', reply_contents)

    def test_suggestions_list_excludes_inactive_author(self):
        Suggestion.objects.create(author=self.inactive, title='Hidden', content='x')
        Suggestion.objects.create(author=self.active, title='Shown', content='y')
        deactivate(self.inactive)

        resp = self.client.get('/api/community/suggestions/')
        titles = [s['title'] for s in resp.data['results']]
        self.assertIn('Shown', titles)
        self.assertNotIn('Hidden', titles)

    def test_suggestion_detail_404_for_inactive_author(self):
        suggestion = Suggestion.objects.create(author=self.inactive, title='Hidden', content='x')
        deactivate(self.inactive)

        resp = self.client.get(f'/api/community/suggestions/{suggestion.id}/detail/')
        self.assertEqual(resp.status_code, 404)

    def test_suggestion_comments_exclude_inactive_author(self):
        suggestion = Suggestion.objects.create(author=self.active, title='T', content='x')
        SuggestionComment.objects.create(
            suggestion=suggestion, author=self.inactive, content='hidden',
        )
        SuggestionComment.objects.create(
            suggestion=suggestion, author=self.active, content='shown',
        )
        deactivate(self.inactive)

        resp = self.client.get(f'/api/community/suggestions/{suggestion.id}/comments/')
        contents = [c['content'] for c in resp.data['comments']]
        self.assertIn('shown', contents)
        self.assertNotIn('hidden', contents)

    def test_members_list_excludes_inactive_user(self):
        deactivate(self.inactive)
        resp = self.client.get('/api/community/members/')
        ids = [m['user_id'] for m in resp.data['results']]
        self.assertNotIn(self.inactive.id, ids)
        self.assertIn(self.active.id, ids)

    def test_member_detail_404_for_inactive_user(self):
        deactivate(self.inactive)
        resp = self.client.get(f'/api/community/members/{self.inactive.id}/')
        self.assertEqual(resp.status_code, 404)

    def test_is_visible_semantics_unchanged(self):
        """A merely is_visible=False (but still active) member stays hidden
        for the usual reason — this feature must not touch that path."""
        hidden_but_active = make_user('dv_hidden', visible=False)
        resp = self.client.get(f'/api/community/members/{hidden_but_active.id}/')
        self.assertEqual(resp.status_code, 404)
        self.assertTrue(User.objects.get(id=hidden_but_active.id).is_active)


# --- 404 before 403 on group endpoints (nonexistent id must not leak via 403) ---

class GroupNotFoundBeforeForbiddenTests(APITestCase):
    def setUp(self):
        self.outsider = make_user('gn_outsider')
        self.client = auth_client(self.outsider)
        self.missing_id = 999999

    def test_messages_list_404_for_nonexistent_group(self):
        resp = self.client.get(f'/api/community/groups/{self.missing_id}/messages/')
        self.assertEqual(resp.status_code, 404)

    def test_send_message_404_for_nonexistent_group(self):
        resp = self.client.post(
            f'/api/community/groups/{self.missing_id}/messages/send/', {'content': 'hi'},
        )
        self.assertEqual(resp.status_code, 404)

    def test_messages_list_still_403_for_existing_group_non_member(self):
        group = Group.objects.create(name='Exists But Private')
        resp = self.client.get(f'/api/community/groups/{group.id}/messages/')
        self.assertEqual(resp.status_code, 403)

    def test_send_message_still_403_for_existing_group_non_member(self):
        group = Group.objects.create(name='Exists But Private 2')
        resp = self.client.post(
            f'/api/community/groups/{group.id}/messages/send/', {'content': 'hi'},
        )
        self.assertEqual(resp.status_code, 403)


# --- DM push notifications ---
#
# Owner decision: DM pushes ONLY (no group messages, feed posts, comments or
# forum/suggestion activity). Uses the shared notifications outbox - these
# tests exercise the real `send_notification` path (webpush mocked, same
# idiom as notifications/tests.py) rather than mocking it away, so a broken
# wiring between community and notifications would actually fail.

from notifications.models import (  # noqa: E402
    NotificationDelivery, NotificationPreference, PushSubscription,
)
from community.views import _dm_message_preview, _notify_dm_recipient  # noqa: E402

DM_VAPID_SETTINGS = dict(
    VAPID_PUBLIC_KEY='test-public-key',
    VAPID_PRIVATE_KEY='test-private-key',
    VAPID_SUBJECT='mailto:test@houseofbeers.nl',
)


def make_push_subscription(user, n=1):
    return PushSubscription.objects.create(
        user=user,
        endpoint=f'https://push.example.com/sub/{user.id}/{n}',
        p256dh=f'p256dh-key-{n}',
        auth=f'auth-key-{n}',
    )


@override_settings(**DM_VAPID_SETTINGS)
class DmPushNotificationTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.alice = make_user('dmpush_alice')
        self.bob = make_user('dmpush_bob')
        self.conv, _ = Conversation.objects.get_or_create_between(self.alice, self.bob)
        self.client = auth_client(self.alice)

    def tearDown(self):
        cache.clear()

    def _send(self, content='hey bob'):
        return self.client.post(
            f'/api/community/conversations/{self.conv.id}/messages/send/',
            {'content': content}, format='json',
        )

    @patch('notifications.services.webpush')
    def test_send_creates_one_delivery_for_the_recipient(self, mock_webpush):
        make_push_subscription(self.bob)

        resp = self._send('hey bob')
        self.assertEqual(resp.status_code, 201)
        message_id = resp.data['id']

        deliveries = NotificationDelivery.objects.filter(kind='community')
        self.assertEqual(deliveries.count(), 1)
        delivery = deliveries.first()
        self.assertEqual(delivery.user_id, self.bob.id)
        self.assertEqual(delivery.dedupe_key, f'dm-message:{message_id}')
        self.assertEqual(delivery.data.get('tag'), f'dm-conversation:{self.conv.id}')
        self.assertEqual(delivery.title, 'Dmpush_alice')
        self.assertEqual(delivery.body, 'hey bob')
        self.assertEqual(delivery.push_status, 'sent')

    @patch('notifications.services.webpush')
    def test_sender_never_gets_a_delivery(self, mock_webpush):
        make_push_subscription(self.alice)
        make_push_subscription(self.bob)

        self._send('hey bob')

        self.assertFalse(
            NotificationDelivery.objects.filter(kind='community', user=self.alice).exists()
        )

    @patch('notifications.services.webpush')
    def test_recipient_community_opt_out_blocks_push(self, mock_webpush):
        make_push_subscription(self.bob)
        pref = NotificationPreference.for_user(self.bob)
        pref.community = False
        pref.save(update_fields=['community'])

        self._send('hey bob')

        mock_webpush.assert_not_called()
        delivery = NotificationDelivery.objects.get(kind='community')
        self.assertEqual(delivery.push_status, 'skipped')

    @patch('notifications.services.webpush')
    def test_recipient_push_disabled_blocks_push(self, mock_webpush):
        make_push_subscription(self.bob)
        pref = NotificationPreference.for_user(self.bob)
        pref.push_enabled = False
        pref.save(update_fields=['push_enabled'])

        self._send('hey bob')

        mock_webpush.assert_not_called()

    @patch('notifications.services.webpush')
    def test_community_kind_never_emails_even_with_email_enabled_and_no_push(self, mock_webpush):
        from django.core import mail
        pref = NotificationPreference.for_user(self.bob)
        pref.email_enabled = True
        pref.save(update_fields=['email_enabled'])
        mail.outbox = []
        # No subscription for bob, so push cannot land - the hard "never
        # email a DM" rule must still hold even though email is on and push
        # failed (which would trigger the fallback for every other kind).

        self._send('hey bob')

        delivery = NotificationDelivery.objects.get(kind='community')
        self.assertEqual(delivery.push_status, 'skipped')
        self.assertEqual(delivery.email_status, 'skipped')
        self.assertEqual(len(mail.outbox), 0)

    @patch('notifications.services.webpush')
    def test_duplicate_dedupe_key_blocks_a_second_push(self, mock_webpush):
        make_push_subscription(self.bob)
        message = Message.objects.create(conversation=self.conv, sender=self.alice, content='once')

        _notify_dm_recipient(self.conv, message)
        _notify_dm_recipient(self.conv, message)

        self.assertEqual(
            NotificationDelivery.objects.filter(dedupe_key=f'dm-message:{message.id}').count(), 1,
        )
        self.assertEqual(mock_webpush.call_count, 1)

    @patch('notifications.services.webpush')
    def test_inactive_recipient_gets_no_delivery_and_send_still_succeeds(self, mock_webpush):
        deactivate(self.bob)

        resp = self._send('hey bob')

        self.assertEqual(resp.status_code, 201)
        self.assertFalse(NotificationDelivery.objects.filter(kind='community').exists())

    @patch('notifications.services.webpush')
    def test_tag_is_per_conversation_not_per_message(self, mock_webpush):
        make_push_subscription(self.bob)

        self._send('first')
        self._send('second')

        tags = set(
            NotificationDelivery.objects.filter(kind='community')
            .values_list('data__tag', flat=True)
        )
        self.assertEqual(tags, {f'dm-conversation:{self.conv.id}'})


class DmMessagePreviewTests(APITestCase):
    """Pure unit tests for the push body text helper - no notification send."""

    def setUp(self):
        self.alice = make_user('preview_alice')
        self.bob = make_user('preview_bob')
        self.conv, _ = Conversation.objects.get_or_create_between(self.alice, self.bob)

    def test_short_content_is_used_verbatim(self):
        message = Message.objects.create(
            conversation=self.conv, sender=self.alice, content='hoi, hoe gaat het?',
        )
        self.assertEqual(_dm_message_preview(message), 'hoi, hoe gaat het?')

    def test_long_content_truncates_on_a_word_boundary(self):
        content = ' '.join(['woord'] * 30)  # well over 120 chars
        message = Message.objects.create(conversation=self.conv, sender=self.alice, content=content)

        preview = _dm_message_preview(message)

        self.assertLessEqual(len(preview), 124)
        self.assertTrue(preview.endswith('...'))
        self.assertNotIn(' ...', preview)  # no dangling space before the ellipsis

    def test_beer_share_without_content_gets_a_fallback(self):
        message = Message.objects.create(
            conversation=self.conv, sender=self.alice, content='', beer_id='123',
        )
        self.assertEqual(_dm_message_preview(message), 'heeft een bier gedeeld')

    def test_blank_content_without_a_beer_gets_a_generic_fallback(self):
        message = Message.objects.create(
            conversation=self.conv, sender=self.alice, content='   ',
        )
        self.assertEqual(_dm_message_preview(message), 'heeft je een bericht gestuurd')


class GroupMemberCountTests(APITestCase):
    """member_count must reflect ALL memberships of the group, not just the
    requesting user's own row. Regression: GroupsListView used to filter
    `memberships__user=request.user` on the SAME queryset that annotates
    `member_count_annotated=Count('memberships')`; Django reused that join
    for the Count, so every group reported member_count == 1 regardless of
    its real membership. AvailableGroupsListView, GroupDetailView and
    UnifiedChatsView never had that bug (no multi-valued pre-filter on the
    same relation) — all four must agree on the real count of 3."""

    def setUp(self):
        self.a = make_user('cnt_alice')
        self.b = make_user('cnt_bob')
        self.c = make_user('cnt_carol')
        self.group = Group.objects.create(name='Barrel Aged Society')
        for user in (self.a, self.b, self.c):
            GroupMembership.objects.create(group=self.group, user=user)
        self.client = auth_client(self.a)

    def test_groups_list_member_count(self):
        resp = self.client.get('/api/community/groups/')
        self.assertEqual(resp.status_code, 200)
        group_data = next(g for g in resp.data['groups'] if g['id'] == self.group.id)
        self.assertEqual(group_data['member_count'], 3)

    def test_available_groups_list_member_count(self):
        resp = self.client.get('/api/community/groups/available/')
        self.assertEqual(resp.status_code, 200)
        group_data = next(g for g in resp.data['groups'] if g['id'] == self.group.id)
        self.assertEqual(group_data['member_count'], 3)

    def test_group_detail_member_count(self):
        resp = self.client.get(f'/api/community/groups/{self.group.id}/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['member_count'], 3)

    def test_unified_chats_member_count(self):
        resp = self.client.get('/api/community/chats/')
        self.assertEqual(resp.status_code, 200)
        chat = next(
            c for c in resp.data['chats']
            if c['type'] == 'group' and c['id'] == self.group.id
        )
        self.assertEqual(chat['member_count'], 3)


class GroupMessageSenderIdTests(APITestCase):
    """The mobile app needs sender_id on group messages to start a DM with
    the sender from a group chat bubble."""

    def setUp(self):
        self.a = make_user('sid_alice')
        self.b = make_user('sid_bob')
        self.group = Group.objects.create(name='Sender Id Society')
        GroupMembership.objects.create(group=self.group, user=self.a)
        GroupMembership.objects.create(group=self.group, user=self.b)
        self.msg = GroupMessage.objects.create(
            group=self.group, sender=self.b, content='hallo',
        )

    def test_group_messages_list_exposes_sender_id(self):
        resp = auth_client(self.a).get(f'/api/community/groups/{self.group.id}/messages/')
        self.assertEqual(resp.status_code, 200)
        by_id = {m['id']: m for m in resp.data['results']}
        self.assertEqual(by_id[self.msg.id]['sender_id'], self.b.id)


class SearchParamTests(APITestCase):
    """?search= narrows results via content__icontains (and, for feed/
    suggestions, a couple of extra fields); absent/empty param is a no-op."""

    def setUp(self):
        self.a = make_user('search_alice')
        self.b = make_user('search_bob')

    # --- DM messages ---

    def test_dm_messages_search_narrows(self):
        conv, _ = Conversation.objects.get_or_create_between(self.a, self.b)
        Message.objects.create(conversation=conv, sender=self.a, content='hoppy IPA talk')
        Message.objects.create(conversation=conv, sender=self.a, content='random chatter')

        resp = auth_client(self.a).get(
            f'/api/community/conversations/{conv.id}/messages/?search=IPA'
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['results']), 1)
        self.assertIn('IPA', resp.data['results'][0]['content'])

    def test_dm_messages_no_search_returns_everything(self):
        conv, _ = Conversation.objects.get_or_create_between(self.a, self.b)
        Message.objects.create(conversation=conv, sender=self.a, content='one')
        Message.objects.create(conversation=conv, sender=self.a, content='two')

        resp = auth_client(self.a).get(f'/api/community/conversations/{conv.id}/messages/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['results']), 2)

    def test_dm_messages_search_non_participant_still_404(self):
        conv, _ = Conversation.objects.get_or_create_between(self.a, self.b)
        Message.objects.create(conversation=conv, sender=self.a, content='hoppy IPA talk')
        outsider = make_user('search_carol')

        resp = auth_client(outsider).get(
            f'/api/community/conversations/{conv.id}/messages/?search=IPA'
        )
        self.assertEqual(resp.status_code, 404)

    # --- Group messages ---

    def test_group_messages_search_narrows(self):
        group = Group.objects.create(name='Search Society')
        GroupMembership.objects.create(group=group, user=self.a)
        GroupMessage.objects.create(group=group, sender=self.a, content='stout szn')
        GroupMessage.objects.create(group=group, sender=self.a, content='random chatter')

        resp = auth_client(self.a).get(
            f'/api/community/groups/{group.id}/messages/?search=stout'
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['results']), 1)
        self.assertIn('stout', resp.data['results'][0]['content'])

    def test_group_messages_no_search_returns_everything(self):
        group = Group.objects.create(name='Search Society 2')
        GroupMembership.objects.create(group=group, user=self.a)
        GroupMessage.objects.create(group=group, sender=self.a, content='one')
        GroupMessage.objects.create(group=group, sender=self.a, content='two')

        resp = auth_client(self.a).get(f'/api/community/groups/{group.id}/messages/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['results']), 2)

    def test_group_messages_search_non_member_still_403(self):
        group = Group.objects.create(name='Search Society 3')
        GroupMembership.objects.create(group=group, user=self.a)
        GroupMessage.objects.create(group=group, sender=self.a, content='stout szn')
        outsider = make_user('search_dave')

        resp = auth_client(outsider).get(
            f'/api/community/groups/{group.id}/messages/?search=stout'
        )
        self.assertEqual(resp.status_code, 403)

    def test_group_messages_search_nonexistent_group_still_404(self):
        resp = auth_client(self.a).get('/api/community/groups/999999/messages/?search=stout')
        self.assertEqual(resp.status_code, 404)

    # --- Feed ---

    def test_feed_search_narrows_by_content(self):
        Post.objects.create(author=self.a, content='tasting notes on a hoppy IPA')
        Post.objects.create(author=self.a, content='just checking in')

        resp = auth_client(self.a).get('/api/community/feed/?search=IPA')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['results']), 1)

    def test_feed_search_narrows_by_beer_title(self):
        Post.objects.create(
            author=self.a, content='great one', beer_title='Westvleteren 12',
        )
        Post.objects.create(author=self.a, content='another post', beer_title='Pilsner Urquell')

        resp = auth_client(self.a).get('/api/community/feed/?search=Westvleteren')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['results']), 1)
        self.assertEqual(resp.data['results'][0]['beer_title'], 'Westvleteren 12')

    def test_feed_no_search_returns_everything(self):
        Post.objects.create(author=self.a, content='one')
        Post.objects.create(author=self.a, content='two')

        resp = auth_client(self.a).get('/api/community/feed/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['results']), 2)

    # --- Suggestions ---

    def test_suggestions_search_narrows_by_title(self):
        Suggestion.objects.create(author=self.a, title='More sour beers please', content='x')
        Suggestion.objects.create(author=self.a, title='Unrelated idea', content='y')

        resp = auth_client(self.a).get('/api/community/suggestions/?search=sour')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['results']), 1)

    def test_suggestions_search_narrows_by_content(self):
        Suggestion.objects.create(author=self.a, title='Idea one', content='bring back barrel aged stouts')
        Suggestion.objects.create(author=self.a, title='Idea two', content='something else entirely')

        resp = auth_client(self.a).get('/api/community/suggestions/?search=barrel')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['results']), 1)

    def test_suggestions_no_search_returns_everything(self):
        Suggestion.objects.create(author=self.a, title='Idea one', content='x')
        Suggestion.objects.create(author=self.a, title='Idea two', content='y')

        resp = auth_client(self.a).get('/api/community/suggestions/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['results']), 2)
