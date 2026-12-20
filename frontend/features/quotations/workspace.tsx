"use client";
import {useLocale} from '@/lib/locale';
import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import {useServerList} from '@/features/shared/server-list';
import { useApi } from '@/lib/api/use-api';
import { ApiError } from '@/lib/api/errors';
import { FieldError } from '@/features/shared/field-error';
import { api,apiUrl,json,upload } from '@/lib/api/client';
import type { Schemas } from '@/lib/api/generated/schema';
import { Action,DataTable,Heading,State } from '@/features/shared/ui';
import { Button } from '@/components/ui/button';
import { FileUpload } from '@/components/ui/file-upload';
import { useSession } from '@/features/auth/session';
import { GroupedRfqMaterials, RfqExportActions, groupRfqItems } from '@/features/rfqs/grouped-rfq-materials';
import { CompanyMark } from '@/features/rfqs/matching-ui';
import { BuyerQuotationReview } from './buyer-review';

function InvitationGroupedPreview({ rfqId, categories }: { rfqId: string; categories: Schemas['CategoryOut'][] }) {
 const { t } = useLocale();
 const detail = useApi<Schemas['RFQDetail']>(`rfqs/${rfqId}`);
 return <section className="panel" style={{ marginTop: '0.75rem' }}>
  <div className="live-actions" style={{ justifyContent: 'space-between', marginBottom: '0.5rem' }}>
   <strong>{detail.data?.rfq.reference || t('Requested materials')}</strong>
   <RfqExportActions rfqId={rfqId}/>
  </div>
  <State loading={detail.loading} error={detail.error} retry={detail.reload}/>
  {detail.data && <GroupedRfqMaterials items={detail.data.items} categories={categories}/>}
 </section>;
}

export function Invitations(){
 const {t}=useLocale();
 const {org}=useSession();const q=useServerList<Schemas['InvitationSummary']>(org?`matching/invitations?org_id=${org.id}`:null,'Search RFQ invitations');const [error,setError]=useState(''),[busy,setBusy]=useState(false);const [previewRfqId,setPreviewRfqId]=useState<string|null>(null);
 const cats=useApi<Schemas['CategoryOut'][]>(previewRfqId?'taxonomy/categories':null);
 const rows=q.rows;
 return <div className="procurement-workflow"><Heading title={t("RFQ invitations")} description="Review the request before accepting. Draft preparation never submits an offer."/>{q.controls}<State {...q} empty={!q.loading&&!rows.length} retry={q.reload}/>{error&&<p role="alert">{error}</p>}<DataTable paginate={false} rows={rows.map(row=>({...row,requested_materials:row.item_descriptions.join('; ')}))} columns={['rfq_reference','title','requested_materials','status','invited_at']} labels={{rfq_reference:'RFQ',title:'Title',requested_materials:'Requested materials',status:'Status',invited_at:'Invited'}} searchable={false} action={r=><div className="live-actions"><Button type="button" variant="outline" onClick={()=>setPreviewRfqId(cur=>cur===String(r.rfq_id)?null:String(r.rfq_id))}>{previewRfqId===String(r.rfq_id)?t("Hide materials"):t("Grouped materials")}</Button><Link href={`/app/supplier/rfqs/${r.rfq_id}`}>{t("View request")}</Link>{r.status==='invited'&&<><Action path={`matching/invitations/${r.id}/accept`} onDone={q.reload}>{t("Accept")}</Action><Action path={`matching/invitations/${r.id}/decline`} onDone={q.reload} confirm="Decline this invitation?">{t("Decline")}</Action></>}{r.status==='accepted'&&<Button type="button" disabled={busy} onClick={async()=>{if(busy)return;setBusy(true);setError('');try{const d=await api<Schemas['QuoteDetail']>(`quotations/invitations/${r.id}/auto-draft`,{method:'POST'});window.location.assign(`/app/supplier/quote/${d.quotation.id}`);}catch(e){setError(e instanceof Error?e.message:'Draft failed');}finally{setBusy(false);}}}>{t("Prepare draft")}</Button>}</div>}/>{previewRfqId&&<InvitationGroupedPreview rfqId={previewRfqId} categories={cats.data||[]}/>}</div>;}
