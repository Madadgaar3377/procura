"use client";

import {useCallback, useMemo, useState} from 'react';
import {IconDatabase, IconFileSpreadsheet, IconPencilPlus} from '@tabler/icons-react';
import {Button} from '@/components/ui/button';
import {useApi} from '@/lib/api/use-api';
import {useLocale} from '@/lib/locale';
import {ManualEntry, MaterialMasterAdd} from './add-products';
import {BrandPartners} from './brand-partners';
import {ProductImport} from './product-import';
import {ProductsTable} from './products-table';
import {type CategoryTree, leafOptions, type Selection} from './shared';

type KeywordGroup = {category_id: string; discipline: string | null; main_category: string | null; subcategory: string | null;
  category_terms: string[]; product_terms: string[]; brands: string[]; models: string[]; manual_keywords: string[]};
type Panel = '' | 'master' | 'manual' | 'import';

/** Supplier-specific Products & Brands: three entry methods, product table and brand partners. */
export function ProductsBrands({supplierId, onChanged}: {supplierId: string; onChanged?: () => void}) {
  const {t} = useLocale();
  const tree = useApi<CategoryTree>('organizations/admin/supplier-catalog/category-tree', {staleTimeMs: 300000});
  const selection = useApi<Selection>(`organizations/admin/suppliers/${supplierId}/capability-selection`);
  const [panel, setPanel] = useState<Panel>('');
  const [category, setCategory] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [showKeywords, setShowKeywords] = useState(false);
  const keywords = useApi<{groups: KeywordGroup[]}>(showKeywords ? `organizations/admin/suppliers/${supplierId}/catalog/keywords` : null);
  const selected = useMemo(() => new Set(selection.data?.category_ids || []), [selection.data]);
  const leaves = useMemo(() => leafOptions(tree.data, selected), [tree.data, selected]);
  const allLeaves = useMemo(() => leafOptions(tree.data), [tree.data]);
  const counts = selection.data?.product_counts || {};
  const {reload: reloadSelection} = selection;
  const {reload: reloadKeywords} = keywords;
  const changed = useCallback(() => {
    setRefresh(n => n + 1); reloadSelection(); if (showKeywords) reloadKeywords(); onChanged?.();
    window.dispatchEvent(new Event('procura:data-changed'));
  }, [reloadSelection, reloadKeywords, showKeywords, onChanged]);

  const methods: [Panel, string, typeof IconDatabase][] = [['master', 'Add from Material Master', IconDatabase], ['manual', 'Add manually', IconPencilPlus], ['import', 'Import Products', IconFileSpreadsheet]];
  return <div className="sc-products-brands">
    <section className="sd-section">
      <header><h3>{t('Capability categories')}</h3><span className="sd-muted">{leaves.length} {t('categories')}</span></header>
      {leaves.length ? <div className="sc-cat-chips" role="group" aria-label={t('Filter products by category')}>
        <button type="button" className={!category ? 'active' : ''} aria-pressed={!category} onClick={() => setCategory('')}>{t('All')}</button>
        {leaves.map(l => <button type="button" key={l.id} className={category === l.id ? 'active' : ''} aria-pressed={category === l.id} onClick={() => setCategory(category === l.id ? '' : l.id)}>
          <span>{l.sub || l.main}</span><small>{t(l.discipline)} · {counts[l.id] || 0}</small>
        </button>)}
      </div> : <p className="sd-muted">{t('No capability categories selected yet. Choose them in Categories & Capabilities.')}</p>}
    </section>
    <section className="sd-section">
      <header><h3>{t('Products')}</h3><span className="sc-actions">{methods.map(([key, label, Icon]) =>
        <Button key={key} type="button" size="sm" variant={panel === key ? 'default' : 'outline'} aria-expanded={panel === key} onClick={() => setPanel(panel === key ? '' : key)}><Icon size={15}/>{t(label)}</Button>)}</span></header>
      {panel === 'master' && <MaterialMasterAdd supplierId={supplierId} leaves={leaves} defaultCategory={category} onDone={changed}/>}
      {panel === 'manual' && <ManualEntry supplierId={supplierId} leaves={leaves} defaultCategory={category} onDone={changed}/>}
      {panel === 'import' && <ProductImport supplierId={supplierId} allLeaves={allLeaves} onDone={changed}/>}
      <ProductsTable supplierId={supplierId} refreshKey={refresh} categoryId={category} onCategoryChange={setCategory} onChanged={changed}/>
    </section>
    <BrandPartners supplierId={supplierId} leaves={leaves} refreshKey={refresh} onChanged={changed}/>
    <details className="sd-tree sc-keywords" onToggle={e => setShowKeywords((e.currentTarget as HTMLDetailsElement).open)}>
      <summary><span>{t('Matching keywords (automatic)')}</span><small>{t('Derived from categories, products, brands and models')}</small></summary>
      <div className="sd-sub-body">
        <p className="sd-muted">{t('These keywords are generated automatically and used by RFQ matching. Manual keywords are optional and can be edited in Categories & Capabilities.')}</p>
        {keywords.data?.groups.map(group => <div key={group.category_id} className="sc-keyword-group">
          <strong>{[group.discipline && t(group.discipline), group.main_category, group.subcategory].filter(Boolean).join(' / ')}</strong>
          <ul className="sd-chips">{[...group.category_terms, ...group.product_terms, ...group.brands, ...group.models].slice(0, 40).map(term => <li key={term}>{term}</li>)}</ul>
          {group.manual_keywords.length > 0 && <small className="sd-muted">{t('Manual')}: {group.manual_keywords.join(', ')}</small>}
        </div>)}
        {keywords.data && !keywords.data.groups.length && <p className="sd-muted">{t('No capability categories yet')}</p>}
      </div>
    </details>
  </div>;
}
