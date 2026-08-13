"""URL Configuration."""
from django.urls import include, path

urlpatterns = [
    path("v1/model-metrics/", include("model_metrics.urls")),
]