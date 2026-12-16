"use client";
import '@/app/industries.css';

import {useEffect, useState} from 'react';
import Link from 'next/link';
import {IconArrowRight, IconBolt, IconBuilding, IconSettings} from '@tabler/icons-react';
import {useApi} from '@/lib/api/use-api';
import {useLocaleCore as useLocale} from '@/lib/locale-core';
import {MarketingCTA} from './chrome';
import type {Schemas} from '@/lib/api/generated/schema';

type Products = {items:{id:string;name:string;name_ar:string;description:string;unit:string|null;category:string;discipline:string;supplier_id:string;supplier_name:string;supplier_city:string|null;verified:boolean;price_visibility:string}[];total:number;page:number;limit:number};
const supported = ['Civil', 'Electrical', 'Mechanical'];

type Card = Schemas['IndustryCategoryCard'];
type Material = Schemas['MaterialOut'];

export function IndustryCatalog({initialDiscipline='Civil'}: {initialDiscipline?: string}) {
  const {arabic} = useLocale();
  const locale = arabic ? 'ar' : 'en';
  const text = (en: string, ar: string) => arabic ? ar : en;
  const [discipline, setDiscipline] = useState(supported.includes(initialDiscipline) ? initialDiscipline : 'Civil');
  const [input, setInput] = useState('');
  const [term, setTerm] = useState('');
  const [page, setPage] = useState(1);
  useEffect(() => {
    const timer = window.setTimeout(() => {setTerm(input.trim()); setPage(1);}, 250);
    return () => window.clearTimeout(timer);
  }, [input]);
  useEffect(() => {
    const url = new URL(window.location.href);
    url.searchParams.set('discipline', discipline);
    window.history.replaceState(null, '', url);
  }, [discipline]);
  const params=new URLSearchParams({q:term,page:String(page),limit:'20',discipline});
  const result = useApi<Products>(`directory/products?${params}`);
  const products = result.data?.items || [];
  const icon = discipline === 'Electrical' ? <IconBolt size={21}/> : discipline === 'Mechanical' ? <IconSettings size={21}/> : <IconBuilding size={21}/>;
  const clear = () => {setInput(''); setTerm(''); setPage(1); setDiscipline('Civil');};
  return <div className="pm-industry" aria-busy={result.loading}>
    <section className="pm-industry-tools" aria-label={text('Find materials by industry', 'ابحث عن المواد حسب القطاع')}>
      <label className="pm-industry-search"><span className="sr-only">{text('Search materials, categories or products', 'ابحث عن المواد أو الفئات أو المنتجات')}</span>
        <input type="search" maxLength={100} value={input} onChange={event => setInput(event.target.value)} placeholder={text('Search materials, categories or products...', 'ابحث عن المواد أو الفئات أو المنتجات...')}/>
      </label>
      <div className="pm-industry-tabs" role="group" aria-label={text('Select a discipline', 'اختر التخصص')}>
        {supported.map(name => {
          const label = name;
          const Icon = name === 'Electrical' ? IconBolt : name === 'Mechanical' ? IconSettings : IconBuilding;
          return <button type="button" key={name} aria-pressed={discipline === name} className={discipline === name ? 'is-active' : ''} onClick={() => {setDiscipline(name);setPage(1);}}>
            <Icon size={19}/><span>{label}</span>
          </button>;
        })}
      </div>
      <div className="pm-industry-results" role="status" aria-live="polite">
        <span>{result.loading ? text('Loading supplier offers…', 'جارٍ تحميل عروض الموردين…') : `${result.data?.total ?? 0} ${text('supplier-listed products', 'منتجات مدرجة من الموردين')}`}</span>
        {(input || discipline !== 'Civil') && <button type="button" onClick={clear}>{text('Clear filters', 'مسح عوامل التصفية')}</button>}
      </div>
    </section>

    {result.error ? <div className="pm-industry-state" role="alert"><h2>{text('Supplier offers could not be loaded', 'تعذر تحميل عروض الموردين')}</h2><p>{text('Try again in a moment.', 'يرجى المحاولة مرة أخرى.')}</p><button type="button" onClick={result.reload}>{text('Retry', 'إعادة المحاولة')}</button></div>
      : result.loading && !result.data ? <div className="pm-industry-grid" aria-hidden="true">{[0,1,2].map(item => <div className="pm-industry-card pm-industry-skeleton" key={item}><i/><i/><i/><i/></div>)}</div>
      : !products.length ? <div className="pm-industry-state"><span>{icon}</span><h2>{text('No supplier-listed products yet', 'لا توجد منتجات مدرجة من الموردين حالياً')}</h2><p>{text('Published products will appear here when verified suppliers list them.', 'ستظهر المنتجات المنشورة هنا عند إدراجها من موردين موثّقين.')}</p></div>
      : <div className="pm-industry-grid">{products.map(product=><article className="pm-industry-card" key={product.id}><span className="pm-eyebrow">{product.category}</span><h2>{arabic&&product.name_ar?product.name_ar:product.name}</h2><p>{product.description}</p>{product.unit&&<small>{text('Unit','الوحدة')}: {product.unit}</small>}<p>{text('Supplier','المورد')}: {product.supplier_name} · {product.supplier_city||''} · {text('Verified','موثّق')}</p><p>{text('Price on request','السعر عند الطلب')}</p><Link className="pm-industry-explore" href={`/suppliers/${product.supplier_id}`}>{text('View Supplier','عرض المورد')}<IconArrowRight className="pm-arrow" size={18}/></Link></article>)}</div>}
    {result.data && result.data.total > result.data.limit && <nav className="pm-industry-pagination" aria-label={text('Product pages', 'صفحات المنتجات')}>
      <button type="button" disabled={page <= 1 || result.loading} onClick={() => setPage(value => value - 1)}>{text('Previous', 'السابق')}</button><span>{page} / {Math.ceil(result.data.total / result.data.limit)}</span>
      <button type="button" disabled={page >= Math.ceil(result.data.total / result.data.limit) || result.loading} onClick={() => setPage(value => value + 1)}>{text('Next', 'التالي')}</button>
    </nav>}
    <section className="pm-industry-cta"><div><span>{text('Start your next procurement search', 'ابدأ بحثك عن متطلبات مشروعك')}</span><h2>{text('Find suppliers for your material requirements.', 'اعثر على موردين لمتطلبات المواد الخاصة بك.')}</h2><p>{text('Explore relevant suppliers by the same Material Master categories.', 'استكشف الموردين ذوي الصلة حسب فئات دليل المواد.')}</p></div><MarketingCTA role="buyer">{text('Create an RFQ', 'إنشاء طلب عرض سعر')}</MarketingCTA></section>
  </div>;
}
