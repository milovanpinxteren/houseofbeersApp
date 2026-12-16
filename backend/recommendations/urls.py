from django.urls import path
from . import views, views_swipe, views_guest

urlpatterns = [
    # Recommendations
    path('', views.RecommendationsView.as_view(), name='recommendations'),
    path('status/<str:task_id>/', views.RecommendationStatusView.as_view(), name='recommendation-status'),
    path('profile/', views.TasteProfileView.as_view(), name='taste-profile'),
    path('styles/', views.StylesListView.as_view(), name='styles'),
    path('random-beer/', views.RandomBeerView.as_view(), name='random-beer'),
    path('new-arrivals/', views.NewArrivalsView.as_view(), name='new-arrivals'),
    path('app-shop/', views.AppShopView.as_view(), name='app-shop'),

    # Personalized sixpack
    path('sixpack/', views.SixpackView.as_view(), name='sixpack'),
    path('sixpack/checkout/', views.SixpackCheckoutView.as_view(), name='sixpack-checkout'),

    # Untappd linking
    path('untappd/', views.UntappdProfileView.as_view(), name='untappd-profile'),

    # Favorites
    path('favorites/', views.FavoritesListView.as_view(), name='favorites-list'),
    path('favorites/<int:favorite_id>/', views.FavoriteDetailView.as_view(), name='favorite-detail'),
    path('favorites/cart/', views.FavoritesCartLinkView.as_view(), name='favorites-cart'),
    path('favorites/cart/selected/', views.FavoritesSelectedCartLinkView.as_view(), name='favorites-cart-selected'),

    # Bierhoppen (daily beer swipe deck). `swipe/liked/cart/` must stay above
    # the <product_id> route, otherwise "cart" is read as a product id.
    path('swipe/deck/', views_swipe.SwipeDeckView.as_view(), name='swipe-deck'),
    path('swipe/', views_swipe.SwipeView.as_view(), name='swipe'),
    path('swipe/liked/', views_swipe.SwipeLikedView.as_view(), name='swipe-liked'),
    path('swipe/liked/cart/', views_swipe.SwipeLikedCartView.as_view(), name='swipe-liked-cart'),
    path('swipe/liked/<str:product_id>/', views_swipe.SwipeLikedDetailView.as_view(), name='swipe-liked-detail'),
    path('swipe/gift/respond/', views_swipe.SwipeGiftRespondView.as_view(), name='swipe-gift-respond'),

    # Bierhoppen public guest funnel (anonymous — no auth, except claim).
    path('guest/start/', views_guest.GuestStartView.as_view(), name='guest-start'),
    path('guest/swipe/', views_guest.GuestSwipeView.as_view(), name='guest-swipe'),
    path('guest/more/', views_guest.GuestMoreView.as_view(), name='guest-more'),
    path('guest/pack/', views_guest.GuestPackView.as_view(), name='guest-pack'),
    path('guest/cart-open/', views_guest.GuestCartOpenView.as_view(), name='guest-cart-open'),
    path('guest/claim/', views_guest.GuestClaimView.as_view(), name='guest-claim'),
]
