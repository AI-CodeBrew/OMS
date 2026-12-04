"""Included from core/urls.py under admin/customers/ - see customer_admin_views."""

from django.urls import path

from . import customer_admin_views

urlpatterns = [
    path("", customer_admin_views.customers, name="admin-customers"),
    path("<str:phone>/", customer_admin_views.customer_detail, name="admin-customer-detail"),
]
