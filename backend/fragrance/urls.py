from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import (
    BetaAcceptView,
    BetaSignupView,
    BillingChangePlanView,
    BillingCheckoutView,
    BillingPortalView,
    BillingSessionView,
    BillingSubscriptionView,
    ExportCollectionView,
    FragranceConfigView,
    FragranceEvaluationViewSet,
    FragranceViewSet,
    ImportCollectionView,
    PreferenceProfileHistoryView,
    PreferenceProfileView,
    ReceiptEmailPendingView,
    ReceiptEmailResendView,
    ReceiptEmailView,
    RecipientChangeView,
    RecipientPendingView,
    RecipientResendView,
    RecommendationConfirmView,
    GlobalSearchView,
    RecommendationListView,
    RecommendationRateView,
    RecommendationRunViewSet,
    stripe_webhook,
)

router = DefaultRouter()
router.register('collection', FragranceViewSet, basename='fragrance')
router.register('runs', RecommendationRunViewSet, basename='run')
router.register('evaluations', FragranceEvaluationViewSet, basename='evaluation')

urlpatterns = router.urls + [
    path('beta/signup/', BetaSignupView.as_view(), name='beta-signup'),
    path('beta/accept/', BetaAcceptView.as_view(), name='beta-accept'),
    path('export/', ExportCollectionView.as_view(), name='export-collection'),
    path('import/', ImportCollectionView.as_view(), name='import-collection'),
    path('config/', FragranceConfigView.as_view(), name='fragrance-config'),
    path('config/recipient/', RecipientChangeView.as_view(), name='recipient-change'),
    path('config/recipient/resend/', RecipientResendView.as_view(), name='recipient-resend'),
    path('config/recipient/pending/', RecipientPendingView.as_view(), name='recipient-pending'),
    path('profile/', PreferenceProfileView.as_view(), name='preference-profile'),
    path('profile/history/', PreferenceProfileHistoryView.as_view(), name='preference-profile-history'),
    path('search/', GlobalSearchView.as_view(), name='global-search'),
    path('recommendations/', RecommendationListView.as_view(), name='recommendations'),
    path('recommendations/confirm/', RecommendationConfirmView.as_view(), name='recommendation-confirm'),
    path('recommendations/<int:pk>/rate/', RecommendationRateView.as_view(), name='recommendation-rate'),
    path('billing/checkout/', BillingCheckoutView.as_view(), name='billing-checkout'),
    path('billing/portal/', BillingPortalView.as_view(), name='billing-portal'),
    path('billing/change-plan/', BillingChangePlanView.as_view(), name='billing-change-plan'),
    path('billing/subscription/', BillingSubscriptionView.as_view(), name='billing-subscription'),
    path('billing/session/<str:session_id>/', BillingSessionView.as_view(), name='billing-session'),
    # Both spellings route to the same view: CommonMiddleware + APPEND_SLASH
    # would otherwise 301 a slashless POST, and Stripe treats a redirect
    # response to a webhook delivery as a failure.
    path('billing/receipt-email/', ReceiptEmailView.as_view(), name='receipt-email'),
    path('billing/receipt-email/resend/', ReceiptEmailResendView.as_view(), name='receipt-email-resend'),
    path('billing/receipt-email/pending/', ReceiptEmailPendingView.as_view(), name='receipt-email-pending'),
    path('billing/webhook/stripe/', stripe_webhook, name='stripe-webhook'),
    path('billing/webhook/stripe', stripe_webhook, name='stripe-webhook-noslash'),
]
