"use client";

import {useEffect, useId, useState} from 'react';
import {IconPencil, IconSearch, IconTrash} from '@tabler/icons-react';
import {Button} from '@/components/ui/button';
import {adminConfirm, adminPrompt} from '@/features/shared/admin-confirm';
import {useToast} from '@/features/shared/toast';
import {State} from '@/features/shared/ui';
import {api, json} from '@/lib/api/client';
import {useApi} from '@/lib/api/use-api';
import {useLocale} from '@/lib/locale';
import {Badge, CLASSIFICATION_LABEL, CLASSIFICATION_TONE, Empty, errorText, type Brand, type ProductPage, type ProductRow, Pager} from './shared';

const LIMIT = 10;

/** Brand text input with suggestions from the brand registry (normalized names and aliases). */
export function BrandInput({value, onChange, label, placeholder}: {value: string; onChange: (value: string) => void; label: string; placeholder?: string}) {
  const listId = useId();
  const [options, setOptions] = useState<Brand[]>([]);
  useEffect(() => {
    const term = value.trim();
    if (term.length < 2) { setOptions([]); return; }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      api<Brand[]>(`organizations/admin/brands?q=${encodeURIComponent(term)}&limit=8`, {signal: controller.signal}).then(setOptions).catch(() => {});
    }, 250);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [value]);
  return <>
    <input value={value} onChange={e => onChange(e.target.value)} list={listId} aria-label={label} placeholder={placeholder} maxLength={150}/>
    <datalist id={listId}>{options.map(b => <option key={b.id} value={b.name}>{b.aliases?.length ? b.aliases.join(', ') : undefined}</option>)}</datalist>
  </>;
}

type Draft = {brand: string; model: string; unit: string; specification: string; keywords: string; status: string};

