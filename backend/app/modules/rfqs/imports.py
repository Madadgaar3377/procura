"""Buyer RFQ staging using the existing durable import tables and private storage.

No master writes, RFQ publication, supplier matching, or notifications happen here.
"""
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import uuid
import unicodedata
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import select, or_, and_, func, text
from sqlalchemy.orm import Session
import re
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table, TableStyleInfo
from app.database import get_db
from app.import_storage import get_import_storage
from app.models import Category, ImportBatch, ImportedRow, Material, MeasurementUnit, Organization, RFQ, User
from app.security import current_user, org_member, audit, as_utc
from app.rate_limit import enforce_rate_limit
from app.schemas import RFQLineIn
from app.modules.imports.materials import _discover, _column_map, _header, _xlsx_download, FIELD_ALIASES
from app.modules.materials.service import normalize_text, normalize_unit, UNIT_NAMES
from app.modules.imports.bulk import normalize_discipline
from .material_matching import (
    attributes,
    canonical_unit,
    category_pair,
    classify_unmatched_batch,
    compatible,
    rerank,
    resolve_unit,
    same_unit,
    shortlist,
    technical_conflict,
)
from .material_columns import COLUMNS, EXAMPLES, HEADERS, LEGACY_COMBINED_HEADERS
from .import_schemas import (RFQImportJob, RFQImportRow, RFQImportOptions, RFQImportEdit,
                             RFQImportRetry, RFQImportReview, RFQImportConfirmation)

router=APIRouter(prefix='/imports',tags=['Buyer RFQ Material Imports'])
KIND='rfq_materials'
MAX_BYTES=5_000_000
MAX_ROWS=300
BATCH_ROWS=30
LEGACY_WARNING='Older template: this cell combines description and specification. Move the technical requirements into Specification if needed.'


def buyer(db,user,org_id):
    org_member(db,user,org_id,{'owner','manager','buyer'})
    org=db.get(Organization,org_id)
    if not org or not org.is_active or not org.is_buyer:raise HTTPException(403,'An active buyer workspace is required')


def owned(db,user,batch_id,lock=False):
    statement=select(ImportBatch).where(ImportBatch.id==batch_id,ImportBatch.kind==KIND)
    batch=db.scalar(statement.with_for_update() if lock else statement)
    if not batch or batch.initiated_by!=user.id:raise HTTPException(404,'RFQ import not found')
    buyer(db,user,batch.import_options['org_id'])
    rfq_id=batch.import_options.get('rfq_id')
    if rfq_id:
        rfq=db.get(RFQ,rfq_id)
        if not rfq or rfq.buyer_org_id!=batch.import_options['org_id']:raise HTTPException(404,'RFQ draft not found')
        if rfq.status!='draft':raise HTTPException(409,'This RFQ is no longer a draft')
    return batch


def limit(request,user,scope='rfq-import-edit',count=600):
    enforce_rate_limit(request,scope=scope,identity=user.id,limit=count,window_seconds=60)


def row_view(row):
    return {'id':row.id,'row_number':row.row_number,'status':row.status,'issue':row.issue,**row.raw}


def view(db,batch,include_rows=True):
    rows=db.scalars(select(ImportedRow).where(ImportedRow.batch_id==batch.id).order_by(ImportedRow.row_number,ImportedRow.id)).all()
    active=[r for r in rows if not r.raw.get('removed')]
    return {'id':batch.id,'status':batch.status,'stage':batch.stage,'total':len(rows) or batch.rows,
            'processed':sum(r.status not in {'queued','processing'} for r in rows),
            'matched':sum(r.status=='high_confidence' or bool(r.raw.get('material_id') and r.raw.get('accepted')) for r in active),
            'needs_review':sum(r.status=='needs_review' and not r.raw.get('accepted') for r in active),
            'unmatched':sum(r.status=='no_match' for r in active),
            'failed':sum(r.status=='failed' for r in active),
            'failure_reason':batch.failure_reason,'ai_enabled':batch.import_options.get('ai_enabled',True),
            'legacy_template':bool((batch.preview_metadata or {}).get('legacy')),
            'headers':(batch.preview_metadata or {}).get('headers',[]),
            'column_mapping':batch.import_options.get('column_mapping',{}),'rows':[row_view(r) for r in rows] if include_rows else []}


def _units(db):
    """Active Measurement Unit codes, each once, falling back to the bootstrap set."""
    rows=db.scalars(select(MeasurementUnit)).all()
    configured={u.code:u.name_en for u in rows if u.active}
    inactive={u.code for u in rows if not u.active}
    fallback={code:name for code,name in UNIT_NAMES.items() if code not in inactive and code not in configured}
    return configured,fallback


