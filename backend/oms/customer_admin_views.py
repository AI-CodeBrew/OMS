"""Super admin's Customers page (see oms.customers). Mounted under
/api/core/admin/customers/ so the admin checks (IP allowlist, Admin Team
page "customers") cover it, same as the other admin views."""

from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from core.permissions import IsSuperAdmin

from . import customers as service


def _int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@api_view(["GET"])
@permission_classes([IsSuperAdmin])
def customers(request):
    """?q= (phone, name or email) &ratio=low|mid|good|new &store=<id>
    &min_orders= &ordering=[-]orders|delivered|returned|cancelled|ratio|stores|last_order
    &page= &page_size= - plus the page's summary numbers."""
    p = request.query_params
    data = service.list_customers(
        q=p.get("q", ""),
        ratio=p.get("ratio", ""),
        store=p.get("store", ""),
        min_orders=_int(p.get("min_orders")),
        ordering=p.get("ordering", ""),
        page=_int(p.get("page"), 1),
        page_size=_int(p.get("page_size"), 50),
    )
    return Response({"success": True, **data, "summary": service.summary()})


@api_view(["GET"])
@permission_classes([IsSuperAdmin])
def customer_detail(request, phone):
    key = service.phone_key(phone)
    if not key:
        return Response({"success": False, "error": "Not a phone number OMS can read."}, status=400)
    data = service.customer_detail(key)
    if data is None:
        return Response({"success": False, "error": "No orders with this phone number."}, status=404)
    return Response({"success": True, **data})
