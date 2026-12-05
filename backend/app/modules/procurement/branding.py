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
        if get_settings().r2_enabled:
            from app.storage import bucket_for, get_storage_client
            response = get_storage_client().get_object(Bucket=bucket_for(stored.bucket_type), Key=stored.object_key)
            raw = response['Body'].read(5_000_001)
        else:
            root = (Path(get_settings().upload_dir).resolve() / stored.bucket_type).resolve()
            target = (root / stored.object_key).resolve()
            if not target.is_relative_to(root):
                return None
            raw = target.read_bytes()
        if len(raw) > 5_000_000:
            return None
        from PIL import Image as PILImage
        picture = PILImage.open(BytesIO(raw))
        picture.verify()
        reader = ImageReader(BytesIO(raw))
        width, height = reader.getSize()
        scale = min(max_width / width, max_height / height)
        return Image(BytesIO(raw), width=width * scale, height=height * scale)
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