export function Quotes({role}:{role:string}){
 const {t}=useLocale();
 const {org}=useSession();const q=useServerList<Schemas['QuotationSummary']>(role==='admin'?'quotations':org?`quotations?org_id=${org.id}`:null,'Search quotations');const rows=q.rows.filter(x=>role==='admin'||role==='buyer'&&['submitted','shortlisted','awarded','rejected'].includes(x.status)||role==='supplier'&&x.supplier_org_id===org?.id)||[];
 return <><Heading title={t("Quotations")}/>{q.controls}<State {...q} empty={!q.loading&&!rows.length} retry={q.reload}/><DataTable paginate={false} rows={rows} columns={['rfq_reference','rfq_title','supplier_name','status','submitted_at','total']} labels={{rfq_reference:'RFQ reference',rfq_title:'Project',supplier_name:'Supplier',status:'Quotation status',submitted_at:'Submitted',total:'Total including VAT'}} render={{total:row=>`${(row.totals as {total:string}).total} ${row.currency||'SAR'}`}} action={r=><Link href={`/app/${role}/quote/${r.id}`}>{t("Open quotation")}</Link>}/></>;
}
function QuotationDocumentPreview({ quoteId, documentData }: { quoteId: string; documentData?: Record<string, unknown> }) {
 const { t, arabic } = useLocale();
 const [downloading, setDownloading] = useState<'en' | 'ar' | null>(null);
 const [downloadError, setDownloadError] = useState('');
 if (!documentData || !Object.keys(documentData).length) return null;
 const supplier = (documentData.supplier || {}) as Record<string, string | null | undefined>;
 const buyer = (documentData.buyer || {}) as Record<string, string | null | undefined>;
 const docLines = (Array.isArray(documentData.lines) ? documentData.lines : []) as Record<string, string | number | null | undefined>[];
 const totals = (documentData.totals || {}) as Record<string, string | undefined>;
 const terms = (documentData.commercial_terms || {}) as Record<string, string | undefined>;
 const currency = String(documentData.currency || totals.currency || 'SAR');
 const source = String(documentData.submission_source || 'manual');

 async function downloadPdf(lang: 'en' | 'ar') {
  setDownloading(lang);
  setDownloadError('');
  try {
   const res = await fetch(apiUrl(`quotations/${quoteId}/export.pdf?lang=${lang}`), { credentials: 'include' });
   if (!res.ok) throw new Error(t('Could not download quotation PDF'));
   const blob = await res.blob();
   const url = URL.createObjectURL(blob);
   const a = document.createElement('a');
   a.href = url;
   a.download = `Quotation-${String(documentData?.quotation_reference || quoteId)}-${lang}.pdf`;
   a.click();
   setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (err) {
   setDownloadError(err instanceof Error ? err.message : t('Download failed'));
  } finally {
   setDownloading(null);
  }
 }

 return <section className="panel quotation-print-sheet" dir={arabic ? 'rtl' : 'ltr'} aria-label={t('Quotation preview')}>
  <div className="live-actions no-print" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: '1rem' }}>
   <div>
    <h2 style={{ margin: 0 }}>{t('Quotation preview')} · {String(documentData.quotation_reference || quoteId)}</h2>
    <small>{source === 'automatic' ? t('Automatically submitted') : source === 'automatic_draft' ? t('Automatically prepared draft') : t('Manually prepared quotation')}</small>
   </div>
   <div className="live-actions">
    <Button type="button" variant="outline" size="sm" disabled={downloading !== null} onClick={() => void downloadPdf('en')}>{downloading === 'en' ? t('Preparing PDF...') : t('Download PDF (EN)')}</Button>
    <Button type="button" variant="outline" size="sm" disabled={downloading !== null} onClick={() => void downloadPdf('ar')}>{downloading === 'ar' ? t('Preparing PDF...') : t('Download PDF (AR)')}</Button>
    <Button type="button" variant="outline" size="sm" onClick={() => window.print()}>{t('Print')}</Button>
   </div>
  </div>
  {downloadError && <p role="alert" className="notice">{downloadError}</p>}
  <div className="form-grid" style={{ marginBottom: '1rem' }}>
   <div>
    <strong>{t('Supplier')}: {supplier.name || '—'}</strong>
    {supplier.address && <p style={{ margin: '0.25rem 0' }}>{supplier.address}{supplier.city ? `, ${supplier.city}` : ''}</p>}
    {supplier.cr_number && <p style={{ margin: '0.2rem 0' }}>{t('CR')}: {supplier.cr_number}</p>}
    {supplier.vat_number && <p style={{ margin: '0.2rem 0' }}>{t('VAT')}: {supplier.vat_number}</p>}
   </div>
   <div>
    <strong>{t('Buyer')}: {buyer.name || '—'}</strong>
    <p style={{ margin: '0.25rem 0' }}>{t('RFQ reference')}: {String(documentData.rfq_reference || '—')}</p>
    <p style={{ margin: '0.2rem 0' }}>{t('Quotation date')}: {String(documentData.quotation_date || '').slice(0, 10) || '—'}</p>
    {Boolean(documentData.validity_date) && <p style={{ margin: '0.2rem 0' }}>{t('Valid until')}: {String(documentData.validity_date)}</p>}
   </div>
  </div>
  <div className="table-wrap">
   <table className="data-table">
    <thead>
     <tr>
      <th>#</th>
      <th>{t('Material')}</th>
      <th>{t('Brand')}</th>
      <th>{t('Unit')}</th>
      <th>{t('Quantity')}</th>
      <th>{t('Unit price')}</th>
      <th>{t('Line total')}</th>
     </tr>
    </thead>
    <tbody>
     {docLines.map((line, i) => (
      <tr key={String(line.rfq_item_id || i)}>
       <td>{i + 1}</td>
       <td><strong>{String(line.offered_description || line.description || '')}</strong>{line.specification ? <small>{String(line.specification)}</small> : null}</td>
       <td>{[line.brand, line.model].filter(Boolean).join(' / ') || '—'}</td>
       <td>{String(line.unit || '—')}</td>
       <td>{String(line.quantity || '0')}</td>
       <td>{String(line.unit_price || '0.00')} {currency}</td>
       <td><strong>{String(line.line_total || line.subtotal || '0.00')} {currency}</strong></td>
      </tr>
     ))}
    </tbody>
   </table>
  </div>
  <dl className="live-totals" style={{ marginTop: '1rem' }}>
   <dt>{t('Subtotal')}</dt><dd>{totals.subtotal || '0.00'} {currency}</dd>
   {totals.discount && Number(totals.discount) > 0 && <><dt>{t('Discount')}</dt><dd>-{totals.discount} {currency}</dd></>}
   {totals.delivery_charge && Number(totals.delivery_charge) > 0 && <><dt>{t('Delivery charges')}</dt><dd>{totals.delivery_charge} {currency}</dd></>}
   <dt>{t('VAT')}</dt><dd>{totals.vat || '0.00'} {currency}</dd>
   <dt><strong>{t('Grand total')}</strong></dt><dd><strong>{totals.total || '0.00'} {currency}</strong></dd>
  </dl>
  {(terms.payment_terms || terms.delivery_terms || terms.terms_and_conditions) && (
   <div style={{ marginTop: '0.75rem' }}>
    {terms.payment_terms && <p><strong>{t('Payment terms')}:</strong> {terms.payment_terms}</p>}
    {terms.delivery_terms && <p><strong>{t('Delivery terms')}:</strong> {terms.delivery_terms}</p>}
    {terms.terms_and_conditions && <p style={{ whiteSpace: 'pre-wrap' }}><strong>{t('Commercial conditions')}:</strong> {terms.terms_and_conditions}</p>}
   </div>
  )}
 </section>;
}

