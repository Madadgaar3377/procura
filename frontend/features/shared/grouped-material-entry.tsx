"use client";
import {IconFileSpreadsheet} from '@tabler/icons-react';
import {useContext,useEffect,useRef,useState} from 'react';
import {ApiScope,useApi} from '@/lib/api/use-api';
import {api,json} from '@/lib/api/client';
import type {Schemas} from '@/lib/api/generated/schema';
import {useLocale} from '@/lib/locale';
import {Button} from '@/components/ui/button';
import {DownloadAction} from './admin-upload';
import {useToast} from './toast';
import {SearchableSelect} from './searchable-select';
import {parsePastedRows,possibleDuplicates,RFQ_MATERIAL_COLUMNS,type PastedRow} from '@/features/rfqs/material-columns';
import './grouped-material-entry.css';

export type GroupRow={key:string;description:string;unit:string;quantity:string;price:string;material_id:string|null;specifications:string};
export type EntryGroup={main_category_id:string;subcategory_id:string|null;discipline:string|null;rows:GroupRow[]};
export type PastedLine={key:string;description:string;specifications:string;unit:string;quantity:string;main_category_id:string|null;subcategory_id:string|null;material_id:null;discipline:string;required_brand:string};
const tsvCell=(value:string)=>/[\t\n"]/.test(value)?`"${value.replace(/"/g,'""')}"`:value;
/** Rebuild rows that still need correction, in the template column order, for the paste box. */
function toTsv(rows:PastedRow[]){return [RFQ_MATERIAL_COLUMNS.map(c=>c.en),...rows.map(r=>[r.main_category,r.subcategory,r.description,r.specifications,r.unit_original,r.quantity,r.discipline,r.required_brand])].map(cells=>cells.map(tsvCell).join('\t')).join('\n');}
const blank=():GroupRow=>({key:crypto.randomUUID(),description:'',unit:'',quantity:'1',price:'',material_id:null,specifications:''});
export function GroupedMaterialEntry({mode='master',categories,units,onSave,onImport,onDirtyChange,onAddLines,draftId='new'}:{
 mode?:'master'|'rfq'|'supplier';categories:Schemas['CategoryOut'][];units:{code:string;name_en:string}[];
 onSave:(group:EntryGroup)=>Promise<void>;onImport?:()=>void;onDirtyChange?:(dirty:boolean)=>void;draftId?:string;
 /** RFQ mode: pasted rows may carry their own categories and go straight to the RFQ draft. */
 onAddLines?:(lines:PastedLine[])=>void;
}){
 const {arabic}=useLocale();const w=(en:string,ar:string)=>arabic?ar:en;const scope=useContext(ApiScope);
 const toast=useToast();
 const storageKey=`procura:group:v1:${scope}:${mode}:${draftId}`;
 const [main,setMain]=useState(''),[sub,setSub]=useState(''),[discipline,setDiscipline]=useState('');
 const [rows,setRows]=useState<GroupRow[]>([blank()]),[paste,setPaste]=useState(''),[pasteOpen,setPasteOpen]=useState(false),[preview,setPreview]=useState<{rows:PastedRow[];legacy:boolean}|null>(null);
 const [search,setSearch]=useState(''),[term,setTerm]=useState(''),[offset,setOffset]=useState(0);
 const [busy,setBusy]=useState(false),[error,setError]=useState(''),[message,setMessage]=useState(''),[restored,setRestored]=useState(false);
 const submitting=useRef(false);const root=useRef<HTMLElement>(null);
 useEffect(()=>{onDirtyChange?.(rows.some(row=>!!row.description.trim()));},[rows,onDirtyChange]);
 useEffect(()=>{try{const value=JSON.parse(sessionStorage.getItem(storageKey)||'null');if(value&&Array.isArray(value.rows)&&value.rows.length<=300){setMain(value.main||'');setSub(value.sub||'');setDiscipline(value.discipline||'');setRows(value.rows);}}catch{}setRestored(true);},[storageKey]);
 useEffect(()=>{if(!restored)return;try{sessionStorage.setItem(storageKey,JSON.stringify({main,sub,discipline,rows}));}catch{}},[main,sub,discipline,rows,restored,storageKey]);
 useEffect(()=>{const timer=setTimeout(()=>{setTerm(search.trim());setOffset(0);},250);return()=>clearTimeout(timer);},[search]);
 const children=categories.filter(c=>c.parent_id===main);
 const ready=!!main&&(!children.length||!!sub);
 const results=useApi<Schemas['MaterialOut'][]>(ready&&term?`taxonomy/materials?${new URLSearchParams({main_category_id:main,...(sub?{subcategory_id:sub}:{}),q:term,limit:'20',offset:String(offset),autocomplete:'true'})}`:null);
 const label=(c:Schemas['CategoryOut'])=>arabic&&c.name_ar?c.name_ar:c.name_en;
 const hierarchy=[discipline,...[main,sub].map(id=>categories.find(c=>c.id===id)).filter(Boolean).map(c=>label(c!))].filter(Boolean).join(' / ');
 function update(key:string,patch:Partial<GroupRow>){setRows(current=>current.map(row=>row.key===key?{...row,...patch}:row));setError('');}
 function add(){if(rows.length>=300)return;setRows(current=>[...current,blank()]);setTimeout(()=>root.current?.querySelectorAll<HTMLInputElement>('[data-description]')[rows.length]?.focus(),0);}
 function choose(material:Schemas['MaterialOut']){const row={...blank(),description:material.name_en,unit:material.unit,material_id:material.id};setRows(current=>[...current.filter(r=>r.description.trim()),row]);setSearch('');}
 const rfqPaste=mode==='rfq'&&!!onAddLines;
 function previewPaste(){
  const result=parsePastedRows(paste,{categories,units:units.map(u=>u.code),defaultMain:main||null,defaultSub:sub||null});
  if(!result.rows.length){setError(w('No material rows were found in the pasted text.','لم يتم العثور على صفوف مواد في النص الملصق.'));setPreview(null);return;}
  if(result.rows.length>300){setError(w('Use Excel import for more than 300 rows.','استخدم استيراد Excel لأكثر من ٣٠٠ صف.'));return;}
  setError('');setPreview(result);
 }
 function addPreview(){
  if(!preview||!onAddLines)return;
  const valid=preview.rows.filter(row=>!row.issues.length),invalid=preview.rows.filter(row=>row.issues.length);
  if(!valid.length){toast.error(w('Fix the highlighted rows before adding them.','صحح الصفوف المحددة قبل إضافتها.'));return;}
  onAddLines(valid.map(row=>({key:crypto.randomUUID(),description:row.description,specifications:row.specifications,unit:row.unit,quantity:row.quantity,main_category_id:row.main_category_id,subcategory_id:row.subcategory_id,material_id:null,discipline:row.discipline,required_brand:row.required_brand})));
  if(possibleDuplicates(valid).length)toast.warning(w('Possible duplicate rows were added as separate requirements. Review them before publishing.','أضيفت صفوف قد تكون مكررة كمتطلبات منفصلة. راجعها قبل النشر.'));
  toast.success(w(`${valid.length} material${valid.length===1?'':'s'} added to the RFQ draft. Save the RFQ to keep them.`,`تمت إضافة ${valid.length} مادة إلى مسودة الطلب. احفظ الطلب للاحتفاظ بها.`));
  if(invalid.length){setPaste(toTsv(invalid));setPreview({rows:invalid,legacy:preview.legacy});toast.warning(w(`${invalid.length} row${invalid.length===1?'':'s'} need correction and stayed in the paste box.`,`${invalid.length} صفوف تحتاج إلى تصحيح وبقيت في مربع اللصق.`));}
  else{setPaste('');setPreview(null);setPasteOpen(false);}
 }
 function pasteRows(){
  const parsed=paste.split(/\r?\n/).filter(line=>line.trim()).map(line=>{const [description,unit,amount]=line.split('\t');return {...blank(),description:description.trim(),unit:(unit||'').trim().toUpperCase(),...(mode==='rfq'?{quantity:amount?.trim()??'1'}:mode==='supplier'?{price:amount?.trim()||''}:{})};});
  if(rows.filter(r=>r.description.trim()).length+parsed.length>300){setError(w('Use Excel import for more than 300 rows.','استخدم استيراد Excel لأكثر من ٣٠٠ صف.'));return;}
  setRows(current=>[...current.filter(r=>r.description.trim()),...parsed]);setPaste('');setPasteOpen(false);
 }
 async function save(next:'stay'|'sub'|'main'){
  if(submitting.current)return;setError('');setMessage('');
  if(!ready){setError(w('Select a main category and subcategory.','اختر الفئة الرئيسية والفرعية.'));return;}
  if(next!=='stay'&&!rows.some(row=>row.description.trim())){setSub('');if(next==='main')setMain('');setSearch('');setRows([blank()]);return;}
  if(!rows.length){setError(w('Add at least one material.','أضف مادة واحدة على الأقل.'));return;}
  const maxDescription=mode==='rfq'?4000:250;
  const seen=new Set<string>();
  for(let i=0;i<rows.length;i++){
   const row=rows[i];const identity=row.description.normalize('NFKC').trim().replace(/\s+/g,' ').toLowerCase()+'|'+row.unit;
   let issue='';
   if(row.description.trim().length<3||row.description.length>maxDescription)issue=w(`Description must contain 3–${maxDescription} characters.`,`يجب أن يحتوي الوصف على ٣ إلى ${maxDescription} حرفاً.`);
   else if(!units.some(u=>u.code===row.unit))issue=w('Choose an approved unit.','اختر وحدة معتمدة.');
   else if(mode==='rfq'&&(!row.quantity.trim()||!Number.isFinite(Number(row.quantity))||Number(row.quantity)<=0))issue=w('Quantity must be greater than zero; remove zero-quantity rows.','يجب أن تكون الكمية أكبر من صفر؛ احذف الصفوف ذات الكمية صفر.');
   else if(mode==='supplier'&&(!row.material_id||Number(row.price)<=0||!Number.isFinite(Number(row.price))))issue=w('Select an existing material and enter a positive price.','اختر مادة موجودة وأدخل سعراً موجباً.');
   else if(mode!=='rfq'&&seen.has(identity))issue=w('Duplicate description and unit in this group.','وصف ووحدة مكرران في هذه المجموعة.');
   if(issue){setError(`${w('Row','الصف')} ${i+1}: ${issue}`);return;}seen.add(identity);
  }
  submitting.current=true;setBusy(true);
  try{if(mode==='rfq'&&rows.some((row,index)=>rows.slice(0,index).some(other=>other.description.trim().toLowerCase()===row.description.trim().toLowerCase()&&other.unit===row.unit&&other.specifications.trim().toLowerCase()===row.specifications.trim().toLowerCase()&&other.quantity===row.quantity)))toast.warning(w('Similar material rows detected. You can keep them as separate requirements.','تم رصد صفوف مواد متشابهة. يمكنك الاحتفاظ بها كمتطلبات منفصلة.'));
  await onSave({main_category_id:main,subcategory_id:sub||null,discipline:discipline||null,rows});setRows([blank()]);setMessage(mode==='rfq'?w('Group added. Save the RFQ to keep these materials.','تمت إضافة المجموعة. احفظ طلب الأسعار للاحتفاظ بهذه المواد.'):w('Group saved.','تم حفظ المجموعة.'));mode==='rfq'?toast.info(w('Material group added to RFQ draft. Save the RFQ to keep it.','تمت إضافة مجموعة المواد إلى مسودة الطلب. احفظ الطلب للاحتفاظ بها.')):toast.success(w('Material group saved successfully.','تم حفظ مجموعة المواد بنجاح.'));if(next==='sub'){setSub('');setSearch('');root.current?.querySelector<HTMLSelectElement>('[data-subcategory]')?.focus();}if(next==='main'){setMain('');setSub('');setSearch('');}}
  catch(cause){setError(cause instanceof Error?cause.message:w('Save failed. Your draft is preserved.','فشل الحفظ. تم الاحتفاظ بالمسودة.'));}
  finally{submitting.current=false;setBusy(false);}
 }
 return <section ref={root} className="grouped-entry" dir={arabic?'rtl':'ltr'} aria-label={w('Grouped material entry','إدخال المواد حسب المجموعة')}>
  <h2>{w('Add materials by category','إضافة المواد حسب الفئة')}</h2><p>{w('Choose the category once, enter its materials, then save and continue to the next group.','اختر الفئة مرة واحدة وأدخل موادها ثم احفظ وانتقل إلى المجموعة التالية.')}</p>
  <fieldset disabled={busy} className="grouped-entry-fields"><div className="form-grid">
   {mode==='master'&&<label className="field">{w('Discipline (optional)','التخصص (اختياري)')}<select value={discipline} onChange={e=>setDiscipline(e.target.value)}><option value="">{w('Unspecified','غير محدد')}</option>{['Civil','Mechanical','Electrical'].map(d=><option key={d}>{d}</option>)}</select></label>}
   <label className="field">{w('Main Category','الفئة الرئيسية')}<select data-maincategory value={main} disabled={rows.some(r=>r.description.trim())} onChange={e=>{setMain(e.target.value);setSub('');setSearch('');}}><option value="">{w('Choose main category','اختر الفئة الرئيسية')}</option>{categories.filter(c=>!c.parent_id).map(c=><option key={c.id} value={c.id}>{label(c)}</option>)}</select></label>
   <label className="field">{w('Subcategory','الفئة الفرعية')}<select data-subcategory value={sub} disabled={!main||rows.some(r=>r.description.trim())} onChange={e=>{setSub(e.target.value);setSearch('');}}><option value="">{w(children.length?'Choose subcategory':'No subcategory','اختر الفئة الفرعية')}</option>{children.map(c=><option key={c.id} value={c.id}>{label(c)}</option>)}</select></label>
  </div><p className="grouped-hierarchy" aria-live="polite">{hierarchy||w('Select a category to begin','اختر فئة للبدء')}</p>
  <label className="field">{w('Search existing materials','البحث في المواد الموجودة')}<input type="search" disabled={!ready} value={search} maxLength={100} onChange={e=>setSearch(e.target.value)}/></label>
  {term&&ready&&<div className="grouped-search"><span role="status">{results.loading?w('Searching…','جارٍ البحث…'):results.error?results.error.message:''}</span>{results.data?.map(m=><Button type="button" variant="outline" key={m.id} onClick={()=>choose(m)}>{arabic&&m.name_ar?m.name_ar:m.name_en} · {m.unit}</Button>)}<div className="live-actions"><Button type="button" variant="ghost" disabled={!offset} onClick={()=>setOffset(Math.max(0,offset-20))}>{w('Previous','السابق')}</Button><Button type="button" variant="ghost" disabled={results.data?.length!==20} onClick={()=>setOffset(offset+20)}>{w('Next','التالي')}</Button></div></div>}
  {rows.map((row,index)=><div className="grouped-material-row" key={row.key}>
   <label className="field">{w('Description','الوصف')} {index+1}<input data-description dir="auto" disabled={!ready||mode==='supplier'} maxLength={mode==='rfq'?4000:250} value={row.description} onChange={e=>update(row.key,{description:e.target.value,material_id:null})}/></label>
   <SearchableSelect label={w('Unit','الوحدة')} disabled={!ready||mode==='supplier'} value={row.unit} onChange={unit=>update(row.key,{unit,material_id:null})} options={units.map(u=>({value:u.code,label:u.code}))}/>
   {mode==='rfq'&&<><label className="field">{w('Quantity','الكمية')}<input type="number" min="0.001" step="0.001" value={row.quantity} onChange={e=>update(row.key,{quantity:e.target.value})}/></label><label className="field">{w('Specification','المواصفات')}<textarea dir="auto" rows={2} maxLength={10000} placeholder={w('e.g. DN600, PN16','مثال: DN600، PN16')} value={row.specifications} onChange={e=>update(row.key,{specifications:e.target.value})}/></label></>}
   {mode==='supplier'&&<label className="field">{w('Unit price (SAR)','سعر الوحدة (ر.س)')}<input type="number" min="0.01" step="0.01" value={row.price} onChange={e=>update(row.key,{price:e.target.value})}/></label>}
   <Button type="button" variant="ghost" aria-label={`${w('Remove row','حذف الصف')} ${index+1}`} onClick={()=>setRows(current=>current.filter(r=>r.key!==row.key))}>{w('Remove','حذف')}</Button>
  </div>)}
  <div className="live-actions"><Button type="button" variant="outline" disabled={!ready||mode==='supplier'} onClick={add}>{w('Add Material Row','إضافة صف مادة')}</Button>{mode==='rfq'&&onImport&&<Button type="button" variant="outline" onClick={onImport}><IconFileSpreadsheet size={18}/>{w('Import Materials from Excel','استيراد المواد من Excel')}</Button>}{mode!=='supplier'&&<Button type="button" variant="outline" disabled={!ready&&!rfqPaste} onClick={()=>setPasteOpen(!pasteOpen)}>{w('Paste Multiple Rows','لصق صفوف متعددة')}</Button>}</div>
  {pasteOpen&&!rfqPaste&&<label className="field">{w('Paste tab-separated Description, Unit'+(mode==='rfq'?', Quantity':''),'الصق الوصف والوحدة'+(mode==='rfq'?' والكمية':'')+' مفصولة بعلامات التبويب')}<textarea value={paste} onChange={e=>setPaste(e.target.value)}/><Button type="button" onClick={pasteRows}>{w('Add pasted rows','إضافة الصفوف الملصقة')}</Button></label>}
  {pasteOpen&&rfqPaste&&<div className="grouped-paste">
   <label className="field">{w('Paste rows copied from Excel or Google Sheets','الصق صفوفاً منسوخة من Excel أو Google Sheets')}<textarea dir="auto" rows={6} value={paste} placeholder={RFQ_MATERIAL_COLUMNS.slice(0,6).map(c=>arabic?c.ar:c.en).join('\t')} onChange={e=>{setPaste(e.target.value);setPreview(null);}}/></label>
   <small>{w('Columns: Main Category, Subcategory, Description, Specification, Unit, Quantity (optional: Discipline, Required Brand). Include the header row, or paste Description, Specification, Unit, Quantity for the selected category.','الأعمدة: الفئة الرئيسية، الفئة الفرعية، الوصف، المواصفات، الوحدة، الكمية (اختياري: التخصص، العلامة التجارية المطلوبة). أدرج صف العناوين، أو الصق الوصف والمواصفات والوحدة والكمية للفئة المحددة.')}</small>
   <div className="live-actions"><Button type="button" variant="outline" disabled={!paste.trim()} onClick={previewPaste}>{w('Preview rows','معاينة الصفوف')}</Button>{preview&&<Button type="button" disabled={!preview.rows.some(r=>!r.issues.length)} onClick={addPreview}>{w(`Add ${preview.rows.filter(r=>!r.issues.length).length} valid rows`,`إضافة ${preview.rows.filter(r=>!r.issues.length).length} صفوف صالحة`)}</Button>}</div>
   {preview?.legacy&&<p className="notice">{w('These rows use the older combined Description / Specification layout. The full text is kept as the description; use the updated template to keep specifications separate.','تستخدم هذه الصفوف التنسيق القديم الذي يجمع الوصف والمواصفات. يُحفظ النص كاملاً كوصف؛ استخدم النموذج المحدّث لفصل المواصفات.')}</p>}
   {preview&&<div className="table-wrap"><table className="data-table grouped-paste-preview"><thead><tr>{[w('Row','الصف'),...RFQ_MATERIAL_COLUMNS.slice(0,6).map(c=>arabic?c.ar:c.en),w('Status','الحالة')].map(label=><th key={label}>{label}</th>)}</tr></thead><tbody>{preview.rows.map(row=><tr key={row.line} className={row.issues.length?'is-invalid':''}><td>{row.line}</td><td dir="auto">{row.main_category||categories.find(c=>c.id===row.main_category_id)?.name_en||'—'}</td><td dir="auto">{row.subcategory||categories.find(c=>c.id===row.subcategory_id)?.name_en||'—'}</td><td dir="auto">{row.description||'—'}</td><td dir="auto" style={{whiteSpace:'pre-wrap'}}>{row.specifications||'—'}</td><td>{row.unit||'—'}{row.unit_original&&row.unit_original.trim().toUpperCase()!==row.unit&&<small> ({row.unit_original})</small>}</td><td>{row.quantity||'—'}</td><td>{row.issues.length?<span role="alert">{row.issues.join('; ')}</span>:<span>{w('Ready','جاهز')}</span>}{row.warnings.map(warning=><small key={warning}>{warning}</small>)}</td></tr>)}</tbody></table></div>}
  </div>}
  <div className="live-actions"><Button type="button" disabled={!ready} onClick={()=>void save('stay')}>{busy?w('Saving…','جارٍ الحفظ…'):w('Save Group','حفظ المجموعة')}</Button><Button type="button" variant="outline" disabled={!ready} onClick={()=>void save('sub')}>{w('Save and Next Subcategory','حفظ ثم الفئة الفرعية التالية')}</Button><Button type="button" variant="outline" disabled={!ready} onClick={()=>void save('main')}>{w('Add Another Main Category','إضافة فئة رئيسية أخرى')}</Button></div>
  </fieldset>
  {error&&<p role="alert" className="notice">{error}</p>}{message&&<p role="status">{message}</p>}
  <small>{w('Draft saved in this browser tab. Save or remove entered rows before changing their category.','تُحفظ المسودة في علامة التبويب هذه. احفظ الصفوف أو احذفها قبل تغيير الفئة.')}</small>
  {onImport&&mode!=='rfq'&&<div className="live-actions">{mode==='master'&&<DownloadAction path="imports/materials/template" filename="materials-template.xlsx" onError={setError}>{w('Download Excel Template','تنزيل قالب Excel')}</DownloadAction>}<Button type="button" variant="outline" onClick={onImport}>{w('Import Excel / CSV','استيراد Excel / CSV')}</Button></div>}
 </section>;
}

export async function saveMasterGroup(group:EntryGroup){
 for(let start=0;start<group.rows.length;start+=30){await api('taxonomy/materials/group',{method:'POST',body:json({...group,rows:group.rows.slice(start,start+30).map(({description,unit})=>({description,unit}))})});}
 window.dispatchEvent(new Event('procura:data-changed'));
}
