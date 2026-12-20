"""Organization-owned document branding shared by PDF exporters."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from reportlab.lib.utils import ImageReader
from reportlab.platypus import Image

from app.config import get_settings
from app.models import StoredFile


def organization_details(org) -> dict:
    return {key: getattr(org, key, None) for key in (
        'name', 'address', 'city', 'country', 'business_email', 'business_phone',
        'website', 'cr_number', 'vat_number', 'logo_file_id',
    )} if org else {}


def business_datetime(value: datetime | None) -> str:
    if value is None:
        return ''
    aware = value if value.tzinfo else value.replace(tzinfo=UTC)
    return aware.astimezone(ZoneInfo('Asia/Riyadh')).strftime('%d %b %Y, %H:%M (UTC+03:00)')


_LOGO_CACHE: dict[tuple[str, str | None], tuple[float, bytes, int, int]] = {}
_LOGO_CACHE_TTL = 300.0
_LOGO_CACHE_MAX = 128


def _fetch_logo_bytes(stored: StoredFile) -> bytes | None:
    settings = get_settings()
    if settings.r2_enabled:
        try:
            from app.storage import bucket_for, get_storage_client
            response = get_storage_client().get_object(Bucket=bucket_for(stored.bucket_type), Key=stored.object_key)
            return response['Body'].read(5_000_001)
        except Exception:
            if stored.bucket_type == 'public' and settings.r2_public_base_url.strip():
                try:
                    import urllib.request
                    from app.storage import public_object_url
                    url = public_object_url(stored.object_key)
                    with urllib.request.urlopen(url, timeout=5) as resp:
                        return resp.read(5_000_001)
                except Exception:
                    return None
            return None
    root = (Path(settings.upload_dir).resolve() / stored.bucket_type).resolve()
    target = (root / stored.object_key).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return target.read_bytes()


def organization_logo(db, org, *, max_width: float, max_height: float):
    """Read only the logo attached to this organization; failure leaves a name fallback."""
    if not org or not org.logo_file_id:
        return None
    stored = db.get(StoredFile, org.logo_file_id)
    if not stored or stored.organization_id != org.id or stored.purpose != 'organization_logo' or stored.status != 'available' or stored.deleted_at is not None:
        return None
    if stored.content_type not in {'image/png', 'image/jpeg', 'image/webp'} or stored.size_bytes > 5_000_000:
        return None
    try:
        import time
        cache_key = (getattr(stored, 'id', None) or org.logo_file_id, getattr(stored, 'checksum_sha256', None))
        now_mono = time.monotonic()
        cached = _LOGO_CACHE.get(cache_key)
        if cached and now_mono - cached[0] < _LOGO_CACHE_TTL:
            _, png_bytes, width, height = cached
        else:
            raw = _fetch_logo_bytes(stored)
            if not raw or len(raw) > 5_000_000:
                return None
            from PIL import Image as PILImage, ImageOps
            with PILImage.open(BytesIO(raw)) as img:
                img.verify()
            with PILImage.open(BytesIO(raw)) as img:
                oriented = ImageOps.exif_transpose(img)
                if oriented.mode not in ('RGB', 'RGBA'):
                    oriented = oriented.convert('RGBA' if 'A' in oriented.getbands() else 'RGB')
                png_buf = BytesIO()
                oriented.save(png_buf, format='PNG')
                png_bytes = png_buf.getvalue()
                width, height = oriented.size
            if len(_LOGO_CACHE) >= _LOGO_CACHE_MAX:
                _LOGO_CACHE.clear()
            _LOGO_CACHE[cache_key] = (now_mono, png_bytes, width, height)
        if width <= 0 or height <= 0:
            return None
        scale = min(max_width / width, max_height / height)
        return Image(BytesIO(png_bytes), width=width * scale, height=height * scale)
    except Exception:
        return None


def page_footer(canvas, doc, *, arabic: bool = False):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    canvas.saveState()
    canvas.setFillColor(colors.HexColor('#64748B'))
    if arabic:
        from app.modules.quotations.document import _ensure_unicode_font, _shape_text
        font, _ = _ensure_unicode_font()
        canvas.setFont(font, 7)
        canvas.drawString(15 * mm, 10 * mm, _shape_text(f'صفحة {doc.page}', True))
    else:
        canvas.setFont('Helvetica', 7)
        canvas.drawString(15 * mm, 10 * mm, f'Page {doc.page}')
    canvas.setFont('Helvetica', 7)
    canvas.drawRightString(A4[0] - 15 * mm, 10 * mm, 'Powered by: Procumaterial')
    canvas.restoreState()