/** Buyers and admins review a submitted quotation read-only; suppliers keep the editor. */
export function QuoteEditor({id,role}:{id:string;role:string}){
 return role==='supplier'?<SupplierQuoteEditor id={id} role={role}/>:<BuyerQuotationReview id={id} role={role}/>;
}
function SupplierQuoteEditor({id,role}:{id:string;role:string}){
 const {t,arabic}=useLocale();
 const q=useApi<Schemas['QuoteDetail']>(`quotations/${id}`);const rfq=useApi<Schemas['RFQDetail']>(q.data?`rfqs/${q.data.quotation.rfq_id}`:null);
 const quoteHistory=useApi<{id:string;number:number;rfq_revision:number;status:string;created_at:string;snapshot:Record<string,unknown>}[]>(`quotations/${id}/revisions`);
 const cats=useApi<Schemas['CategoryOut'][]>('taxonomy/categories');
 const [lines,setLines]=useState<Schemas['QuoteLineIn'][] >([]),[busy,setBusy]=useState(false),[error,setError]=useState(''),[vat,setVat]=useState('0.15'),[basis,setBasis]=useState('supply'),[saved,setSaved]=useState(false);
 const [terms,setTerms]=useState<Record<string,string>>({});
 const [fieldErrors,setFieldErrors]=useState<Record<string,string>>({});
 const [attBusy,setAttBusy]=useState(false),[attProgress,setAttProgress]=useState<number|null>(null);
 const initialized=useRef<string|undefined>(undefined);
 useEffect(()=>{if(q.data&&initialized.current!==id){initialized.current=id;setTerms({delivery_terms:String(q.data.quotation.commercial_terms?.delivery_terms||''),payment_terms:String(q.data.quotation.commercial_terms?.payment_terms||''),quotation_reference:String(q.data.quotation.commercial_terms?.quotation_reference||''),terms_and_conditions:String(q.data.quotation.commercial_terms?.terms_and_conditions||'')});setLines(q.data.lines.map(l=>({rfq_item_id:l.rfq_item_id,offered_description:l.offered_description,brand:l.brand,model:l.model,offered_specs:l.offered_specs,compliance:l.compliance as Schemas['QuoteLineIn']['compliance'],quantity:l.quantity,unit_price:l.unit_price,lead_days:l.lead_days,note:l.note})));setVat(q.data.quotation.vat_rate);setBasis(q.data.quotation.price_basis);}},[q.data]);
 const editable=q.data?.quotation.status==='draft'&&role==='supplier';
 function patch(index:number,key:string,value:string|number){setSaved(false);setLines(lines.map((l,i)=>i===index?{...l,[key]:value}:l));}
 const rfqItemsById=new Map((rfq.data?.items||[]).map(i=>[i.id,i]));
 const groupedOfferLines=groupRfqItems(lines.map((line,index)=>{const req=rfqItemsById.get(line.rfq_item_id);return {id:line.rfq_item_id,main_category_id:req?.main_category_id||null,subcategory_id:req?.subcategory_id||null,description:req?.description||line.rfq_item_id,specifications:req?.specifications||'',unit:req?.unit||'',quantity:line.quantity,_line:line,_index:index};}),cats.data||[],arabic);
 return <div className="procurement-workflow"><Heading title={t("Quotation review")} description="Review requested and offered specifications, price coverage, VAT and delivery before submitting."/><State {...q} retry={q.reload}/><State loading={rfq.loading} error={rfq.error}/>{q.data&&<><p>{t("Status:")} {t(String(q.data.quotation.status??'').replaceAll('_',' '))} · {q.data.quotation.currency||'SAR'} · {q.data.quotation.submission_source==='automatic'?t('Automatically submitted'):q.data.quotation.submission_source==='automatic_draft'?t('Automatically prepared'):t('Manual quotation')}</p>{q.data.quotation.review_required&&<p className="notice" role="status">{t('This RFQ changed. Review the updated materials and resubmit your quotation.')} {q.data.quotation.review_reasons?.join(' · ')}</p>}{role==='supplier'&&q.data.quotation.review_required&&['submitted','shortlisted'].includes(q.data.quotation.status)&&<Button type="button" disabled={busy} onClick={async()=>{if(busy)return;setBusy(true);setError('');try{await api(`quotations/${id}/revise`,{method:'POST'});window.location.reload();}catch(cause){setError(cause instanceof Error?cause.message:'Could not start quotation revision');}finally{setBusy(false);}}}>{t('Revise quotation')}</Button>}<QuotationDocumentPreview quoteId={id} documentData={q.data.document}/>{quoteHistory.data&&quoteHistory.data.length>0&&<section className="panel"><h2>{t('Quotation history')}</h2>{quoteHistory.data.map(entry=><details key={entry.id}><summary>{t('Revision')} {entry.number} · {t(entry.status)} · {new Date(entry.created_at).toLocaleString()}</summary><pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{JSON.stringify(entry.snapshot,null,2)}</pre></details>)}</section>}{role==='buyer'&&['submitted','shortlisted'].includes(q.data.quotation.status)&&<div className="live-actions no-print">{['shortlisted','awarded','rejected'].filter(decision=>decision!==q.data?.quotation.status).map(decision=><Action key={decision} path={`quotations/${id}/decision/${decision}`} onDone={q.reload} confirm={`Confirm quotation decision: ${decision}?`}>{t(decision.charAt(0).toUpperCase()+decision.slice(1))}</Action>)}</div>}{rfq.data&&<><div className="live-actions no-print" style={{justifyContent:'space-between',alignItems:'center'}}><h2>{t("Requested materials")}</h2><RfqExportActions rfqId={q.data.quotation.rfq_id}/></div><GroupedRfqMaterials items={rfq.data.items} categories={cats.data||[]}/>{rfq.data.items.some(i=>!lines.some(l=>l.rfq_item_id===i.id))&&<p className="notice">{t("Partial quotation: some requested items have no offered price. Auto-drafts include only valid saved rates; missing or expired rates require review.")}</p>}</>}<form className="panel live-form no-print" onInvalidCapture={event=>{const input=event.target;if(input instanceof HTMLInputElement||input instanceof HTMLSelectElement||input instanceof HTMLTextAreaElement)setFieldErrors(previous=>({...previous,[input.name]:input.validity.valueMissing?"This field is required.":input.validationMessage}));}} onSubmit={async e=>{e.preventDefault();if(busy)return;setBusy(true);setError('');try{await api(`quotations/${id}/lines`,{method:'PUT',body:json({lines,vat_rate:vat,price_basis:basis,currency:q.data?.quotation.currency||'SAR',commercial_terms:{...q.data?.quotation.commercial_terms,...terms}})});setSaved(true);q.reload();}catch(e){if(e instanceof ApiError)setFieldErrors(e.fieldErrors);setError(e instanceof Error?e.message:'Save failed');}finally{setBusy(false);}}}>
 {groupedOfferLines.map(mainGroup=><section className="rfq-cat-card" key={mainGroup.key} style={{marginBottom:'0.85rem'}}><div className="rfq-cat-header" style={{cursor:'default'}}><span>{mainGroup.main_category_name}</span><span className="rfq-cat-header-meta">{mainGroup.totalItems} {t("items")}</span></div><div className="rfq-cat-body">{mainGroup.subcategories.map(subGroup=><div className="rfq-subcat-block" key={subGroup.subcategory_id||'__general__'}><div className="rfq-subcat-header"><span>{subGroup.subcategory_name}</span><span className="rfq-subcat-count">{subGroup.items.length} {t("materials")}</span></div><div className="rfq-subcat-items">{subGroup.items.map(({item})=>{const line=item._line;const index=item._index;return <fieldset className="live-line" key={line.rfq_item_id}><legend>{rfqItemsById.get(line.rfq_item_id)?.description||line.rfq_item_id}</legend><p>{t("Requested:")} {rfqItemsById.get(line.rfq_item_id)?.specifications}</p><div className="form-grid"><label className="field">{t("Offered description")}<input disabled={!editable} value={line.offered_description||''} onChange={e=>patch(index,'offered_description',e.target.value)}/></label><label className="field">{t("Brand")}<input disabled={!editable} name={`lines.${index}.brand`} aria-invalid={Boolean(fieldErrors[`lines.${index}.brand`])} value={line.brand||''} onChange={e=>patch(index,'brand',e.target.value)}/><FieldError id={`quote-${index}-brand-error`} message={fieldErrors[`lines.${index}.brand`]}/></label><label className="field">{t("Model")}<input disabled={!editable} name={`lines.${index}.model`} aria-invalid={Boolean(fieldErrors[`lines.${index}.model`])} value={line.model||''} onChange={e=>patch(index,'model',e.target.value)}/><FieldError id={`quote-${index}-model-error`} message={fieldErrors[`lines.${index}.model`]}/></label><label className="field">{t("Offered specifications")}<textarea disabled={!editable} name={`lines.${index}.offered_specs`} aria-invalid={Boolean(fieldErrors[`lines.${index}.offered_specs`])} value={line.offered_specs||''} onChange={e=>patch(index,'offered_specs',e.target.value)}/><FieldError id={`quote-${index}-offered_specs-error`} message={fieldErrors[`lines.${index}.offered_specs`]}/></label><label className="field">{t("Technical compliance")}<select disabled={!editable} name={`lines.${index}.compliance`} aria-invalid={Boolean(fieldErrors[`lines.${index}.compliance`])} value={line.compliance} onChange={e=>patch(index,'compliance',e.target.value)}>{['unconfirmed','compliant','partial','noncompliant'].map(c=><option key={c} value={c}>{t(c)}</option>)}</select><FieldError id={`quote-${index}-compliance-error`} message={fieldErrors[`lines.${index}.compliance`]}/></label><label className="field">{t("Quantity")}<input type="number" min="0.001" step="0.001" required disabled={!editable} name={`lines.${index}.quantity`} aria-invalid={Boolean(fieldErrors[`lines.${index}.quantity`])} value={line.quantity} onChange={e=>patch(index,'quantity',e.target.value)}/><FieldError id={`quote-${index}-quantity-error`} message={fieldErrors[`lines.${index}.quantity`]}/></label><label className="field">{t("Unit price (SAR)")}<input type="number" min="0" step="0.01" required disabled={!editable} name={`lines.${index}.unit_price`} aria-invalid={Boolean(fieldErrors[`lines.${index}.unit_price`])} value={line.unit_price} onChange={e=>patch(index,'unit_price',e.target.value)}/><FieldError id={`quote-${index}-unit_price-error`} message={fieldErrors[`lines.${index}.unit_price`]}/></label><label className="field">{t("Lead time (days)")}<input type="number" min="0" max="3650" required disabled={!editable} name={`lines.${index}.lead_days`} aria-invalid={Boolean(fieldErrors[`lines.${index}.lead_days`])} value={line.lead_days} onChange={e=>patch(index,'lead_days',Number(e.target.value))}/><FieldError id={`quote-${index}-lead_days-error`} message={fieldErrors[`lines.${index}.lead_days`]}/></label><label className="field">{t("Remarks")}<textarea disabled={!editable} name={`lines.${index}.note`} aria-invalid={Boolean(fieldErrors[`lines.${index}.note`])} value={line.note||''} onChange={e=>patch(index,'note',e.target.value)}/><FieldError id={`quote-${index}-note-error`} message={fieldErrors[`lines.${index}.note`]}/></label></div>{editable&&<Button type="button" variant="outline" onClick={()=>{setLines(lines.filter((_,i)=>i!==index));setSaved(false);}}>{t("Remove offer line")}</Button>}</fieldset>;})}</div></div>)}</div></section>)}
 {editable&&<><label className="field">{t("Add missing requested item")}<select value="" onChange={e=>{const i=rfq.data?.items.find(i=>i.id===e.target.value);if(i){setLines([...lines,{rfq_item_id:i.id,brand:'',model:'',offered_specs:'',quantity:i.quantity,unit_price:'0',lead_days:0,compliance:'unconfirmed',note:''}]);setSaved(false);}}}><option value="">{t("Select item...")}</option>{rfq.data?.items.filter(i=>!lines.some(l=>l.rfq_item_id===i.id)).map(i=><option key={i.id} value={i.id}>{i.description}</option>)}</select></label><div className="form-grid"><label className="field">{t("VAT rate (0 to 1)")}<input type="number" min="0" max="1" step="0.0001" name="vat_rate" aria-invalid={Boolean(fieldErrors.vat_rate)} value={vat} onChange={e=>{setVat(e.target.value);setSaved(false);}}/><FieldError id="quote-vat-error" message={fieldErrors.vat_rate}/></label><label className="field">{t("Price basis")}<select value={basis} onChange={e=>{setBasis(e.target.value);setSaved(false);}}><option value="supply">{t("Supply only")}</option><option value="supply_install">{t("Supply and installation")}</option></select></label></div>{(['quotation_reference','delivery_terms','payment_terms','terms_and_conditions'] as const).map(key=><label className="field" key={key}>{key.replaceAll('_',' ')}<textarea value={terms[key]||''} onChange={event=>{setTerms({...terms,[key]:event.target.value});setSaved(false);}}/></label>)}<Button type="submit" disabled={busy||!lines.length}>{busy?t('Saving...'):t('Save draft and calculate totals')}</Button></>}
 {error&&<p role="alert">{error}</p>}</form><section className="panel"><h2>{t("Backend calculated totals")}</h2>{q.data.totals&&<dl className="live-totals"><dt>{t("Subtotal")}</dt><dd>{q.data.totals.subtotal} {q.data.quotation.currency}</dd><dt>VAT</dt><dd>{q.data.totals.vat} {q.data.quotation.currency}</dd><dt>{t("Grand total")}</dt><dd>{q.data.totals.total} {q.data.quotation.currency}</dd></dl>}{editable&&<><p>{t("Save changes and review the calculated totals before confirming submission.")}</p>{saved&&<Action path={`quotations/${id}/submit`} onDone={q.reload} confirm="Submit this quotation? Submitted offers are immutable. Confirm technical details, prices and terms before proceeding.">{t("Confirm and submit quotation")}</Action>}</>}</section><section className="panel"><h2>{t("Technical attachments")}</h2>{(q.data.attachments??[]).length?<ul className="file-list">{(q.data.attachments??[]).map(file=><li key={file.id} className="file-item"><span>{file.filename}</span><div className="live-actions"><Button type="button" variant="outline" onClick={async()=>{const res=await fetch(apiUrl(`quotations/${id}/attachments/${file.id}`),{credentials:'include'});if(!res.ok)return;const blob=await res.blob();const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=file.filename;a.click();URL.revokeObjectURL(url);}}>{t("Download")}</Button>{editable&&<Button type="button" variant="ghost" onClick={async()=>{setError('');try{await api(`quotations/${id}/attachments/${file.id}`,{method:'DELETE'});q.reload();}catch(e){setError(e instanceof Error?e.message:'Delete failed');}}}>{t("Remove")}</Button>}</div></li>)}</ul>:<p className="muted-copy">{t("No technical attachments uploaded yet.")}</p>}{editable&&<FileUpload variant="document" accept=".pdf,.xlsx,.docx,.png,.jpg,.jpeg,.webp,application/pdf,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/vnd.openxmlformats-officedocument.wordprocessingml.document,image/png,image/jpeg,image/webp" allowedTypes={['application/pdf','application/vnd.openxmlformats-officedocument.spreadsheetml.sheet','application/vnd.openxmlformats-officedocument.wordprocessingml.document','image/png','image/jpeg','image/webp']} maxBytes={10*1024*1024} title={t("Attach technical documents")} hint={t("PDF, XLSX, DOCX, PNG, JPG, or WebP up to 10 MB")} busy={attBusy} progress={attProgress} onSelect={async(files)=>{const file=files[0];if(!file)return;setAttBusy(true);setAttProgress(0);setError('');try{const body=new FormData();body.append('file',file);await upload(`quotations/${id}/attachments`,body,setAttProgress);q.reload();}catch(e){setError(e instanceof Error?e.message:'Upload failed');}finally{setAttBusy(false);setAttProgress(null);}}}/>}</section></>}</div>;}