export function ProductsTable({supplierId, refreshKey, categoryId, onCategoryChange, onChanged}: {
  supplierId: string; refreshKey: number; categoryId: string; onCategoryChange: (id: string) => void; onChanged: () => void;
}) {
  const {t, arabic} = useLocale();
  const toast = useToast();
  const [query, setQuery] = useState(''), [debounced, setDebounced] = useState('');
  const [discipline, setDiscipline] = useState(''), [brandId, setBrandId] = useState(''), [status, setStatus] = useState('');
  const [offset, setOffset] = useState(0);
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [editing, setEditing] = useState<{id: string; draft: Draft} | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { const timer = window.setTimeout(() => { setDebounced(query.trim()); setOffset(0); }, 300); return () => window.clearTimeout(timer); }, [query]);
  useEffect(() => { setOffset(0); setChecked(new Set()); }, [categoryId]);
  const params = new URLSearchParams({limit: String(LIMIT), offset: String(offset)});
  if (debounced) params.set('q', debounced);
  if (discipline) params.set('discipline', discipline);
  if (categoryId) params.set('category_id', categoryId);
  if (brandId) params.set('brand_id', brandId);
  if (status) params.set('status', status);
  const base = `organizations/admin/suppliers/${supplierId}/catalog/products`;
  const page = useApi<ProductPage>(`${base}?${params}`, {keepPreviousData: true});
  const {reload} = page;
  useEffect(() => { if (refreshKey) reload(); }, [refreshKey, reload]);
  const rows = page.data?.items || [];
  const allOnPage = rows.length > 0 && rows.every(r => checked.has(r.id));

  async function run(label: string, action: () => Promise<unknown>) {
    setBusy(true); setError('');
    try { await action(); toast.success(t(label)); setChecked(new Set()); reload(); onChanged(); }
    catch (e) { setError(errorText(e, t('Could not save products'))); }
    finally { setBusy(false); }
  }
  async function removeIds(ids: string[]) {
    if (!ids.length || !(await adminConfirm(`${t('Remove')} ${ids.length} ${t('products from this supplier? Material Master, prices and other suppliers are not changed.')}`))) return;
    await run('Products removed', () => api(`${base}/remove`, {method: 'POST', body: json({ids})}));
  }
  async function bulkBrand() {
    const ids = [...checked].filter(id => !id.startsWith('link:'));
    if (!ids.length) { setError(t('Choose saved products (not capability links) to set a brand')); return; }
    const name = await adminPrompt(t('Brand for the selected products'));
    if (!name?.trim()) return;
    await run('Brand assigned', async () => {
      const result = await api<{updated: number; skipped: number}>(`${base}/bulk-update`, {method: 'POST', body: json({ids, brand_name: name.trim()})});
      if (result.skipped) toast.info(t('Some products were skipped'), `${result.skipped} ${t('already offered with this brand and model')}`);
    });
  }
  async function bulkStatus(value: 'active' | 'inactive') {
    const ids = [...checked].filter(id => !id.startsWith('link:'));
    if (ids.length) await run('Products updated', () => api(`${base}/bulk-update`, {method: 'POST', body: json({ids, status: value})}));
  }
  function startEdit(row: ProductRow) {
    setEditing({id: row.id, draft: {brand: row.brand || '', model: row.model || '', unit: row.unit || '', specification: row.specification || '', keywords: row.keywords || '', status: row.status === 'inactive' ? 'inactive' : 'active'}});
  }
  async function saveEdit(row: ProductRow) {
    if (!editing) return;
    const d = editing.draft;
    const body: Record<string, unknown> = {model: d.model, unit: d.unit, specification: d.specification, keywords: d.keywords, status: d.status};
    if (d.brand.trim()) body.brand_name = d.brand.trim(); else body.clear_brand = true;
    await run('Product updated', () => api(`${base}/${encodeURIComponent(row.id)}`, {method: 'PATCH', body: json(body)}));
    setEditing(null);
  }
  const patch = (next: Partial<Draft>) => setEditing(e => e ? {...e, draft: {...e.draft, ...next}} : e);
  const facets = page.data?.facets;

  return <div className="sc-products">
    <div className="sd-toolbar">
      <label className="sd-search"><IconSearch size={16} aria-hidden/><input value={query} onChange={e => setQuery(e.target.value)} placeholder={t('Search description, brand, model or category')} aria-label={t('Search products')}/></label>
      <select value={discipline} onChange={e => { setDiscipline(e.target.value); setOffset(0); }} aria-label={t('Discipline')}><option value="">{t('All disciplines')}</option>{(facets?.disciplines || []).map(d => <option key={d} value={d}>{t(d)}</option>)}</select>
      <select value={categoryId} onChange={e => onCategoryChange(e.target.value)} aria-label={t('Category')}><option value="">{t('All categories')}</option>{(facets?.categories || []).map(c => <option key={c.id} value={c.id}>{c.subcategory ? `${c.main_category} / ${c.subcategory}` : c.main_category}</option>)}</select>
      <select value={brandId} onChange={e => { setBrandId(e.target.value); setOffset(0); }} aria-label={t('Brand')}><option value="">{t('All brands')}</option>{(facets?.brands || []).map(b => <option key={b.id} value={b.id}>{b.name}</option>)}</select>
      <select value={status} onChange={e => { setStatus(e.target.value); setOffset(0); }} aria-label={t('Product status')}><option value="">{t('All statuses')}</option><option value="active">{t('Active')}</option><option value="inactive">{t('Inactive')}</option><option value="material_archived">{t('Archived in Material Master')}</option></select>
    </div>
    {checked.size > 0 && <div className="sc-bulkbar" role="region" aria-label={t('Bulk actions')}>
      <strong>{checked.size} {t('selected')}</strong>
      <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void bulkBrand()}>{t('Set brand')}</Button>
      <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void bulkStatus('active')}>{t('Activate')}</Button>
      <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void bulkStatus('inactive')}>{t('Deactivate')}</Button>
      <Button type="button" size="sm" variant="ghost" className="sd-danger" disabled={busy} onClick={() => void removeIds([...checked])}><IconTrash size={15}/>{t('Remove')}</Button>
      <Button type="button" size="sm" variant="ghost" onClick={() => setChecked(new Set())}>{t('Clear selection')}</Button>
    </div>}
    {error && <p className="notice warn" role="alert">{error}</p>}
    <State loading={page.loading && !page.data} error={page.error} retry={reload}/>
    {page.data && (rows.length ? <div className="sd-table sc-table" aria-busy={page.loading}>
      <table>
        <thead><tr>
          <th scope="col" className="sc-check"><input type="checkbox" aria-label={t('Select all on this page')} checked={allOnPage} onChange={e => setChecked(current => { const next = new Set(current); for (const r of rows) { if (e.target.checked) next.add(r.id); else next.delete(r.id); } return next; })}/></th>
          {['Discipline', 'Main category', 'Subcategory', 'Product description', 'Brand', 'Model', 'Unit', 'Status', 'Actions'].map(h => <th key={h} scope="col">{t(h)}</th>)}
        </tr></thead>
        <tbody>{rows.map(row => {
          const isEditing = editing?.id === row.id;
          return [<tr key={row.id} className={isEditing ? 'sc-editing' : undefined}>
            <td className="sc-check"><input type="checkbox" aria-label={`${t('Select')} ${row.description}`} checked={checked.has(row.id)} onChange={e => setChecked(current => { const next = new Set(current); if (e.target.checked) next.add(row.id); else next.delete(row.id); return next; })}/></td>
            <td>{row.discipline ? t(row.discipline) : '—'}</td>
            <td>{(arabic && row.main_category_ar) || row.main_category || '—'}</td>
            <td>{(arabic && row.subcategory_ar) || row.subcategory || '—'}</td>
            <td><span className="sc-desc">{(arabic && row.description_ar) || row.description}</span>
              {row.kind === 'capability_link' && <small className="sd-muted sc-block">{t('Linked through category capability')}</small>}
              {row.contacts.length > 0 && <small className="sd-muted sc-block">{t('Contacts')}: {row.contacts.map(c => c.name).join(', ')}</small>}</td>
            <td>{row.brand || '—'}</td><td>{row.model || '—'}</td><td>{row.unit || '—'}</td>
            <td><Badge tone={CLASSIFICATION_TONE[row.status] || 'neutral'}>{t(CLASSIFICATION_LABEL[row.status] || row.status)}</Badge></td>
            <td><span className="sd-row-actions">
              <Button type="button" size="sm" variant="ghost" aria-label={`${t('Edit')} ${row.description}`} disabled={busy} onClick={() => isEditing ? setEditing(null) : startEdit(row)}><IconPencil size={15}/></Button>
              <Button type="button" size="sm" variant="ghost" className="sd-danger" aria-label={`${t('Remove')} ${row.description}`} disabled={busy} onClick={() => void removeIds([row.id])}><IconTrash size={15}/></Button>
            </span></td>
          </tr>, isEditing ? <tr key={`${row.id}-edit`} className="sc-edit-row"><td colSpan={10}>
            <div className="sc-edit-grid">
              <label className="field">{t('Brand')}<BrandInput value={editing.draft.brand} onChange={brand => patch({brand})} label={t('Brand')} placeholder={t('Search or type a brand')}/></label>
              <label className="field">{t('Model')}<input value={editing.draft.model} maxLength={150} onChange={e => patch({model: e.target.value})}/></label>
              <label className="field">{t('Unit')}<input value={editing.draft.unit} maxLength={30} onChange={e => patch({unit: e.target.value})}/></label>
              <label className="field">{t('Status')}<select value={editing.draft.status} onChange={e => patch({status: e.target.value})}><option value="active">{t('Active')}</option><option value="inactive">{t('Inactive')}</option></select></label>
              <label className="field sd-span">{t('Specification')}<textarea rows={2} value={editing.draft.specification} maxLength={4000} onChange={e => patch({specification: e.target.value})}/></label>
              <label className="field sd-span">{t('Matching keywords (optional, advanced)')}<input value={editing.draft.keywords} maxLength={1000} onChange={e => patch({keywords: e.target.value})} placeholder={t('Separate with semicolons')}/></label>
            </div>
            {row.kind === 'capability_link' && <p className="sd-muted">{t('Saving records this capability link as a supplier product.')}</p>}
            <div className="sc-actions"><Button type="button" variant="outline" size="sm" onClick={() => setEditing(null)}>{t('Cancel')}</Button><Button type="button" size="sm" disabled={busy} onClick={() => void saveEdit(row)}>{busy ? t('Saving...') : t('Save')}</Button></div>
          </td></tr> : null];
        })}</tbody>
      </table>
    </div> : <Empty title={debounced || discipline || categoryId || brandId || status ? t('No products match these filters') : t('No products yet')} hint={t('Add existing products, enter new ones or import an Excel file.')}/>)}
    {page.data && <Pager total={page.data.total} offset={offset} limit={LIMIT} onChange={setOffset}/>}
  </div>;
}
