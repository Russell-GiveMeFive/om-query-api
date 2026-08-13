"""model_metrics URL —— 单一端点 POST /v1/model-metrics/query。"""
from django.urls import path

from .views import QueryMetricsView

urlpatterns = [
    path("query", QueryMetricsView.as_view(), name="model-metrics-query"),
]