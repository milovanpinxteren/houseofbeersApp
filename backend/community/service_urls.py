from django.urls import path

from . import service_api

urlpatterns = [
    path('groups/', service_api.groups_list_view, name='service_groups_list'),
    path(
        'groups/<int:group_id>/messages/', service_api.group_messages_view,
        name='service_group_messages',
    ),
    path(
        'groups/<int:group_id>/announce/', service_api.announce_group_view,
        name='service_group_announce',
    ),
]