def _style_material_sheet(sheet,rows:int,table_name:str):
    """Header filters, frozen header, readable widths, wrapped multiline text, numeric quantity."""
    thin=Side(border_style='thin',color='CBD5E1')
    last=get_column_letter(len(COLUMNS))
    for index,column in enumerate(COLUMNS,1):
        letter=get_column_letter(index);cell=sheet.cell(1,index)
        cell.font=Font(bold=True,color='FFFFFF');cell.fill=PatternFill('solid',fgColor='1E3A8A')
        cell.alignment=Alignment(vertical='center',wrap_text=True);cell.border=Border(bottom=thin)
        cell.comment=Comment(column.note,'Procumaterial',width=260,height=90)
        sheet.column_dimensions[letter].width=column.width
        for row in range(2,rows+2):
            body=sheet.cell(row,index)
            body.alignment=Alignment(vertical='top',wrap_text=column.key in {'material_name','specifications','required_brand'})
            if column.key=='quantity':body.number_format='General'
    sheet.row_dimensions[1].height=22
    sheet.freeze_panes='A2'
    table=Table(displayName=table_name,ref=f'A1:{last}{rows+1}')
    table.tableStyleInfo=TableStyleInfo(name='TableStyleMedium2',showRowStripes=True,showColumnStripes=False)
    sheet.add_table(table)
    sheet.sheet_view.zoomScale=110
    sheet.print_options.gridLines=False
    sheet.page_setup.orientation='landscape';sheet.page_setup.fitToWidth=1;sheet.sheet_properties.pageSetUpPr.fitToPage=True
    sheet.print_title_rows='1:1'


