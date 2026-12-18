"""A store's Receivings page - OMS, below Critical Orders (user,
2026-11-18): photos of a courier's load sheet handed back at pickup, of
returned parcels, or of new inventory, picked from the phone's gallery and
kept in Bunny next to the print batches (oms.storage).

Each receiving belongs to the store it was added in. An organization with
several stores (core.org_group) sees all of its stores' receivings on every
store's page, with the store's name; the store admin gives staff the page
through their role ("Receivings").

The Dispatch Hub has the page too (user, 2026-12-09 - orders are
dispatched from there): it lists the Hub's own receivings and every Hub
store's, each with its store's name. One added in the Hub is the Hub's own
(kept on FynkTech's hidden platform org, core.platform_service - no store
sees it) unless a store is picked, which puts it on that store's page too.
Super admin staff get it as "Dispatch Hub · Receivings" (core.admin_pages).

    GET    /api/oms/receivings/                  latest receivings (+ ?kind=, Hub: ?store=hub|<id>) and the courier list
    POST   /api/oms/receivings/                  multipart: kind, courier, received_on, note, images (Hub: store)
    DELETE /api/oms/receivings/<id>/             a receiving and its pictures
    GET    /api/oms/receivings/images/<id>/      one picture (the zone is private - no public URL)
"""

import datetime
import logging
import os
import uuid
from concurrent.futures import ThreadPoolExecutor

from django.db import transaction
from django.db.models import Prefetch
from django.http import HttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from core import org_group
from core.models import Organization
from core.permissions import RequireModule
from core.platform_service import get_platform_organization, platform_organization_id
from core.scoping import is_hub_request

from .models import Receiving, ReceivingImage
from .storage import release_db_connection

logger = logging.getLogger(__name__)

MAX_IMAGES = 20
MAX_IMAGE_BYTES = 15 * 1024 * 1024
# Pictures sent to Bunny at the same time (create).
UPLOAD_WORKERS = 4
LIST_LIMIT = 50
KINDS = {key for key, _label in Receiving.KIND_CHOICES}
# Load sheets and returns come from a courier; inventory may come from a
# supplier, so its courier is optional.
COURIER_REQUIRED = {Receiving.KIND_LOADSHEET, Receiving.KIND_RETURN}
# The only couriers a receiving can be from (user, 2026-12-16: "we use 3
# just barqraftar, leopards and postEx just keep these three remove all
# others") - spelled as OMS's own courier integrations name them. Older
# receivings from another courier still show it.
RECEIVING_COURIERS = ("BarqRaftar", "Leopards", "PostEx")
# Any picture type (user, 2026-11-23: "jpeg, jpg, webp, png or whatever") -
# a file the browser calls image/*, or one of these by name when it can't
# tell (iPhone HEIC on Windows comes as application/octet-stream).
IMAGE_TYPES = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".jfif": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp", ".tif": "image/tiff",
    ".tiff": "image/tiff", ".avif": "image/avif", ".heic": "image/heic", ".heif": "image/heif",
}
IMAGE_EXTENSIONS = set(IMAGE_TYPES)
# SVG is a picture that can carry script - opened from the page it could
# act as the logged-in user - so it's refused.
BLOCKED_IMAGE_TYPES = {"image/svg+xml"}
BLOCKED_EXTENSIONS = {".svg", ".svgz"}
# The Hub's own receivings: `store` value and the name shown for them.
HUB_OWNER = "hub"
HUB_LABEL = "Dispatch Hub"


def _error(message, code=status.HTTP_400_BAD_REQUEST):
    return Response({"detail": message}, status=code)


def _in_hub(request):
    """The super admin operating the Dispatch Hub (or its every-store All
    Orders) - not an organization login's read-only "All stores", which
    keeps the store-side page."""
    return is_hub_request(request) and getattr(request, "is_super_admin", False)


def _safe_name(name):
    base, ext = os.path.splitext(os.path.basename(name or "image"))
    base = "".join(c if c.isalnum() or c in "-_" else "_" for c in base)[:60] or "image"
    return f"{base}{ext.lower()[:8]}"


def _is_image(upload):
    content_type = (getattr(upload, "content_type", "") or "").split(";")[0].strip().lower()
    ext = os.path.splitext(upload.name or "")[1].lower()
    if content_type in BLOCKED_IMAGE_TYPES or ext in BLOCKED_EXTENSIONS:
        return False
    return content_type.startswith("image/") or ext in IMAGE_EXTENSIONS


def _image_type(upload):
    """The picture's type as served back: the browser's own when it named
    an image type, else the one its file name says (HEIC from Windows)."""
    content_type = (getattr(upload, "content_type", "") or "").split(";")[0].strip().lower()
    if content_type.startswith("image/"):
        return content_type[:100]
    ext = os.path.splitext(upload.name or "")[1].lower()
    return IMAGE_TYPES.get(ext, "image/jpeg")