export function Comparison({id}:{id:string}){
 const {t}=useLocale();const {org}=useSession();const [favoritesOnly,setFavoritesOnly]=useState(false);
 const [weights,setWeights]=useState({price:50,delivery:30,terms:20});const [applied,setApplied]=useState({price:50,delivery:30,terms:20});
 const q=useApi<Omit<Schemas['Comparison'],'ranking'> & {ranking:{quotation_id:string;complete:boolean;comparable:boolean;rank:number|null;final_score:string|null;breakdown?:string;note?:string;missing_information?:string[]}[]}>(id?`quotations/rfqs/${id}/comparison?price_weight=${applied.price}&delivery_weight=${applied.delivery}&terms_weight=${applied.terms}`:null);const rfq=useApi<Schemas['RFQDetail']>(id?`rfqs/${id}`:null);
 const quotes=(q.data?.quotations||[]).filter(quote=>!favoritesOnly||quote.favorite);
 const comparable=new Map<string,typeof quotes>();
 for(const quote of quotes){
  if(!rfq.data?.items.length||!quote.totals||quote.lines.length!==rfq.data.items.length)continue;
  if(!rfq.data.items.every(item=>quote.lines.some(line=>line.rfq_item_id===item.id&&line.compliance==='compliant'&&Number(line.quantity)===Number(item.quantity))))continue;
  const taxRates=[...new Set(quote.lines.map(line=>line.vat_rate??quote.quotation.vat_rate))].sort().join(', ');
  const group=`${quote.quotation.price_basis} / VAT ${taxRates} / ${quote.quotation.currency}`;
  comparable.set(group,[...(comparable.get(group)||[]),quote]);
 }
 const cents=(value:string)=>{const [whole,fraction='']=value.split('.');return BigInt(whole)*BigInt(100)+BigInt(fraction.padEnd(2,'0').slice(0,2));};
 const ranges=[...comparable].map(([group,offers])=>{const sorted=[...offers].sort((a,b)=>cents(a.totals!.total)<cents(b.totals!.total)?-1:cents(a.totals!.total)>cents(b.totals!.total)?1:0);return {group,currency:offers[0].quotation.currency,lowest:sorted[0].totals!.total,highest:sorted[sorted.length-1].totals!.total,count:sorted.length,difference:((cents(sorted[sorted.length-1].totals!.total)-cents(sorted[0].totals!.total))).toString()};});

 return <div className="procurement-workflow"><Heading title={t("Compare supplier quotations")} description="Submitted offers only. Evaluate specification compliance separately from commercial totals."/><State {...q} empty={!!id&&!q.loading&&!quotes.length} retry={q.reload}/><State loading={rfq.loading} error={rfq.error} retry={rfq.reload}/><form className="panel no-print" onSubmit={event=>{event.preventDefault();if(Object.values(weights).reduce((a,b)=>a+b,0)===100)setApplied({...weights});}}><h2>{t('Ranking weights')}</h2><div className="form-grid">{(['price','delivery','terms'] as const).map(key=><label className="field" key={key}>{t(key)} (%)<input type="number" min="0" max="100" value={weights[key]} onChange={event=>setWeights({...weights,[key]:Number(event.target.value)})}/></label>)}</div><p>{t('Weights must total 100%. Scores compare complete compliant offers with the same currency, VAT and price basis. Missing warranty or commercial terms receive zero for those components.')}</p><Button type="submit" disabled={Object.values(weights).reduce((a,b)=>a+b,0)!==100}>{t('Apply weights')}</Button></form><section className="panel"><h2>{t('Supplier ranking')}</h2><ol>{q.data?.ranking.filter(row=>quotes.some(quote=>quote.quotation.id===row.quotation_id)).map(row=>{const quote=quotes.find(item=>item.quotation.id===row.quotation_id);return <li key={row.quotation_id}><Link href={`/app/buyer/quote/${row.quotation_id}`}>{quote?.supplier_name||row.quotation_id}</Link>: {row.comparable?`${row.final_score}/100${row.complete?'':' · partial'}`:t(row.note||'Not comparable')} {row.breakdown&&<small> · {row.breakdown}</small>}{!!row.missing_information?.length&&<small> · {t('Missing')}: {row.missing_information.join(', ')}</small>}</li>;})}</ol></section><label className="field"><span><input type="checkbox" checked={favoritesOnly} onChange={event=>setFavoritesOnly(event.target.checked)}/> {t("Favorite suppliers only")}</span></label>{!id&&<p>{t("Select an RFQ to compare its submitted quotations.")}</p>}{quotes.length>0&&<div className="panel"><section aria-label={t("Comparable quotation prices")}><h2>{t("Comparable quotation prices")}</h2>{ranges.length?ranges.map(range=><p key={range.group}>{range.group}: {range.count} {t("offers · Lowest")} {range.lowest} {range.currency} · {t("Highest")} {range.highest} {range.currency} · {t("Price difference")}: {(BigInt(range.difference)/BigInt(100)).toString()}.{(BigInt(range.difference)%BigInt(100)).toString().padStart(2,"0")} {range.currency}</p>):<p>{t("No fully compliant offers with complete quantity coverage to compare yet.")}</p>}<p>{t("Prices are grouped by price basis, VAT and currency. Partial or unconfirmed offers remain visible below.")}</p></section><div className="table-wrap"><table className="data-table"><thead><tr><th>{t("Requirement")}</th>{quotes.map(q=><th key={q.quotation.id}><span style={{display:'inline-flex',alignItems:'center',gap:'8px'}}><CompanyMark name={q.supplier_name||q.quotation.supplier_org_id} logo={q.supplier_logo_url}/><span>{q.supplier_name||q.quotation.supplier_org_id}</span></span>{q.favorite&&<span aria-label={t("Favorite supplier")}> ★</span>}<small>{t(q.quotation.status)} · {q.lines.length}/{rfq.data?.items.length||q.lines.length} {t("items covered")}</small><small className="status">{q.quotation.submission_source==='automatic'?t('Automatic quotation'):q.quotation.submission_source==='automatic_draft'?t('Automatically prepared'):t('Manual quotation')}</small><div className="live-actions"><Link className="page-link" href={`/app/buyer/quote/${q.quotation.id}`}>{t("Open quotation")}</Link><a className="page-link" href={apiUrl(`quotations/${q.quotation.id}/export.pdf`)} target="_blank" rel="noreferrer">{t("PDF")}</a></div>{org&&<Action path={`organizations/${org.id}/favorites/${q.quotation.supplier_org_id}`} method={q.favorite?"DELETE":"PUT"} onDone={()=>window.dispatchEvent(new Event("procura:data-changed"))}>{t(q.favorite?"Remove favorite":"Save as favorite")}</Action>}<small>{String(q.quotation.commercial_terms?.delivery_terms||'')}</small><small>{String(q.quotation.commercial_terms?.payment_terms||'')}</small><small>{t(String(q.quotation.price_basis??'').replaceAll('_',' '))}</small></th>)}</tr></thead><tbody>{rfq.data?.items.map(item=><tr key={item.id}><th>{item.description}<small>{item.specifications}</small><small>{item.quantity} {item.unit}</small></th>{quotes.map(q=>{const line=q.lines.find(l=>l.rfq_item_id===item.id);return <td key={q.quotation.id}>{line?<><strong>{line.unit_price} {q.quotation.currency} / {item.unit}</strong><p>{line.brand} {line.model}</p><p>{line.offered_specs}</p><span className="status">{t(String(line.compliance??'').replaceAll('_',' '))}</span><p>{t("Offered quantity:")} {line.quantity} · {line.lead_days} {t("days")}</p><p>{line.note}</p></>:<span className="notice">{t("Not quoted · partial coverage")}</span>}</td>;})}</tr>)}{(['subtotal','vat','total'] as const).map(k=><tr key={k}><th>{k==='total'?t('Grand total'):t(k.toUpperCase())}</th>{quotes.map(q=><td key={q.quotation.id}><strong>{q.totals?.[k]} {q.quotation.currency}</strong></td>)}</tr>)}</tbody></table></div></div>}</div>;}
