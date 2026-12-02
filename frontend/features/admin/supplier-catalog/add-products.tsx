"use client";

import {useEffect, useState} from 'react';
import {IconPlus, IconSearch, IconTrash} from '@tabler/icons-react';
import {Button} from '@/components/ui/button';
import {useToast} from '@/features/shared/toast';
import {api, json} from '@/lib/api/client';
import {useLocale} from '@/lib/locale';
import {BrandInput} from './products-table';
import {Badge, CLASSIFICATION_LABEL, CLASSIFICATION_TONE, Empty, errorText, type Classification, type LeafOption} from './shared';

type MaterialOption = {id: string; name_en: string; name_ar?: string; unit?: string; code?: string};
type SaveResult = {items: {index: number; result: string; message: string; classification: string}[]; summary: Record<string, number>};

function summaryText(t: (v: string) => string, summary: Record<string, number>) {
  return Object.entries(summary).map(([key, value]) => `${value} ${t(CLASSIFICATION_LABEL[key] || key).toLocaleLowerCase()}`).join(' · ');
}

function categoryFields(leaf: LeafOption | undefined) {
  if (!leaf) return {};
  return leaf.sub ? {main_category_id: leaf.mainId, subcategory_id: leaf.id} : {main_category_id: leaf.id};
}

/* ------------------------------------------------------------------ 1. existing Material Master products */

export function MaterialMasterAdd({supplierId, leaves, defaultCategory, onDone}: {supplierId: string; leaves: LeafOption[]; defaultCategory: string; onDone: () => void}) {
  const {t, arabic} = useLocale();
  const toast = useToast();
  const [category, setCategory] = useState(defaultCategory || leaves[0]?.id || '');
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<MaterialOption[]>([]);
  const [picked, setPicked] = useState<Map<string, MaterialOption>>(new Map());
  const [brand, setBrand] = useState(''), [model, setModel] = useState('');
  const [loading, setLoading] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const [offset, setOffset] = useState(0), [more, setMore] = useState(false);
  useEffect(() => { if (defaultCategory) setCategory(defaultCategory); }, [defaultCategory]);
  useEffect(() => {
    if (!category) { setResults([]); return; }
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      setLoading(true);
      try {
        const params = new URLSearchParams({category_id: category, limit: '26', offset: String(offset)});
        if (query.trim()) { params.set('q', query.trim()); params.set('autocomplete', 'true'); }
        const rows = await api<MaterialOption[]>(`taxonomy/materials?${params}`, {signal: controller.signal});
        setMore(rows.length > 25); setResults(rows.slice(0, 25));
      } catch { if (!controller.signal.aborted) setResults([]); }
      finally { if (!controller.signal.aborted) setLoading(false); }
    }, 250);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [category, query, offset]);

  async function add() {
    if (!picked.size) return;
    setBusy(true); setError('');
    try {
      const result = await api<SaveResult>(`organizations/admin/suppliers/${supplierId}/catalog/products/link`,
        {method: 'POST', body: json({material_ids: [...picked.keys()], brand_name: brand.trim() || null, model: model.trim()})});
      toast.success(t('Products added'), summaryText(t, result.summary));
      setPicked(new Map()); onDone();
    } catch (e) { setError(errorText(e, t('Could not add products'))); }
    finally { setBusy(false); }
  }
  const allPicked = results.length > 0 && results.every(r => picked.has(r.id));
  return <div className="sc-panel">
    <p className="sd-muted">{t('Choose products already in Material Master. They are linked to this supplier without creating new master records.')}</p>
    {!leaves.length ? <Empty title={t('Select capability categories first')} hint={t('Products are organized by the supplier capability categories.')}/> : <>
      <div className="sd-toolbar">
        <select value={category} onChange={e => { setCategory(e.target.value); setOffset(0); }} aria-label={t('Category')}>{leaves.map(l => <option key={l.id} value={l.id}>{t(l.discipline)} · {l.label}</option>)}</select>
        <label className="sd-search"><IconSearch size={16} aria-hidden/><input value={query} onChange={e => { setQuery(e.target.value); setOffset(0); }} placeholder={t('Search Material Master in this category')} aria-label={t('Search Material Master')}/></label>
      </div>
      <div className="sc-pick-list" aria-busy={loading}>
        {results.length > 0 && <label className="sc-pick sc-pick-all"><input type="checkbox" checked={allPicked} onChange={e => setPicked(current => { const next = new Map(current); for (const r of results) { if (e.target.checked) next.set(r.id, r); else next.delete(r.id); } return next; })}/>{t('Select all on this page')}</label>}
        {results.map(m => <label className="sc-pick" key={m.id}>
          <input type="checkbox" checked={picked.has(m.id)} onChange={e => setPicked(current => { const next = new Map(current); if (e.target.checked) next.set(m.id, m); else next.delete(m.id); return next; })}/>
          <span>{(arabic && m.name_ar) || m.name_en}</span>{m.unit && <small className="sd-muted">{m.unit}</small>}
        </label>)}
        {!loading && !results.length && <p className="sd-muted">{t('No Material Master products found in this category')}</p>}
      </div>
      {(offset > 0 || more) && <div className="sd-pager"><Button type="button" size="sm" variant="outline" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 25))}>{t('Previous')}</Button><Button type="button" size="sm" variant="outline" disabled={!more} onClick={() => setOffset(offset + 25)}>{t('Next')}</Button></div>}
      <div className="sc-edit-grid">
        <label className="field">{t('Brand (optional)')}<BrandInput value={brand} onChange={setBrand} label={t('Brand')} placeholder={t('Search or type a brand')}/></label>
        <label className="field">{t('Model (optional)')}<input value={model} maxLength={150} onChange={e => setModel(e.target.value)}/></label>
      </div>
      {error && <p className="notice warn" role="alert">{error}</p>}
      <div className="sc-actions"><span className="sd-muted">{picked.size} {t('selected')}</span><Button type="button" disabled={busy || !picked.size} onClick={() => void add()}>{busy ? t('Saving...') : t('Add selected products')}</Button></div>
    </>}
  </div>;
}

