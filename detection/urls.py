from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .analytics import AnalyticsSummaryView
from .views import ImageSubmissionViewSet

router = DefaultRouter()
router.register(r"submissions", ImageSubmissionViewSet, basename="submission")

urlpatterns = [
    path("analytics/summary/", AnalyticsSummaryView.as_view(), name="analytics-summary"),
    path("", include(router.urls)),
]
