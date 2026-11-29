"""
Assessments URL Patterns.
"""
from django.urls import path
from assessments import views

urlpatterns = [
    path("record/", views.record_view, name="assessment_record"),
    path("<int:pk>/result/", views.result_view, name="assessment_result"),
    path("<int:pk>/detail/", views.detail_view, name="assessment_detail"),
    path("<int:pk>/delete/", views.delete_assessment_view, name="assessment_delete"),
    path("history/", views.history_view, name="assessment_history"),
    path("api/health/", views.api_system_health, name="api_system_health"),
    path("api/esp32/sentence/", views.api_esp32_sentence, name="api_esp32_sentence"),
    path("api/hardware/button/", views.api_hardware_button, name="api_hardware_button"),
    path("api/hardware/events/", views.api_hardware_events, name="api_hardware_events"),
    path("api/hardware/led/", views.api_hardware_led, name="api_hardware_led"),
    path("api/hardware/bridge/", views.api_hardware_bridge, name="api_hardware_bridge"),
]
