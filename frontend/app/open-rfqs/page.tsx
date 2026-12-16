"use client";

import Link from 'next/link';
import {useEffect, useState} from 'react';
import {useLocaleCore} from '@/lib/locale-core';
import {MarketingHeader, MarketingCTA} from '@/features/marketing/chrome';
import {MarketingFooterServer} from '@/features/marketing/footer';
import {marketingFont} from '@/features/marketing/fonts';

type Opportunity={reference:string;title:string;city:string;published_at:string|null;deadline:string;item_count:number};
type Results={items:Opportunity[];total:number;page:number;limit:number};
const api='/api/backend/public/rfqs';

export default function OpenRFQsPage(){
 const {arabic}=useLocaleCore();const locale=arabic?'ar':'en';const [data,setData]=useState<Results>();const [stats,setStats]=useState<Record<string,unknown>>({});const [query,setQuery]=useState('');const [term,setTerm]=useState('');const [page,setPage]=useState(1);const [discipline,setDiscipline]=useState('');
 useEffect(()=>{const timer=setTimeout(()=>setTerm(query),250);return()=>clearTimeout(timer)},[query]);
 useEffect(()=>{const params=new URLSearchParams({page:String(page),limit:'20',sort:'newest'});if(term)params.set('q',term);if(discipline)params.set('discipline',discipline);fetch(`${api}?${params}`).then(r=>r.ok?r.json():null).then(setData);},[page,term,discipline]);
 useEffect(()=>{fetch(`${api}/stats`).then(r=>r.ok?r.json():null).then(setStats)},[]);
 const t=(en:string,ar:string)=>arabic?ar:en;
 return <div className={`procura-marketing ${marketingFont.variable}`} lang={locale} dir={arabic?'rtl':'ltr'}><MarketingHeader locale={locale}/><main className="pm-container" style={{paddingBlock:'48px 80px'}}>
 <span className="pm-eyebrow">{t('SUPPLIER OPPORTUNITIES','فرص الموردين')}</span><h1>{t('Open RFQs','طلبات عروض الأسعار المفتوحة')}</h1><p>{t('Explore real buyer requirements and submit quotations through your supplier account.','اكتشف متطلبات المشترين الفعلية وقدّم عروض الأسعار من خلال حساب المورد.')}</p>
 <div className="pm-industry-tabs" style={{marginBlock:'24px'}}>{[t('Open RFQs','الطلبات المفتوحة'),t('Open RFQ Items','بنود الطلبات'),t('Civil','مدني'),t('Electrical','كهربائي'),t('Mechanical','ميكانيكي')].map((label,i)=><article className="pm-industry-card" key={label}><small>{label}</small><h2>{i===0?stats.total_open_rfqs as number||0:i===1?stats.open_rfq_items as number||0:(stats.disciplines as Record<string,number>|undefined)?.[['civil','electrical','mechanical'][i-2]]||0}</h2></article>)}</div>
 <div className="pm-industry-tools"><input aria-label={t('Search RFQs','ابحث في الطلبات')} value={query} onChange={e=>{setQuery(e.target.value);setPage(1)}} placeholder={t('Search reference or title','ابحث بالمرجع أو العنوان')}/><div className="pm-industry-tabs">{['', 'Civil','Electrical','Mechanical'].map(d=><button key={d} type="button" aria-pressed={discipline===d} onClick={()=>{setDiscipline(d);setPage(1)}}>{d||t('All disciplines','كل التخصصات')}</button>)}</div></div>
 {data?.items.length?<div className="pm-industry-grid">{data.items.map(r=><article className="pm-industry-card" key={r.reference}><span className="pm-eyebrow">{r.reference} · {t('Open for Quotations','مفتوح لاستقبال العروض')}</span><h2>{r.title}</h2><p>{r.city} · {r.item_count} {t('items','بنود')}</p><p>{t('Deadline','الموعد النهائي')}: {new Date(r.deadline).toLocaleString(locale)}</p><div className="pm-industry-tabs"><Link className="pm-text-link" href={`/open-rfqs/${encodeURIComponent(r.reference)}?lang=${locale}`}>{t('View Details','عرض التفاصيل')}</Link><Link className="pm-button" href={`/register?role=supplier&returnTo=${encodeURIComponent(`/open-rfqs/${r.reference}`)}`}>{t('Submit a Quotation','تقديم عرض سعر')}</Link></div></article>)}</div>:<p>{t('No public open RFQs are available right now.','لا توجد طلبات عامة مفتوحة حالياً.')}</p>}
 {data&&<nav className="pm-industry-pagination"><button disabled={page<=1} onClick={()=>setPage(page-1)}>{t('Previous','السابق')}</button><span>{page} / {Math.max(1,Math.ceil(data.total/data.limit))}</span><button disabled={page>=Math.ceil(data.total/data.limit)} onClick={()=>setPage(page+1)}>{t('Next','التالي')}</button></nav>}
 </main><MarketingFooterServer locale={locale}/></div>
}