class ReceivingViewSet(viewsets.ViewSet):
    permission_classes = [RequireModule]
    required_module = "oms"
    page_access = {"*": {"read": ("oms.receivings",), "write": ("oms.receivings",)}}
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    # -- scope ------------------------------------------------------------

    def _store_ids(self, request):
        """Every store of this store's organization - just this one when it
        stands alone. In the Hub: its stores, plus the Hub's own."""
        if _in_hub(request):
            ids = [str(i) for i in request.organization_ids]
            platform = platform_organization_id()
            if platform:
                ids.append(str(platform))
            return ids
        return org_group.group_ids(request.organization_id) or [str(request.organization_id)]

    def _shown_ids(self, request):
        """_store_ids narrowed by the Hub's store filter (?store=hub for the
        Hub's own, or a store's id); everything elsewhere."""
        ids = self._store_ids(request)
        wanted = (request.query_params.get("store") or "").strip()
        if not _in_hub(request) or not wanted:
            return ids
        if wanted == HUB_OWNER:
            platform = platform_organization_id()
            return [str(platform)] if platform else []
        return [wanted] if wanted in ids else ids

    def _receivings(self, request, ids=None):
        # Pictures through all_objects: the default (tenant) manager would
        # drop another store's pictures from the organization's list.
        return Receiving.all_objects.filter(
            organization_id__in=self._store_ids(request) if ids is None else ids
        ).prefetch_related(Prefetch("images", queryset=ReceivingImage.all_objects.order_by("created_at")))

    def _courier_names(self, request):
        return list(RECEIVING_COURIERS)

    def _json(self, receiving, store_names):
        return {
            "id": str(receiving.id),
            "kind": receiving.kind,
            "kind_label": receiving.get_kind_display(),
            "courier": receiving.courier,
            "received_on": receiving.received_on.isoformat(),
            "note": receiving.note,
            "store": store_names.get(str(receiving.organization_id), ""),
            "created_at": receiving.created_at.isoformat(),
            "created_by_email": receiving.created_by_email,
            "images": [
                {"id": str(i.id), "name": i.original_name, "size": i.size, "content_type": i.content_type}
                for i in receiving.images.all()
            ],
        }

    def _store_names(self, request):
        """{organization id: name} when receivings show their store - an
        organization with several stores, and always in the Hub (the Hub's
        own as "Dispatch Hub"). Empty otherwise."""
        ids = self._store_ids(request)
        hub = _in_hub(request)
        if not hub and len(ids) < 2:
            return {}
        names = {str(i): n for i, n in Organization.objects.filter(id__in=ids).values_list("id", "name")}
        platform = platform_organization_id()
        if hub and platform:
            names[str(platform)] = HUB_LABEL
        return names

    # -- endpoints --------------------------------------------------------

    def list(self, request):
        ids = self._shown_ids(request)
        qs = self._receivings(request, ids)
        kind = request.query_params.get("kind") or ""
        if kind in KINDS:
            qs = qs.filter(kind=kind)
        counts = {k: Receiving.all_objects.filter(organization_id__in=ids, kind=k).count() for k in KINDS}
        names = self._store_names(request)
        payload = {
            "receivings": [self._json(r, names) for r in qs[:LIST_LIMIT]],
            "counts": counts,
            "couriers": self._courier_names(request),
            "grouped": bool(names),
        }
        if _in_hub(request):
            # The Hub's stores, for the popup's "For" picker and the filter.
            hub_stores = {str(i) for i in request.organization_ids}
            payload["hub"] = True
            payload["stores"] = sorted(
                ({"id": i, "name": n} for i, n in names.items() if i in hub_stores),
                key=lambda s: s["name"].lower(),
            )
        return Response(payload)

    def create(self, request):
        data = request.data
        kind = (data.get("kind") or "").strip()
        courier = (data.get("courier") or "").strip()[:150]
        note = (data.get("note") or "").strip()[:2000]
        uploads = request.FILES.getlist("images")
        raw_date = (data.get("received_on") or "").strip()
        try:
            received_on = parse_date(raw_date) if raw_date else timezone.localdate()
        except ValueError:
            received_on = None
        if kind not in KINDS:
            return _error("Pick Load Sheet, Return or Inventory Receiving.")
        if kind in COURIER_REQUIRED and not courier:
            return _error("Pick a courier.")
        if courier:
            courier = next((c for c in RECEIVING_COURIERS if c.lower() == courier.lower()), "")
            if not courier:
                return _error(f"Pick {', '.join(RECEIVING_COURIERS[:-1])} or {RECEIVING_COURIERS[-1]}.")
        if received_on is None:
            return _error("Pick a valid date.")
        if received_on > timezone.localdate() + datetime.timedelta(days=1):
            return _error("The date can't be in the future.")
        if not uploads:
            return _error("Choose at least one picture.")
        if len(uploads) > MAX_IMAGES:
            return _error(f"At most {MAX_IMAGES} pictures at a time.")
        for upload in uploads:
            ext = os.path.splitext(upload.name or "")[1].lower()
            if ext in BLOCKED_EXTENSIONS or "svg" in (getattr(upload, "content_type", "") or "").lower():
                return _error(f"{upload.name}: SVG files aren't allowed - use a photo (JPG, PNG, WEBP...).")
            if not _is_image(upload):
                return _error(f"{upload.name} isn't a picture.")
            if upload.size > MAX_IMAGE_BYTES:
                return _error(f"{upload.name} is bigger than 15 MB.")

        if _in_hub(request):
            # The Hub's own (no store sees it), or the picked Hub store's -
            # then it's on that store's page too.
            target = (data.get("store") or "").strip()
            if not target or target == HUB_OWNER:
                store_id = get_platform_organization().id
            elif target in {str(i) for i in request.organization_ids}:
                store_id = target
            else:
                return _error("Pick the Dispatch Hub or one of its stores.")
        else:
            store_id = request.organization_id
        # The pictures go to Bunny first - all at once (UPLOAD_WORKERS) and
        # without this request holding one of the pool's 10 database
        # connections meanwhile - then the rows are written in one short
        # transaction (user, 2026-12-18: "pictures upload to bunny takes
        # much time"). Both ids are made here, so each picture's Bunny path
        # (models._receiving_image_upload_path) is known before any row is.
        receiving = Receiving(
            id=uuid.uuid4(),
            organization_id=store_id,
            kind=kind,
            courier=courier,
            received_on=received_on,
            note=note,
            created_by_user_id=getattr(request, "user_id", None),
            created_by_email=getattr(request, "auth_email", "") or "",
        )
        images = [
            ReceivingImage(
                id=uuid.uuid4(),
                organization_id=store_id,
                receiving=receiving,
                original_name=(upload.name or "")[:255],
                content_type=_image_type(upload),
                size=upload.size or 0,
            )
            for upload in uploads
        ]
        storage = ReceivingImage.file.field.storage
        release_db_connection()
        failed = None
        with ThreadPoolExecutor(max_workers=min(UPLOAD_WORKERS, len(images))) as pool:
            futures = [
                pool.submit(image.file.save, _safe_name(upload.name), upload, save=False)
                for image, upload in zip(images, uploads)
            ]
            for future in futures:
                try:
                    future.result()
                except Exception as exc:  # noqa: BLE001 - every picture is waited for, then cleaned up
                    failed = failed or exc
        saved = [image.file.name for image in images if image.file.name]
        try:
            if failed is not None:
                raise failed
            with transaction.atomic():
                receiving.save(force_insert=True)
                for image in images:
                    image.save(force_insert=True)
        except Exception:
            logger.exception("receivings: upload failed")
            # Nothing was kept - don't leave the pictures already sent behind.
            for name in saved:
                storage.delete(name)
            return _error("Couldn't save the pictures - please try again.", status.HTTP_502_BAD_GATEWAY)

        receiving = self._receivings(request).get(id=receiving.id)
        return Response({"receiving": self._json(receiving, self._store_names(request))}, status=status.HTTP_201_CREATED)

    def destroy(self, request, pk=None):
        receiving = self._receivings(request).filter(id=pk).first()
        if receiving is None:
            return _error("Receiving not found.", status.HTTP_404_NOT_FOUND)
        names = [i.file.name for i in receiving.images.all()]
        receiving.delete()
        storage = ReceivingImage.file.field.storage
        for name in names:
            storage.delete(name)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["get"], url_path=r"images/(?P<image_id>[0-9a-f-]{36})")
    def image(self, request, image_id=None):
        image = ReceivingImage.all_objects.filter(
            id=image_id, organization_id__in=self._store_ids(request)
        ).first()
        if image is None:
            return _error("Picture not found.", status.HTTP_404_NOT_FOUND)
        # Don't hold a pool connection through the Bunny download.
        release_db_connection()
        try:
            with image.file.open("rb") as handle:
                data = handle.read()
        except FileNotFoundError:
            return _error("Picture not found in storage.", status.HTTP_404_NOT_FOUND)
        content_type = image.content_type or "image/jpeg"
        if content_type.lower() in BLOCKED_IMAGE_TYPES:
            # One saved before SVG was refused - never rendered, only downloaded.
            content_type = "application/octet-stream"
        response = HttpResponse(data, content_type=content_type)
        response["Content-Disposition"] = f'inline; filename="{_safe_name(image.original_name)}"'
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "private, max-age=86400"
        return response