/* ------------------------------------------------------------------ 2. manual / bulk entry */

type ManualRow = {key: number; category: string; description: string; brand: string; model: string; unit: string; specification: string;
  check?: Classification; decision: string; result?: string; message?: string};
let rowKey = 0;
const blank = (category: string): ManualRow => ({key: ++rowKey, category, description: '', brand: '', model: '', unit: '', specification: '', decision: 'auto'});

export function ManualEntry({supplierId, leaves, defaultCategory, onDone}: {supplierId: string; leaves: LeafOption[]; defaultCategory: string; onDone: () => void}) {
  const {t} = useLocale();
  const toast = useToast();
  const fallback = defaultCategory || leaves[0]?.id || '';
  const [rows, setRows] = useState<ManualRow[]>(() => [blank(fallback)]);
  const [paste, setPaste] = useState('');
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const byId = new Map(leaves.map(l => [l.id, l]));
  const update = (key: number, next: Partial<ManualRow>) => setRows(current => current.map(r => r.key === key ? {...r, ...next, ...(('description' in next || 'category' in next || 'brand' in next || 'model' in next || 'unit' in next) ? {check: undefined, result: undefined} : {})} : r));
  const filled = rows.filter(r => r.description.trim());
  const payload = () => filled.map(r => ({...categoryFields(byId.get(r.category)), description: r.description.trim(), brand: r.brand.trim(), model: r.model.trim(),
    unit: r.unit.trim(), specification: r.specification.trim(), decision: r.decision === 'auto' ? null : r.decision}));

  function addPasted() {
    const lines = paste.split(/\r?\n/).map(l => l.trim()).filter(Boolean).slice(0, 200);
    if (!lines.length) return;
    const parsed = lines.map(line => {
      const [description = '', brand = '', model = '', unit = ''] = line.split(/\t|\s\|\s|\|/).map(v => v.trim());
      return {...blank(fallback), description, brand, model, unit};
    });
    setRows(current => [...current.filter(r => r.description.trim()), ...parsed]);
    setPaste('');
  }
  async function preview() {
    if (!filled.length) return;
    setBusy(true); setError('');
    try {
      const result = await api<{items: (Classification & {index: number})[]}>(`organizations/admin/suppliers/${supplierId}/catalog/products/preview`, {method: 'POST', body: json({rows: payload()})});
      setRows(current => { const keys = current.filter(r => r.description.trim()).map(r => r.key); return current.map(r => { const i = keys.indexOf(r.key); return i >= 0 ? {...r, check: result.items[i]} : r; }); });
    } catch (e) { setError(errorText(e, t('Could not check products'))); }
    finally { setBusy(false); }
  }
  async function save() {
    if (!filled.length) return;
    setBusy(true); setError('');
    try {
      const result = await api<SaveResult>(`organizations/admin/suppliers/${supplierId}/catalog/products/bulk`, {method: 'POST', body: json({rows: payload()})});
      const keys = filled.map(r => r.key);
      const done = new Set(result.items.filter(i => ['linked', 'created', 'already_assigned'].includes(i.result)).map(i => keys[i.index]));
      setRows(current => {
        const rest = current.map(r => { const i = keys.indexOf(r.key); return i >= 0 ? {...r, result: result.items[i].result, message: result.items[i].message} : r; }).filter(r => !done.has(r.key));
        return rest.length ? rest : [blank(fallback)];
      });
      toast.success(t('Products saved'), summaryText(t, result.summary));
      onDone();
    } catch (e) { setError(errorText(e, t('Could not save products'))); }
    finally { setBusy(false); }
  }
  if (!leaves.length) return <Empty title={t('Select capability categories first')} hint={t('New products are created under the supplier capability categories.')}/>;
  return <div className="sc-panel">
    <p className="sd-muted">{t('Enter one product per row. Existing Material Master products are linked automatically; new ones are created under the chosen category.')}</p>
    <div className="sd-table sc-table sc-entry"><table>
      <thead><tr>{['Category', 'Product description', 'Brand', 'Model', 'Unit', 'Check', ''].map(h => <th key={h} scope="col">{h ? t(h) : <span className="sr-only">{t('Actions')}</span>}</th>)}</tr></thead>
      <tbody>{rows.map(row => <tr key={row.key}>
        <td><select value={row.category} onChange={e => update(row.key, {category: e.target.value})} aria-label={t('Category')}>{leaves.map(l => <option key={l.id} value={l.id}>{l.label}</option>)}</select></td>
        <td><input value={row.description} maxLength={250} onChange={e => update(row.key, {description: e.target.value})} aria-label={t('Product description')} placeholder={t('Product description')}/>
          <input className="sc-spec" value={row.specification} maxLength={4000} onChange={e => update(row.key, {specification: e.target.value})} aria-label={t('Specification')} placeholder={t('Specification (optional)')}/></td>
        <td><BrandInput value={row.brand} onChange={brand => update(row.key, {brand})} label={t('Brand')}/></td>
        <td><input value={row.model} maxLength={150} onChange={e => update(row.key, {model: e.target.value})} aria-label={t('Model')}/></td>
        <td><input className="sc-unit" value={row.unit} maxLength={30} onChange={e => update(row.key, {unit: e.target.value})} aria-label={t('Unit')} placeholder="No."/></td>
        <td className="sc-check-cell">
          {row.result ? <Badge tone={CLASSIFICATION_TONE[row.result] || 'neutral'}>{t(CLASSIFICATION_LABEL[row.result] || row.result)}</Badge>
            : row.check ? <Badge tone={CLASSIFICATION_TONE[row.check.status]}>{t(CLASSIFICATION_LABEL[row.check.status])}</Badge> : <span className="sd-muted">—</span>}
          {row.check?.new_brand && <small className="sc-block sd-muted">{t('New brand')}{row.check.brand_suggestions.length ? ` · ${t('similar')}: ${row.check.brand_suggestions.join(', ')}` : ''}</small>}
          {(row.message || row.check?.message) && <small className="sc-block sd-muted">{t(row.message || row.check?.message || '')}</small>}
          {row.check?.status === 'possible_duplicate' && <select value={row.decision} onChange={e => setRows(current => current.map(r => r.key === row.key ? {...r, decision: e.target.value} : r))} aria-label={t('Review decision')}>
            <option value="auto">{t('Decide later (skip)')}</option>
            {row.check.candidates.map(c => <option key={c.id} value={`use_existing:${c.id}`}>{t('Use existing')}: {c.name}{c.unit ? ` (${c.unit})` : ''}</option>)}
            <option value="create_new">{t('Create as a new product')}</option>
          </select>}
        </td>
        <td><Button type="button" variant="ghost" size="sm" className="sd-danger" aria-label={t('Remove row')} onClick={() => setRows(current => current.length > 1 ? current.filter(r => r.key !== row.key) : [blank(fallback)])}><IconTrash size={15}/></Button></td>
      </tr>)}</tbody>
    </table></div>
    <div className="sc-actions sc-actions-start">
      <Button type="button" variant="outline" size="sm" disabled={rows.length >= 200} onClick={() => setRows(current => [...current, blank(current.at(-1)?.category || fallback)])}><IconPlus size={15}/>{t('Add row')}</Button>
    </div>
    <details className="sc-paste"><summary>{t('Paste many products')}</summary>
      <p className="sd-muted">{t('One product per line. Optional columns separated by | or tab: description | brand | model | unit')}</p>
      <textarea rows={4} value={paste} onChange={e => setPaste(e.target.value)} aria-label={t('Paste products')}/>
      <Button type="button" variant="outline" size="sm" disabled={!paste.trim()} onClick={addPasted}>{t('Add lines as rows')}</Button>
    </details>
    {error && <p className="notice warn" role="alert">{error}</p>}
    <div className="sc-actions">
      <span className="sd-muted">{filled.length} {t('rows')}</span>
      <Button type="button" variant="outline" disabled={busy || !filled.length} onClick={() => void preview()}>{t('Check for duplicates')}</Button>
      <Button type="button" disabled={busy || !filled.length} onClick={() => void save()}>{busy ? t('Saving...') : t('Save products')}</Button>
    </div>
  </div>;
}
