"""Grouped RFQ exports (Excel and PDF) organized by Main Category -> Subcategory -> Materials."""
from __future__ import annotations

from collections import OrderedDict
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Category, Invitation, Member, Organization, RFQ, RFQItem, User
from app.security import current_user

router = APIRouter()


def _authorize_rfq_read(db: Session, user: User, rfq_id: str) -> RFQ:
    rfq = db.get(RFQ, rfq_id)
    if not rfq:
        raise HTTPException(404, 'RFQ not found')
    allowed = user.is_admin or db.scalar(
        select(Member.id)
        .join(Organization, Organization.id == Member.organization_id)
        .where(Member.user_id == user.id, Member.organization_id == rfq.buyer_org_id, Organization.is_active.is_(True))
    )
    if not allowed:
        sub = select(Member.organization_id).join(Organization, Organization.id == Member.organization_id).where(
            Member.user_id == user.id, Organization.is_active.is_(True)
        )
        allowed = db.scalar(select(Invitation.id).where(Invitation.rfq_id == rfq_id, Invitation.supplier_org_id.in_(sub)))
    if not allowed:
        raise HTTPException(404, 'RFQ not found')
    return rfq


def group_rfq_items(db: Session, rfq: RFQ, *, lang: str = 'en') -> list[dict]:
    """Group RFQ items by discipline, main category and subcategory without merging lines."""
    items = list(db.scalars(select(RFQItem).where(RFQItem.rfq_id == rfq.id,RFQItem.is_active.is_(True)).order_by(RFQItem.line_number, RFQItem.created_at, RFQItem.id)).all())
    cat_ids = {cid for item in items for cid in (item.main_category_id, item.subcategory_id) if cid}
    categories = {c.id: c for c in db.scalars(select(Category).where(Category.id.in_(cat_ids))).all()} if cat_ids else {}

    def cat_label(cid: str | None, fallback: str) -> str:
        c = categories.get(cid) if cid else None
        if not c:
            return fallback
        if lang == 'ar' and c.name_ar:
            return c.name_ar
        return c.name_en

    main_groups: OrderedDict[str, dict] = OrderedDict()
    for item in items:
        main_key = (item.discipline or '', item.main_category_id or '__unclassified__')
        sub_key = item.subcategory_id or '__general__'
        if main_key not in main_groups:
            main_groups[main_key] = {
                'discipline': item.discipline or '',
                'main_category_id': item.main_category_id,
                'main_category_name': cat_label(item.main_category_id, 'Unclassified' if lang != 'ar' else 'غير مصنف'),
                'subcategories': OrderedDict(),
            }
        subs = main_groups[main_key]['subcategories']
        if sub_key not in subs:
            subs[sub_key] = {
                'subcategory_id': item.subcategory_id,
                'subcategory_name': cat_label(item.subcategory_id, 'General' if lang != 'ar' else 'عام'),
                'items': [],
            }
        subs[sub_key]['items'].append({
            'id': item.id,
            'line_number': item.line_number,
            'material_id': item.material_id,
            'main_category_id': item.main_category_id,
            'subcategory_id': item.subcategory_id,
            'description': item.description,
            'specifications': item.specifications or '',
            'discipline': item.discipline or '',
            'required_brand': item.required_brand or '',
            'unit': item.unit,
            'quantity': str(item.quantity),
        })

    return [
        {
            'discipline': group['discipline'],
            'main_category_id': group['main_category_id'],
            'main_category_name': group['main_category_name'],
            'subcategories': list(group['subcategories'].values()),
        }
        for group in main_groups.values()
    ]


EXPORT_EXTRA = ('Line', 'Line ID')