@router.get('/template',response_class=StreamingResponse)
def template(org_id:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    buyer(db,user,org_id)
    configured,fallback=_units(db);units={**configured,**fallback}
    book=Workbook();sheet=book.active;sheet.title='Materials';sheet.append(HEADERS)
    _style_material_sheet(sheet,MAX_ROWS,'RFQMaterials')
    column={c.key:get_column_letter(i) for i,c in enumerate(COLUMNS,1)};end=MAX_ROWS+1
    quantity=DataValidation(type='decimal',operator='greaterThan',formula1='0',allow_blank=True,showErrorMessage=True,
        errorTitle='Quantity',error='Enter a positive number with up to 3 decimal places.')
    quantity.add(f"{column['quantity']}2:{column['quantity']}{end}")
    # Warning style: approved aliases (m, nr, pcs) remain accepted and are mapped on import.
    unit=DataValidation(type='list',formula1=f"='Unit Reference'!$A$2:$A${len(units)+1}",allow_blank=True,
        showErrorMessage=True,errorStyle='warning',errorTitle='Unit',error='Use an approved unit code from the Unit Reference sheet.')
    unit.add(f"{column['unit']}2:{column['unit']}{end}")
    discipline=DataValidation(type='list',formula1='"Civil,Electrical,Mechanical"',allow_blank=True,showErrorMessage=True,errorStyle='warning')
    discipline.add(f"{column['discipline']}2:{column['discipline']}{end}")
    for validation in (quantity,unit,discipline):sheet.add_data_validation(validation)
    # Reference sheets are excluded from import by name, so examples are never uploaded.
    example=book.create_sheet('Example');example.append(HEADERS)
    for row in EXAMPLES:example.append(row)
    _style_material_sheet(example,len(EXAMPLES),'RFQMaterialExamples')
    instructions=book.create_sheet('Instructions')
    instructions.append(['RFQ material template']);instructions['A1'].font=Font(bold=True,size=14)
    instructions.append([]);instructions.append(['Column','Required','How to fill'])
    for cell in instructions[3]:cell.font=Font(bold=True,color='FFFFFF');cell.fill=PatternFill('solid',fgColor='1E3A8A')
    for c in COLUMNS:instructions.append([c.header,'Yes' if c.required else 'Optional',c.note])
    instructions.append([])
    for value in [
        'Enter one material requirement per row on the Materials sheet. Keep the header row unchanged.',
        'Description is the material name only. Put sizes, ratings, standards and other requirements in Specification.',
        'The same material may appear on several rows with different specifications (for example DN600 and DN900); each row stays a separate RFQ line.',
        'Quantities keep up to 3 decimal places. Approved unit aliases such as m or nr are mapped only when the mapping is unambiguous.',
        'Section headings, repeated headers and empty rows are skipped. No internal material IDs are required.',
        f'Limit: {MAX_ROWS} materials, 5 MB, XLSX/XLS/UTF-8 CSV. Older files with one "Description / Specification" column are still accepted.',
        'You review every row before it is added. Nothing is published or sent to suppliers until you publish the RFQ.',
        'The Example, Instructions and Unit Reference sheets are reference only and are never imported.',
    ]:instructions.append([value])
    instructions.append([]);instructions.append(['Approved category terminology (reference only):']);instructions.cell(instructions.max_row,1).font=Font(bold=True)
    categories=db.scalars(select(Category).where(Category.active.is_(True)).order_by(Category.name_en)).all()
    by_id={c.id:c for c in categories}
    for c in categories:
        if c.parent_id in by_id:instructions.append([f'{by_id[c.parent_id].name_en} / {c.name_en}'])
        elif not c.parent_id:instructions.append([c.name_en])
    for letter,width in zip('ABC',[34,12,100]):instructions.column_dimensions[letter].width=width
    for row in instructions.iter_rows(min_row=4):
        for cell in row:cell.alignment=Alignment(vertical='top',wrap_text=True)
    reference=book.create_sheet('Unit Reference');reference.append(['Code','Name'])
    for cell in reference[1]:cell.font=Font(bold=True)
    for code in sorted(units,key=str.casefold):reference.append([code,units[code]])
    reference.column_dimensions['A'].width=14;reference.column_dimensions['B'].width=28
    book.active=0
    return _xlsx_download(book,'rfq-materials-template.xlsx')


@router.get('/recent',response_model=list[RFQImportJob])
def recent(org_id:str,draft_key:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    buyer(db,user,org_id)
    # JSON scope is checked in SQL as well as by every subsequent operation.
    batches=db.scalars(select(ImportBatch).where(ImportBatch.kind==KIND,ImportBatch.initiated_by==user.id,
        ImportBatch.import_options['org_id'].as_string()==org_id,ImportBatch.import_options['draft_key'].as_string()==draft_key)
        .order_by(ImportBatch.created_at.desc()).limit(5)).all()
    return [view(db,b) for b in batches]


@router.post('',response_model=RFQImportJob,status_code=202)
def upload_job(request:Request,file:UploadFile=File(...),org_id:str=Form(...),draft_key:str=Form(...),
               rfq_id:str|None=Form(None),ai_enabled:bool=Form(True),user:User=Depends(current_user),db:Session=Depends(get_db)):
    buyer(db,user,org_id);limit(request,user,'rfq-import-upload',6)
    if not 1<=len(draft_key)<=100:raise HTTPException(422,'Invalid draft key')
    if rfq_id:
        rfq=db.get(RFQ,rfq_id)
        if not rfq or rfq.buyer_org_id!=org_id:raise HTTPException(404,'RFQ draft not found')
        if rfq.status!='draft':raise HTTPException(409,'Only draft RFQs can import materials')
    suffix=Path(file.filename or '').suffix.casefold()
    if suffix not in {'.xlsx','.xls','.csv'}:raise HTTPException(415,'Choose an XLSX, XLS or UTF-8 CSV file')
    job_id=str(uuid.uuid4());key=f'rfqs/{org_id}/{job_id}/source{suffix}';storage=get_import_storage()
    try:size,digest=storage.write(key,file.file,MAX_BYTES)
    except ValueError:raise HTTPException(413,'Maximum RFQ workbook size is 5 MB')
    content=storage.read(key)
    try:
        if not size:raise HTTPException(422,'The file is empty')
        if suffix=='.xlsx' and not content.startswith(b'PK'):raise HTTPException(422,'The file is not an XLSX workbook')
        if suffix=='.xls' and not content.startswith(bytes.fromhex('D0CF11E0A1B11AE1')):raise HTTPException(422,'The file is not an XLS workbook')
        if suffix=='.csv':
            try:content.decode('utf-8-sig')
            except UnicodeError:raise HTTPException(422,'CSV must use UTF-8 text')
            if b'\x00' in content:raise HTTPException(422,'CSV contains binary data')
            if content.count(b'\n')>2000:raise HTTPException(413,'The file exceeds the physical row safety limit')
        if db.get_bind().dialect.name=='postgresql':
            lock=int.from_bytes(sha256(f'{user.id}:{org_id}:{draft_key}'.encode()).digest()[:8],signed=True)
            db.execute(text('SELECT pg_advisory_xact_lock(:key)'),{'key':lock})
        existing=db.scalar(select(ImportBatch).where(ImportBatch.kind==KIND,ImportBatch.initiated_by==user.id,ImportBatch.source_sha256==digest.hex(),
            ImportBatch.import_options['org_id'].as_string()==org_id,ImportBatch.import_options['draft_key'].as_string()==draft_key,
            ImportBatch.import_options['ai_enabled'].as_boolean()==ai_enabled).order_by(ImportBatch.created_at.desc()).limit(1))
        if existing:storage.delete(key);return view(db,existing)
        batch=ImportBatch(id=job_id,kind=KIND,filename=Path(file.filename or 'materials').name[:200],status='uploaded',stage='parse',initiated_by=user.id,source_storage_key=key,source_bytes=size,source_sha256=digest.hex(),import_options={'org_id':org_id,'draft_key':draft_key,'rfq_id':rfq_id,'ai_enabled':ai_enabled,'column_mapping':{}})
        db.add(batch);db.commit();return view(db,batch)
    except Exception:
        db.rollback();storage.delete(key);raise


@router.get('/{batch_id}',response_model=RFQImportJob)
def get_job(batch_id:str,include_rows:bool=True,user:User=Depends(current_user),db:Session=Depends(get_db)):
    return view(db,owned(db,user,batch_id),include_rows)


def editable(batch):
    if batch.status not in {'preview','needs_mapping','failed'}:raise HTTPException(409,'Wait for processing to finish; confirmed imports cannot be edited')


@router.put('/{batch_id}/options',response_model=RFQImportJob,status_code=202)
def options(batch_id:str,payload:RFQImportOptions,request:Request,user:User=Depends(current_user),db:Session=Depends(get_db)):
    limit(request,user);batch=owned(db,user,batch_id,True);editable(batch)
    if batch.stage!='parse':raise HTTPException(409,'Column mapping is available before matching starts')
    if any(key not in {'material_name','unit','quantity','main_category','subcategory','specifications','discipline','required_brand','model'} or len(value)>200 for key,value in payload.column_mapping.items()):raise HTTPException(422,'Unsupported column mapping')
    batch.import_options={**batch.import_options,'column_mapping':payload.column_mapping};batch.status='uploaded';batch.failure_reason=None
    db.commit();return view(db,batch)


def check_lines(db,values):
    """Validate a whole preview using bounded reference lookups, no writes.

    Errors name the spreadsheet row so the buyer can find and correct it.
    """
    categories={c.id:c for c in db.scalars(select(Category).where(Category.active.is_(True)))}
    materials={m.id:m for m in db.scalars(select(Material).where(Material.id.in_({v.get('material_id') for v in values}-{None})))}
    configured,fallback=_units(db);units=set(configured)|set(fallback)
    for value in values:
        where=f"Excel row {value['row_number']}: " if value.get('row_number') else ''
        def fail(message):raise HTTPException(422,where+message)
        try:line=RFQLineIn.model_validate(value)
        except ValueError:fail('Description (3+ characters), unit and a positive quantity with up to 3 decimals are required')
        if line.unit not in units:fail(f'Unknown unit "{line.unit}"; choose an approved measurement unit')
        if line.discipline and not normalize_discipline(line.discipline):fail('Discipline must be Civil, Electrical or Mechanical')
        main=categories.get(line.main_category_id);sub=categories.get(line.subcategory_id)
        if not main or main.parent_id or line.subcategory_id and (not sub or sub.parent_id!=main.id):fail('Choose an active category and its subcategory')
        if not sub and any(c.parent_id==main.id for c in categories.values()):fail('Choose a subcategory')
        if line.material_id:
            m=materials.get(line.material_id)
            if not m or not m.active or category_pair(m,categories)!=(main.id,sub.id if sub else None):fail('The selected master material is inactive or belongs to another category')
            if not same_unit(m.unit,line.unit):fail('No approved unit conversion exists for this material')
            text=' '.join([m.name_en,m.name_ar or '',m.description or '',main.name_en,sub.name_en if sub else ''])
            # Identity is the description. The buyer's specification is a requirement
            # and only excludes a material that contradicts it (technical_conflict).
            if not compatible(line.description,text):fail('The selected material has incompatible or unconfirmed technical attributes; keep this row custom or select another material')
            if technical_conflict(line.description,m.name_en,line.specifications):fail('The selected material is technically different from the description or specification; keep this row custom or select another material')


@router.put('/{batch_id}/rows/{row_id}',response_model=RFQImportRow)
def edit_row(batch_id:str,row_id:str,payload:RFQImportEdit,request:Request,user:User=Depends(current_user),db:Session=Depends(get_db)):
    limit(request,user);batch=owned(db,user,batch_id,True);editable(batch)
    row=db.scalar(select(ImportedRow).where(ImportedRow.id==row_id,ImportedRow.batch_id==batch.id).with_for_update())
    if not row:raise HTTPException(404,'Imported row not found')
    if row.raw.get('version',1)!=payload.expected_version:raise HTTPException(409,'This row changed; reload the preview')
    data=payload.model_dump(mode='json',exclude={'expected_version'});data['unit']=normalize_unit(data['unit'])
    if data['discipline']:data['discipline']=normalize_discipline(data['discipline']) or data['discipline']
    check_lines(db,[{**data,'row_number':row.row_number}])
    warnings=[w for w in row.raw.get('warnings',[]) if w!=LEGACY_WARNING or not data['specifications'].strip()]
    row.raw={**row.raw,**data,'warnings':warnings,'attributes':attributes(data['description']+' '+data['specifications']),'version':payload.expected_version+1}
    row.status='needs_review' if payload.material_id else 'no_match';row.issue=None
    db.commit();return row_view(row)


@router.post('/{batch_id}/review',response_model=RFQImportJob)
def review(batch_id:str,payload:RFQImportReview,request:Request,user:User=Depends(current_user),db:Session=Depends(get_db)):
    limit(request,user);batch=owned(db,user,batch_id,True);editable(batch)
    rows=db.scalars(select(ImportedRow).where(ImportedRow.batch_id==batch.id)).all()
    chosen=[r for r in rows if r.id in payload.row_ids] if payload.row_ids else rows
    if payload.action=='accept_high_confidence':
        chosen=[r for r in chosen if r.status=='high_confidence' and not r.raw.get('removed')]
        check_lines(db,[{**r.raw,'row_number':r.row_number} for r in chosen])
    elif payload.action=='accept_suggested':
        chosen=[r for r in chosen if r.raw.get('material_id') and not r.raw.get('removed')]
        check_lines(db,[{**r.raw,'row_number':r.row_number} for r in chosen])
    elif payload.action=='keep_custom':
        chosen=[r for r in chosen if not r.raw.get('removed')]
        check_lines(db,[{**r.raw,'material_id':None,'row_number':r.row_number} for r in chosen])
    for row in chosen:
        patch={'removed':True} if payload.action=='remove' else {'accepted':True,'material_id':None} if payload.action=='keep_custom' else {'accepted':True}
        row.raw={**row.raw,**patch,'version':row.raw.get('version',1)+1}
    db.commit();return view(db,batch)


@router.post('/{batch_id}/retry',response_model=RFQImportJob,status_code=202)
def retry(batch_id:str,payload:RFQImportRetry,request:Request,user:User=Depends(current_user),db:Session=Depends(get_db)):
    limit(request,user,'rfq-import-retry',20);batch=owned(db,user,batch_id,True);editable(batch)
    if batch.stage=='parse':batch.status='uploaded'
    else:
        rows=db.scalars(select(ImportedRow).where(ImportedRow.batch_id==batch.id)).all()
        for row in rows:
            if not row.raw.get('removed') and ((payload.row_ids and row.id in payload.row_ids) or (not payload.row_ids and row.status in {'failed','no_match','queued'})):
                row.status='queued';row.issue=None;row.raw={**row.raw,'accepted':False,'version':row.raw.get('version',1)+1}
        batch.status='queued'
    batch.failure_reason=None;db.commit();return view(db,batch)


@router.post('/{batch_id}/confirm',response_model=RFQImportConfirmation)
def confirm(batch_id:str,request:Request,user:User=Depends(current_user),db:Session=Depends(get_db)):
    limit(request,user);batch=owned(db,user,batch_id,True)
    if batch.status not in {'preview','confirmed'}:raise HTTPException(409,'Wait for matching to finish')
    rows=db.scalars(select(ImportedRow).where(ImportedRow.batch_id==batch.id).order_by(ImportedRow.row_number,ImportedRow.id)).all()
    rows=[r for r in rows if not r.raw.get('removed')]
    if not rows:raise HTTPException(422,'Select at least one imported material')
    pending=[str(r.row_number) for r in rows if not r.raw.get('accepted') or r.status in {'failed','queued'}]
    if pending:raise HTTPException(409,f"Accept a match or keep each remaining row as a reviewed custom material (Excel rows {', '.join(pending[:15])}{'…' if len(pending)>15 else ''})")
    check_lines(db,[{**r.raw,'row_number':r.row_number} for r in rows])
    lines=[{'key':f'rfq-import:{batch.id}:{r.id}',**RFQLineIn.model_validate(r.raw).model_dump(mode='json')} for r in rows]
    batch.status='confirmed';db.commit()
    return {'batch_id':batch.id,'lines':lines}


def _quantity(text):
    numeric=''.join(str(unicodedata.digit(c)) if c.isdecimal() else c for c in text).replace('٫','.').replace('٬','').replace(' ','')
    if ',' in numeric:numeric=numeric.replace(',','') if '.' in numeric else numeric.replace(',','.')
    value=Decimal(numeric)
    if not value.is_finite() or value<=0:raise InvalidOperation
    if value.as_tuple().exponent<-3:
        # Excel stores 128.38 as 128.38000000000001; keep the buyer's 3-decimal value.
        rounded=value.quantize(Decimal('0.001'))
        if abs(rounded-value)>Decimal('0.0000001'):raise InvalidOperation
        value=rounded
    return value.normalize() if value==value.to_integral() else value


def parse_rows(content,filename,column_mapping,categories):
    sheets=_discover(content,filename,None,column_mapping,require_categories=False)
    if not any(s.get('_rows') is not None for s in sheets):
        sheets=_discover(content,filename,'__all__',column_mapping,require_categories=False)
    sheet=next((s for s in reversed(sheets) if s.get('_rows') is not None),None)
    if not sheet:return [],[],{},'No readable data worksheet was found',False
    mapping=sheet.get('_map') or _column_map(sheet['headers'],column_mapping)
    if not {'material_name','unit','quantity'}<=mapping.keys():return [],sheet['headers'],mapping,'Map Description, Unit and Quantity columns before matching',False
    # An older combined column is read as the description and never split by guess.
    legacy='specifications' not in mapping and (_header(mapping['material_name']) in LEGACY_COMBINED_HEADERS
        or any(_header(h) in LEGACY_COMBINED_HEADERS for h in sheet.get('headers',[])))
    output=[];main_label='';sub_label='';previous_sheet=None
    for source in sheet['_rows']:
        if previous_sheet!=source.get('_sheet'):main_label='';sub_label='';previous_sheet=source.get('_sheet')
        get=lambda key:str(source.get(mapping.get(key,''),'') or '').strip()
        name=get('material_name');unit=get('unit');quantity=get('quantity');main=get('main_category');sub=get('subcategory')
        specifications=get('specifications');model=get('model');brand=get('required_brand');discipline_text=get('discipline')
        if _header(name) in FIELD_ALIASES['material_name'] and (_header(unit) in FIELD_ALIASES['unit'] or _header(quantity) in FIELD_ALIASES['quantity']):continue
        if not unit and not quantity and not specifications and (name or main or sub):
            if main:main_label=main;sub_label=sub
            else:sub_label=sub or name
            continue
        if not any((name,unit,quantity,specifications)):continue
        if main and normalize_text(main)!=normalize_text(main_label):main_label=main;sub_label=''
        if sub:sub_label=sub
        roots=[c for c in categories.values() if not c.parent_id and normalize_text(c.name_en)==normalize_text(main_label) or not c.parent_id and c.name_ar and normalize_text(c.name_ar)==normalize_text(main_label)]
        children=[c for c in categories.values() if c.parent_id and normalize_text(sub_label) in {normalize_text(c.name_en),normalize_text(c.name_ar)} and (not roots or c.parent_id==roots[0].id)] if sub_label else []
        if len(children)==1 and not roots:roots=[categories[children[0].parent_id]]
        main_id=roots[0].id if len(roots)==1 else None;sub_id=children[0].id if len(children)==1 else None
        if model:specifications='\n'.join(filter(None,[specifications,f'Model: {model}']))
        issues=[];warnings=[]
        if not name:issues.append('Description is required')
        elif len(name)<3:issues.append('Description must contain at least 3 characters')
        elif len(name)>4000:issues.append('Description is longer than 4000 characters')
        if len(specifications)>10000:issues.append('Specification is longer than 10000 characters')
        if not unit:issues.append('Unit is required')
        try:quantity=format(_quantity(quantity),'f')
        except (InvalidOperation,ValueError):issues.append('Quantity is required' if not quantity else 'Quantity must be a positive number with up to 3 decimal places')
        discipline=''
        if discipline_text:
            discipline=normalize_discipline(discipline_text)
            if not discipline:issues.append('Discipline must be Civil, Electrical or Mechanical');discipline=discipline_text[:50]
        if len(brand)>150:issues.append('Required Brand is longer than 150 characters')
        if legacy and name:warnings.append(LEGACY_WARNING)
        output.append({'row_number':source['_row'],'original_description':name,'description':name,'specifications':specifications,
            'main_category_id':main_id,'subcategory_id':sub_id,'material_id':None,'unit':canonical_unit(unit) if unit else '','unit_original':unit,'quantity':quantity,
            'discipline':discipline,'required_brand':brand[:150],
            'group':' / '.join(filter(None,[main_label,sub_label])),'attributes':attributes(name+' '+specifications),
            'legacy_combined':legacy,'suggested_split':None,'warnings':warnings,
            'candidates':[],'confidence':0,'accepted':False,'removed':False,'ai_fallback':False,'version':1,'parse_issue':'; '.join(issues) or None})
        if len(output)>MAX_ROWS:raise HTTPException(413,f'Maximum RFQ import size is {MAX_ROWS} material rows')
    if not output:raise HTTPException(422,'No material rows were found')
    return output,sheet['headers'],mapping,None,legacy


_SPLIT_TRIM=' \t\r\n,;:-–—/|'


def legacy_splits(db,values,categories):
    """Offer a split only where an active Material Master name is the exact leading text."""
    wanted={}
    for value in values:
        if not value.get('legacy_combined') or value.get('specifications','').strip():continue
        cell=value['description'];words=list(re.finditer(r'\S+',cell))
        for k in range(len(words)-1,0,-1):
            head=cell[:words[k-1].end()].rstrip(_SPLIT_TRIM);rest=cell[words[k-1].end():].strip(_SPLIT_TRIM)
            if len(head)>=3 and rest:wanted.setdefault(value['id'],[]).append((normalize_text(head),head,rest))
    if not wanted:return {}
    names=sorted({key for items in wanted.values() for key,_,_ in items})
    found={}
    for start in range(0,len(names),400):
        chunk=names[start:start+400]
        for m in db.scalars(select(Material).where(Material.active.is_(True),or_(Material.normalized_description.in_(chunk),func.lower(Material.name_en).in_(chunk)))):
            key=normalize_text(m.name_en)
            if key in chunk:found.setdefault(key,[]).append(m)
    result={}
    for value in values:
        for key,head,rest in wanted.get(value['id'],[]):
            matches=[m for m in found.get(key,[]) if not value.get('main_category_id') or category_pair(m,categories)[0]==value['main_category_id']]
            if matches:
                single=matches[0] if len({m.id for m in matches})==1 else None
                result[value['id']]={'description':head,'specifications':rest,'material_name':matches[0].name_en,
                    'material':single,'pair':category_pair(single,categories) if single else None}
                break
    return result


def process_rfq_import_jobs(db:Session):
    """Claim one 30-row chunk with a recoverable lease; release DB before Gemini."""
    now=datetime.now(UTC)
    lease=ImportBatch.import_options['lease_until'].as_string()
    batch=db.scalar(select(ImportBatch).where(ImportBatch.kind==KIND,or_(ImportBatch.status.in_({'uploaded','queued'}),and_(ImportBatch.status=='processing',lease<now.isoformat())))
        .order_by(ImportBatch.created_at).limit(1).with_for_update(skip_locked=True))
    if not batch:return None
    batch_id=batch.id;token=str(uuid.uuid4());stage=batch.stage;filename=batch.filename;storage_key=batch.source_storage_key;digest=batch.source_sha256
    options={**batch.import_options,'lease_token':token,'lease_until':(now+timedelta(seconds=90)).isoformat()}
    batch.import_options=options;batch.status='processing';db.commit()
    try:
        categories={c.id:c for c in db.scalars(select(Category).where(Category.active.is_(True)))}
        if stage=='parse':
            # Reference data is copied before storage I/O; no connection is held.
            from types import SimpleNamespace
            category_data={key:SimpleNamespace(id=c.id,parent_id=c.parent_id,name_en=c.name_en,name_ar=c.name_ar) for key,c in categories.items()}
            db.rollback();content=get_import_storage().read(storage_key)
            if sha256(content).hexdigest()!=digest:raise ValueError('Source checksum mismatch')
            values,headers,mapping,issue,legacy=parse_rows(content,filename,options.get('column_mapping'),category_data)
            batch=db.scalar(select(ImportBatch).where(ImportBatch.id==batch_id).with_for_update())
            if batch.import_options.get('lease_token')!=token:db.rollback();return batch_id
            batch.preview_metadata={'headers':headers,'legacy':legacy};batch.failure_reason=issue
            if issue:batch.status='needs_mapping';db.commit();return batch_id
            for value in values:
                row_number=value.pop('row_number');db.add(ImportedRow(batch_id=batch_id,row_number=row_number,raw=value,status='failed' if value['parse_issue'] else 'queued',issue=value['parse_issue']))
            batch.rows=len(values);batch.stage='match';batch.status='queued';batch.completed_rows=0;db.commit();return batch_id
        pending=db.scalars(select(ImportedRow).where(ImportedRow.batch_id==batch_id,ImportedRow.status=='queued').order_by(ImportedRow.row_number,ImportedRow.id).limit(BATCH_ROWS)).all()
        copied=[{'id':r.id,**r.raw} for r in pending]
        # Configured units first (m -> MTR when MTR is the approved code), then the
        # bootstrap set. Unknown or ambiguous units keep the buyer's text and an issue.
        configured,fallback=_units(db);allowed=set(configured)|set(fallback);unit_issues={}
        for value in copied:
            source=value.get('unit_original') or value['unit']
            code,unit_issue=resolve_unit(source,set(configured))
            if unit_issue and fallback:
                fallback_code,fallback_issue=resolve_unit(source,allowed)
                if not fallback_issue:code,unit_issue=fallback_code,None
            value['unit']=code or value['unit']
            if unit_issue:unit_issues[value['id']]=unit_issue
        invalid=set()
        for value in copied:
            try:RFQLineIn.model_validate(value)
            except ValueError:invalid.add(value['id'])
        from types import SimpleNamespace
        category_data={key:SimpleNamespace(id=c.id,parent_id=c.parent_id,name_en=c.name_en,name_ar=c.name_ar) for key,c in categories.items()}
        candidates=shortlist(db,copied,categories)
        for value,items in zip(copied,candidates):value['candidates']=items
        splits=legacy_splits(db,copied,categories)
        for value in copied:
            split=splits.get(value['id'])
            if not split:continue
            material=split.pop('material');pair=split.pop('pair')
            value['suggested_split']={**split,'material_id':material.id if material else None,
                'main_category_id':pair[0] if pair else None,'subcategory_id':pair[1] if pair else None}
        db.rollback()  # releases the pool connection before the remote request
        ambiguous=[v for v in copied if v['id'] not in invalid and v['candidates'] and v['candidates'][0]['score']<1 and v['unit'] in allowed]
        selected,fallback=rerank(ambiguous) if ambiguous and options.get('ai_enabled') else ({},False)
        unmatched_rows=[v for v in copied if v['id'] not in invalid and not v['candidates'] and not (v.get('main_category_id') and v.get('subcategory_id')) and v['unit'] in allowed]
        cat_suggestions,cat_fallback=classify_unmatched_batch(unmatched_rows,category_data,ai_enabled=bool(options.get('ai_enabled'))) if unmatched_rows else ({},False)
        batch=db.scalar(select(ImportBatch).where(ImportBatch.id==batch_id).with_for_update())
        if batch.import_options.get('lease_token')!=token:db.rollback();return batch_id
        stored_rows={r.id:r for r in db.scalars(select(ImportedRow).where(ImportedRow.batch_id==batch_id,ImportedRow.id.in_({v['id'] for v in copied})).with_for_update())}
        for value in copied:
            row=stored_rows[value['id']];items=value['candidates'];value.pop('id',None)
            issue=None
            if row.id in unit_issues:status='failed';issue=unit_issues[row.id]
            elif row.id in invalid:status='failed';issue='Description (3+ characters), unit and a positive quantity with up to 3 decimals are required'
            elif items:
                choice=items[0];confidence=choice['score']
                ai_choice=selected.get(row.id)
                if ai_choice:choice=next(c for c in items if c['id']==ai_choice[0]);confidence=ai_choice[1]
                # An ambiguous exact name across categories still requires review.
                high=confidence==1 and sum(c['score']==1 for c in items)==1
                status='high_confidence' if high else 'needs_review'
                value.update(material_id=choice['id'],main_category_id=choice['main_category_id'],subcategory_id=choice['subcategory_id'],confidence=confidence)
            else:
                suggestion=cat_suggestions.get(row.id)
                status='no_match'
                if suggestion:
                    value.update(
                        material_id=None,
                        main_category_id=value.get('main_category_id') or suggestion['main_category_id'],
                        subcategory_id=value.get('subcategory_id') or suggestion['subcategory_id'],
                        confidence=suggestion['confidence'],
                    )
                else:
                    value.update(material_id=None,confidence=0)
            value['ai_fallback']=(fallback and bool(items) and items[0]['score']<1) or (cat_fallback and row.id in {r['id'] for r in unmatched_rows})
            row.raw=value;row.status=status;row.issue=issue
        db.flush()
        remaining=db.scalar(select(ImportedRow.id).where(ImportedRow.batch_id==batch_id,ImportedRow.status=='queued').limit(1))
        batch.completed_rows=min(batch.rows,batch.completed_rows+len(copied));batch.status='queued' if remaining else 'preview';batch.failure_reason=None
        db.commit();return batch_id
    except Exception as exc:
        db.rollback();batch=db.scalar(select(ImportBatch).where(ImportBatch.id==batch_id).with_for_update())
        if batch and batch.import_options.get('lease_token')==token:
            batch.status='failed';batch.failure_reason=str(exc.detail)[:300] if isinstance(exc,HTTPException) else 'Processing was interrupted. Previously completed rows are preserved; retry this job.'
            db.commit()
        return batch_id
