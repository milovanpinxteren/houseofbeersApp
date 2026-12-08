from django.urls import path

from . import service_api

urlpatterns = [
    path('upsert/', service_api.broadcast_upsert_view,
         name='service_broadcast_upsert'),
    path('cancel/', service_api.broadcast_cancel_view,
         name='service_broadcast_cancel'),
]