def build_rfq_excel(rfq: RFQ, grouped: list[dict], *, buyer=None) -> bytes:
    """One filterable table using the template's column definitions.

    Description and Specification are separate columns; the export can be re-imported
    as an RFQ material workbook. Line ID is the RFQ line suppliers quote against.
    """
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table as SheetTable, TableStyleInfo
    from .material_columns import COLUMNS

    wb = Workbook()
    if buyer is not None:
        wb.properties.creator = buyer.name
    ws = wb.active
    ws.title = 'RFQ Materials'
    headers = [EXPORT_EXTRA[0], *[c.header for c in COLUMNS], EXPORT_EXTRA[1]]
    width = len(headers)
    last = get_column_letter(width)

    title_font = Font(bold=True, size=14, color='0F172A')
    meta_label_font = Font(bold=True, size=10, color='334155')
    header_font = Font(bold=True, size=10, color='FFFFFF')
    header_fill = PatternFill('solid', fgColor='1E3A8A')
    thin = Side(border_style='thin', color='CBD5E1')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    row = 1
    if buyer is not None:
        ws.cell(row, 1, buyer.name).font = Font(bold=True, size=12, color='1E3A8A')
        row += 1
    ws.cell(row, 1, f'Request for Quotation: {rfq.reference}').font = title_font
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=width)
    meta_rows = [
        ('RFQ Title', rfq.title, 'RFQ Status', rfq.status),
        ('Delivery City', rfq.city or 'Not specified', 'Response Deadline', rfq.response_deadline.isoformat() if rfq.response_deadline else ''),
        ('Project Reference', rfq.project_name or '-', 'Required Delivery Date', rfq.required_delivery_date.isoformat() if rfq.required_delivery_date else '-'),
    ]
    for k1, v1, k2, v2 in meta_rows:
        row += 1
        for column, value in ((1, k1), (2, v1), (5, k2), (6, v2)):
            ws.cell(row, column, value)
        ws.cell(row, 1).font = meta_label_font
        ws.cell(row, 5).font = meta_label_font
    if rfq.additional_instructions:
        row += 1
        ws.cell(row, 1, 'Instructions').font = meta_label_font
        ws.cell(row, 2, rfq.additional_instructions).alignment = Alignment(wrap_text=True, vertical='top')
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=width)

    header_row = row + 2
    for column, header in enumerate(headers, 1):
        cell = ws.cell(header_row, column, header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal='left', vertical='center', wrap_text=True)

    current = header_row
    seq = 1
    for main_group in grouped:
        for sub_group in main_group['subcategories']:
            for item in sub_group['items']:
                current += 1
                main_name = main_group.get('main_category_name') or ''
                sub_name = sub_group.get('subcategory_name') or ''
                values = {
                    'main_category': main_name, 'subcategory': sub_name,
                    'material_name': item['description'], 'specifications': item.get('specifications') or '',
                    'unit': item['unit'], 'quantity': float(item['quantity']),
                    'discipline': item.get('discipline') or main_group.get('discipline') or '',
                    'required_brand': item.get('required_brand') or '',
                }
                line = [item.get('line_number') or seq, *[values[c.key] for c in COLUMNS], item['id']]
                for column, value in enumerate(line, 1):
                    cell = ws.cell(current, column, value)
                    cell.border = border
                    cell.alignment = Alignment(vertical='top', wrap_text=True)
                ws.cell(current, 1 + 1 + [c.key for c in COLUMNS].index('quantity')).number_format = 'General'
                seq += 1

    widths = [7, *[c.width for c in COLUMNS], 38]
    for column, value in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(column)].width = value
    ws.freeze_panes = f'A{header_row + 1}'
    if current > header_row:
        table = SheetTable(displayName='RFQMaterials', ref=f'A{header_row}:{last}{current}')
        table.tableStyleInfo = TableStyleInfo(name='TableStyleLight9', showRowStripes=True)
        ws.add_table(table)
    else:
        ws.auto_filter.ref = f'A{header_row}:{last}{header_row}'
    ws.print_title_rows = f'{header_row}:{header_row}'
    if buyer is not None:
        ws.oddHeader.center.text = buyer.name
    ws.oddFooter.right.text = 'Powered by: Procumaterial'
    ws.oddFooter.left.text = 'Page &P of &N'
    ws.page_setup.orientation = 'landscape'
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_rfq_pdf(rfq: RFQ, grouped: list[dict], *, buyer=None, logo=None, lang: str = 'en', attachments: list[str] | None = None,
                  verification=None, draft: bool = False) -> bytes:
    from app.modules.procurement.branding import business_datetime
    from app.modules.quotations.document import _ensure_unicode_font, _shape_text
    from reportlab.lib.enums import TA_RIGHT
    arabic = lang == 'ar'
    font, bold = _ensure_unicode_font() if arabic else ('Helvetica', 'Helvetica-Bold')
    def para(value, style):
        return Paragraph(escape(_shape_text(str(value or ''), arabic)).replace('\n', '<br/>'), style)
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=20 * mm,
        title=f'RFQ {rfq.reference}',
    )
    styles = getSampleStyleSheet()
    alignment = TA_RIGHT if arabic else 0
    title_style = ParagraphStyle('RfqTitle', parent=styles['Heading1'], fontName=bold, alignment=alignment, fontSize=15, textColor=colors.HexColor('#0F172A'), spaceAfter=6)
    meta_style = ParagraphStyle('RfqMeta', parent=styles['Normal'], fontName=font, alignment=alignment, fontSize=9, leading=13, textColor=colors.HexColor('#334155'))
    main_style = ParagraphStyle('MainCat', parent=styles['Heading2'], fontName=bold, alignment=alignment, fontSize=11, textColor=colors.HexColor('#1E3A8A'), spaceBefore=10, spaceAfter=4)
    sub_style = ParagraphStyle('SubCat', parent=styles['Heading3'], fontName=bold, alignment=alignment, fontSize=9.5, textColor=colors.HexColor('#0F172A'), spaceBefore=4, spaceAfter=3)
    cell_style = ParagraphStyle('Cell', parent=styles['Normal'], fontName=font, alignment=alignment, fontSize=8.5, leading=11)
    header_style = ParagraphStyle('RfqHeader', parent=cell_style, fontName=bold, textColor=colors.white)
    labels = ({'title': 'طلب عرض أسعار', 'rfq_title': 'عنوان الطلب', 'city': 'مدينة التسليم',
               'status': 'الحالة', 'deadline': 'آخر موعد للتقديم', 'project': 'المشروع',
               'issued': 'تاريخ الإصدار', 'instructions': 'التعليمات', 'main': 'الفئة الرئيسية',
               'sub': 'الفئة الفرعية', 'description': 'الوصف', 'specs': 'المواصفات',
               'unit': 'الوحدة', 'qty': 'الكمية', 'brand': 'العلامة التجارية'} if arabic else
              {'title': 'Request for Quotation', 'rfq_title': 'RFQ title', 'city': 'Delivery city',
               'status': 'Status', 'deadline': 'Submission deadline', 'project': 'Project',
               'issued': 'Issue date', 'instructions': 'Instructions', 'main': 'Main category',
               'sub': 'Subcategory', 'description': 'Description', 'specs': 'Specifications',
               'unit': 'Unit', 'qty': 'Quantity', 'brand': 'Brand'})

    story = []
    usable_width = A4[0] - 32 * mm
    buyer_block = []
    if buyer is not None:
        buyer_block.append(para(buyer.name, title_style))
        details = ', '.join(filter(None, [buyer.address, buyer.city, buyer.country, buyer.business_email, buyer.business_phone, buyer.website,
            f"CR: {buyer.cr_number}" if getattr(buyer, 'cr_number', None) else '',
            f"VAT: {buyer.vat_number}" if getattr(buyer, 'vat_number', None) else '']))
        if details:
            buyer_block.append(para(details, meta_style))
    if logo is not None and buyer_block:
        logo_cell = Table([[logo]], colWidths=[50 * mm], rowHeights=[20 * mm])
        logo_cell.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('ALIGN', (0, 0), (-1, -1), 'CENTER')]))
        hdr_cells = [buyer_block, logo_cell] if arabic else [logo_cell, buyer_block]
        hdr_widths = [usable_width - 52 * mm, 52 * mm] if arabic else [52 * mm, usable_width - 52 * mm]
        hdr_table = Table([hdr_cells], colWidths=hdr_widths)
        hdr_table.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LINEBELOW', (0, 0), (-1, 0), 1.2, colors.HexColor('#1E3A8A')),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ]))
        story.extend([hdr_table, Spacer(1, 4 * mm)])
    else:
        if logo is not None:
            story.extend([logo, Spacer(1, 4 * mm)])
        story.extend(buyer_block)
    story.extend([
        para(f"{labels['title']} — {rfq.reference}", title_style),
        para(f"{labels['rfq_title']}: {rfq.title}  |  {labels['city']}: {rfq.city or '-'}  |  {labels['status']}: {rfq.status}", meta_style),
        para(f"{labels['deadline']}: {business_datetime(rfq.response_deadline)}  |  {labels['project']}: {rfq.project_name or '-'}", meta_style),
        para(f"{labels['issued']}: {business_datetime(getattr(rfq, 'published_at', None) or getattr(rfq, 'created_at', None))}", meta_style),
    ])
    if getattr(rfq, 'delivery_address', None) or getattr(rfq, 'delivery_country', None) or getattr(rfq, 'required_delivery_date', None):
        delivery = ', '.join(filter(None, [getattr(rfq, 'delivery_address', ''), getattr(rfq, 'delivery_country', '')]))
        required = str(getattr(rfq, 'required_delivery_date', '') or '')
        story.append(para(f"{'عنوان التسليم' if arabic else 'Delivery address'}: {delivery or '-'}  |  {'تاريخ التسليم المطلوب' if arabic else 'Required delivery date'}: {required or '-'}", meta_style))
    if rfq.additional_instructions:
        story.append(Spacer(1, 4))
        story.append(para(f"{labels['instructions']}: {rfq.additional_instructions}", meta_style))
    if attachments:
        story.append(para(f"{'المرفقات' if arabic else 'Attachments'}: {', '.join(attachments)}", meta_style))
    story.append(Spacer(1, 8))

    seq = 1
    for main_group in grouped:
        if main_group.get('discipline'):
            story.append(para(f"{'التخصص' if arabic else 'Discipline'}: {main_group['discipline']}", main_style))
        story.append(para(f"{labels['main']}: {main_group['main_category_name']}", main_style))
        for sub_group in main_group['subcategories']:
            story.append(para(f"{labels['sub']}: {sub_group['subcategory_name']}", sub_style))
            table_data = [[para(value, header_style) for value in ['#', labels['description'], labels['specs'], labels['unit'], labels['qty']]]]
            for item in sub_group['items']:
                table_data.append([
                    str(item.get('line_number') or seq),
                    para(item['description'], cell_style),
                    para('\n'.join(filter(None, [item['specifications'], item['required_brand'] and f"{labels['brand']}: {item['required_brand']}"])) or '-', cell_style),
                    escape(item['unit']),
                    escape(item['quantity']),
                ])
                seq += 1
            widths = [10 * mm, 72 * mm, 54 * mm, 20 * mm, 22 * mm]
            if arabic:
                table_data = [list(reversed(row)) for row in table_data]
                widths.reverse()
            table = Table(table_data, colWidths=widths, repeatRows=1)
            table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1E3A8A')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, 0), 8.5),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F8FAFC')]),
                ('LEFTPADDING', (0, 0), (-1, -1), 5),
                ('RIGHTPADDING', (0, 0), (-1, -1), 5),
                ('TOPPADDING', (0, 0), (-1, -1), 4),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ]))
            story.append(table)
            story.append(Spacer(1, 5))

    from app.modules.procurement.branding import page_footer
    from app.modules.verification.pdf import build_options, draw_footer_line, verification_panel
    if verification is not None:
        story.append(verification_panel(verification, width=A4[0] - 32 * mm, lang=lang))

    def later_pages(canvas, document):
        canvas.saveState()
        canvas.setFont(font, 7.5)
        canvas.setFillColor(colors.HexColor('#64748B'))
        running = f"{buyer.name + ' · ' if buyer else ''}{rfq.reference}"
        canvas.drawString(16 * mm, A4[1] - 11 * mm, _shape_text(running, arabic))
        canvas.restoreState()
        page_footer(canvas, document, arabic=lang == 'ar')
        draw_footer_line(canvas, verification, lang=lang, draft=draft)

    def footer(canvas, document):
        page_footer(canvas, document, arabic=lang == 'ar')
        draw_footer_line(canvas, verification, lang=lang, draft=draft)
    doc.build(story, onFirstPage=footer, onLaterPages=later_pages, **build_options(verification))
    return buf.getvalue()


