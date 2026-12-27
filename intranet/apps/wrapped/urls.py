from django.urls import path

from . import views

urlpatterns = [
    path("", views.wrapped_view, name="wrapped"),
    path("/debug", views.wrapped_debug_view, name="wrapped_debug"),
]