@router.get('/{rfq_id}/export.xlsx', response_class=StreamingResponse)
def export_rfq_excel(
    rfq_id: str,
    lang: str = Query('en', pattern='^(en|ar)$'),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    rfq = _authorize_rfq_read(db, user, rfq_id)
    grouped = group_rfq_items(db, rfq, lang=lang)
    content = build_rfq_excel(rfq, grouped, buyer=db.get(Organization, rfq.buyer_org_id))
    safe_ref = Path(rfq.reference or rfq.id).name.replace(' ', '_')
    return StreamingResponse(
        BytesIO(content),
        media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition': f'attachment; filename="{safe_ref}-materials.xlsx"'},
    )


@router.get('/{rfq_id}/export.pdf', response_class=StreamingResponse)
def export_rfq_pdf(
    rfq_id: str,
    lang: str = Query('en', pattern='^(en|ar)$'),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    rfq = _authorize_rfq_read(db, user, rfq_id)
    grouped = group_rfq_items(db, rfq, lang=lang)
    from app.modules.procurement.branding import organization_logo
    from app.models import StoredFile
    buyer = db.get(Organization, rfq.buyer_org_id)
    attachments = [stored.safe_filename for stored in db.scalars(select(StoredFile).where(
        StoredFile.entity_type == 'rfq', StoredFile.entity_id == rfq.id,
        StoredFile.status == 'available', StoredFile.deleted_at.is_(None))).all()]
    attachments.extend(record.get('filename', '') for record in (rfq.attachment_records or []) if record.get('filename'))
    logo = organization_logo(db, buyer, max_width=48*mm, max_height=18*mm)
    from app.modules.verification.service import issue_pdf
    # Published RFQs carry a verification code, link and QR; drafts are marked as not issued.
    content = issue_pdf(db, 'rfq', rfq, lambda stamp: build_rfq_pdf(
        rfq, grouped, buyer=buyer, logo=logo, lang=lang, attachments=attachments, verification=stamp, draft=stamp is None),
        f'rfq-export:{lang}', actor=user)
    safe_ref = Path(rfq.reference or rfq.id).name.replace(' ', '_')
    return StreamingResponse(
        BytesIO(content),
        media_type='application/pdf',
        headers={'Content-Disposition': f'attachment; filename="{safe_ref}-materials.pdf"'},
    )
