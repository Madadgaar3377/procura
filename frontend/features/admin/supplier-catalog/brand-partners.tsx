"use client";

import {useEffect, useRef, useState} from 'react';
import {IconDownload, IconPencil, IconPlus, IconTrash, IconUpload, IconX} from '@tabler/icons-react';
import {Button} from '@/components/ui/button';
import {adminConfirm} from '@/features/shared/admin-confirm';
import {useToast} from '@/features/shared/toast';
import {State} from '@/features/shared/ui';
import {api, json} from '@/lib/api/client';
import {useApi} from '@/lib/api/use-api';
import {useLocale} from '@/lib/locale';
import {Badge, downloadFile, Empty, errorText, humanize, type Brand, type LeafOption, type Partner} from './shared';

const AUTHORIZED = new Set(['authorized_distributor', 'authorized_agent']);
type Choice = {id?: string; name: string};

/** Search existing brands and pick several; typed names that do not exist become new brands. */
function BrandMultiPicker({value, onChange}: {value: Choice[]; onChange: (value: Choice[]) => void}) {
  const {t} = useLocale();
  const [query, setQuery] = useState('');
  const [options, setOptions] = useState<Brand[]>([]);
  useEffect(() => {
    const term = query.trim();
    if (term.length < 1) { setOptions([]); return; }
    const controller = new AbortController();
    const timer = window.setTimeout(() => { api<Brand[]>(`organizations/admin/brands?q=${encodeURIComponent(term)}&limit=8`, {signal: controller.signal}).then(setOptions).catch(() => {}); }, 200);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [query]);
  const has = (name: string) => value.some(v => v.name.toLocaleLowerCase() === name.toLocaleLowerCase());
  const add = (choice: Choice) => { if (!has(choice.name)) onChange([...value, choice]); setQuery(''); setOptions([]); };
  const exact = options.find(o => o.name.toLocaleLowerCase() === query.trim().toLocaleLowerCase() || o.aliases?.some(a => a.toLocaleLowerCase() === query.trim().toLocaleLowerCase()));
  return <div className="sc-brand-picker">
    {value.length > 0 && <ul className="sd-chips sd-chips-removable">{value.map(v => <li key={v.name}>{v.name}{!v.id && <small> · {t('new')}</small>}<button type="button" aria-label={`${t('Remove')} ${v.name}`} onClick={() => onChange(value.filter(x => x !== v))}><IconX size={12}/></button></li>)}</ul>}
    <input value={query} onChange={e => setQuery(e.target.value)} placeholder={t('Search brands or type a new brand name')} aria-label={t('Search brands')}
      onKeyDown={e => { if (e.key === 'Enter' && query.trim()) { e.preventDefault(); add(exact ? {id: exact.id, name: exact.name} : {name: query.trim()}); } }}/>
    {query.trim() && <ul className="sc-options" role="listbox">
      {options.map(o => <li key={o.id}><button type="button" role="option" aria-selected={has(o.name)} onClick={() => add({id: o.id, name: o.name})}>{o.name}{o.aliases?.length ? <small className="sd-muted"> · {o.aliases.join(', ')}</small> : null}</button></li>)}
      {!exact && <li><button type="button" onClick={() => add({name: query.trim()})}><IconPlus size={14}/>{t('Create brand')} “{query.trim()}”</button></li>}
    </ul>}
  </div>;
}

function CategoryChecks({leaves, value, onChange}: {leaves: LeafOption[]; value: string[]; onChange: (value: string[]) => void}) {
  const {t} = useLocale();
  if (!leaves.length) return <p className="sd-muted">{t('Select capability categories to associate brands with categories.')}</p>;
  return <fieldset className="sc-category-checks"><legend>{t('Categories where the supplier offers this brand (optional)')}</legend>
    {leaves.map(l => <label key={l.id}><input type="checkbox" checked={value.includes(l.id)} onChange={e => onChange(e.target.checked ? [...value, l.id] : value.filter(x => x !== l.id))}/>{l.label}</label>)}
  </fieldset>;
}

export function BrandPartners({supplierId, leaves, refreshKey, onChanged}: {supplierId: string; leaves: LeafOption[]; refreshKey: number; onChanged: () => void}) {
  const {t} = useLocale();
  const toast = useToast();
  const base = `organizations/admin/suppliers/${supplierId}/brand-partners`;
  const list = useApi<{items: Partner[]; relationship_types: string[]}>(base);
  const {reload} = list;
  useEffect(() => { if (refreshKey) reload(); }, [refreshKey, reload]);
  const [adding, setAdding] = useState(false);
  const [choices, setChoices] = useState<Choice[]>([]);
  const [relationship, setRelationship] = useState('brand_partner');
  const [categories, setCategories] = useState<string[]>([]);
  const [confirmAuth, setConfirmAuth] = useState(false);
  const [edit, setEdit] = useState<{id: string; relationship_type: string; category_ids: string[]; notes: string; authorization_status: string} | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const [importResult, setImportResult] = useState<{assigned: number; already_assigned: number; brands_created: number; invalid: number; issues: {row: number; issue: string}[]} | null>(null);
  const file = useRef<HTMLInputElement>(null);
  const types = list.data?.relationship_types || ['brand_partner'];

  async function run(label: string, action: () => Promise<unknown>) {
    setBusy(true); setError('');
    try { await action(); toast.success(t(label)); reload(); onChanged(); return true; }
    catch (e) { setError(errorText(e, t('Could not save brand partners'))); return false; }
    finally { setBusy(false); }
  }
  async function add() {
    // New names are checked against near-identical existing brands before anything is created.
    const ids = choices.filter(c => c.id).map(c => c.id!);
    const names: string[] = [];
    for (const choice of choices.filter(c => !c.id)) {
      const check = await api<{brand: Brand | null; similar?: Brand[]}>('organizations/admin/brands', {method: 'POST', body: json({name: choice.name})});
      if (check.brand) { ids.push(check.brand.id); continue; }
      const similar = check.similar?.[0];
      if (similar && await adminConfirm(`${t('A similar brand already exists')}: “${similar.name}”. ${t('Use the existing brand instead of creating')} “${choice.name}”?`)) { ids.push(similar.id); continue; }
      names.push(choice.name);
    }
    const ok = await run('Brand partners saved', () => api(base, {method: 'POST', body: json({brand_ids: ids, brand_names: names, relationship_type: relationship,
      category_ids: categories, confirm_authorization: AUTHORIZED.has(relationship) && confirmAuth})}));
    if (ok) { setChoices([]); setCategories([]); setConfirmAuth(false); setAdding(false); }
  }
  async function importFile(selected: File | undefined) {
    if (!selected) return;
    const body = new FormData(); body.append('file', selected);
    await run('Brand partners imported', async () => setImportResult(await api(`${base}/import`, {method: 'POST', body})));
    if (file.current) file.current.value = '';
  }
  async function saveEdit(partner: Partner) {
    if (!edit) return;
    if (edit.authorization_status === 'confirmed' && partner.authorization_status !== 'confirmed'
      && !(await adminConfirm(t('Confirm that this supplier is an officially authorized distributor or agent for this brand?')))) return;
    const ok = await run('Brand partner updated', () => api(`${base}/${partner.id}`, {method: 'PATCH', body: json({relationship_type: edit.relationship_type,
      category_ids: edit.category_ids, notes: edit.notes, authorization_status: edit.authorization_status})}));
    if (ok) setEdit(null);
  }

  const rows = list.data?.items || [];
  return <section className="sd-section sc-partners">
    <header><h3>{t('Brand Partners')}</h3><span className="sc-actions">
      <Button type="button" size="sm" variant="outline" onClick={() => void downloadFile('organizations/admin/supplier-catalog/brand-import-template', 'brand-partners-template.xlsx').catch(() => setError(t('Could not download the template')))}><IconDownload size={15}/>{t('Template')}</Button>
      <input ref={file} type="file" accept=".xlsx,.csv" hidden onChange={e => void importFile(e.target.files?.[0])}/>
      <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => file.current?.click()}><IconUpload size={15}/>{t('Import brands')}</Button>
      <Button type="button" size="sm" onClick={() => setAdding(v => !v)}><IconPlus size={15}/>{t('Add brand partners')}</Button>
    </span></header>
    <p className="sd-muted">{t('A brand partner is a supplier-level relationship. It does not mean every product of this supplier is available in that brand; assign brands to products for product-specific matching.')}</p>
    {adding && <div className="sc-panel">
      <BrandMultiPicker value={choices} onChange={setChoices}/>
      <div className="sc-edit-grid">
        <label className="field">{t('Relationship')}<select value={relationship} onChange={e => setRelationship(e.target.value)}>{types.map(type => <option key={type} value={type}>{t(humanize(type))}</option>)}</select></label>
        {AUTHORIZED.has(relationship) && <label className="sc-inline-check sc-warn-check"><input type="checkbox" checked={confirmAuth} onChange={e => setConfirmAuth(e.target.checked)}/>{t('Authorization has been verified (official documents seen)')}</label>}
      </div>
      <CategoryChecks leaves={leaves} value={categories} onChange={setCategories}/>
      <div className="sc-actions"><Button type="button" variant="outline" onClick={() => setAdding(false)}>{t('Cancel')}</Button><Button type="button" disabled={busy || !choices.length} onClick={() => void add()}>{busy ? t('Saving...') : `${t('Assign')} ${choices.length || ''} ${t('brands')}`}</Button></div>
    </div>}
    {importResult && <div className="notice"><strong>{t('Brand import')}:</strong> {importResult.assigned} {t('assigned')} · {importResult.already_assigned} {t('already assigned')} · {importResult.brands_created} {t('new brands')}{importResult.invalid ? ` · ${importResult.invalid} ${t('invalid rows')}` : ''}
      {importResult.issues.length > 0 && <ul className="sc-issues">{importResult.issues.slice(0, 8).map((issue, i) => <li key={i}>{t('Row')} {issue.row}: {issue.issue}</li>)}</ul>}</div>}
    {error && <p className="notice warn" role="alert">{error}</p>}
    <State loading={list.loading && !list.data} error={list.error} retry={reload}/>
    {list.data && (rows.length ? <div className="sd-table sc-table"><table>
      <thead><tr>{['Brand', 'Relationship', 'Authorization', 'Categories', 'Products', 'Actions'].map(h => <th key={h} scope="col">{t(h)}</th>)}</tr></thead>
      <tbody>{rows.map(partner => [<tr key={partner.id}>
        <td><strong>{partner.brand}</strong>{partner.aliases.length > 0 && <small className="sc-block sd-muted">{partner.aliases.join(', ')}</small>}</td>
        <td>{t(humanize(partner.relationship_type))}</td>
        <td>{AUTHORIZED.has(partner.relationship_type) ? <Badge tone={partner.authorization_status === 'confirmed' ? 'success' : 'warning'}>{t(partner.authorization_status === 'confirmed' ? 'Confirmed' : 'Not confirmed')}</Badge> : <span className="sd-muted">—</span>}</td>
        <td>{partner.categories.length ? partner.categories.join('; ') : <span className="sd-muted">{t('Supplier level only')}</span>}</td>
        <td>{partner.product_count}</td>
        <td><span className="sd-row-actions">
          <Button type="button" size="sm" variant="ghost" aria-label={`${t('Edit')} ${partner.brand}`} onClick={() => setEdit(edit?.id === partner.id ? null : {id: partner.id, relationship_type: partner.relationship_type, category_ids: partner.category_ids, notes: partner.notes || '', authorization_status: partner.authorization_status})}><IconPencil size={15}/></Button>
          <Button type="button" size="sm" variant="ghost" className="sd-danger" aria-label={`${t('Remove')} ${partner.brand}`} disabled={busy} onClick={() => void (async () => {
            if (await adminConfirm(`${t('Remove brand partner')} ${partner.brand}? ${t('Products already mapped to this brand are kept.')}`)) await run('Brand partner removed', () => api(`${base}/${partner.id}`, {method: 'DELETE'}));
          })()}><IconTrash size={15}/></Button>
        </span></td>
      </tr>, edit?.id === partner.id ? <tr key={`${partner.id}-edit`} className="sc-edit-row"><td colSpan={6}>
        <div className="sc-edit-grid">
          <label className="field">{t('Relationship')}<select value={edit.relationship_type} onChange={e => setEdit({...edit, relationship_type: e.target.value, authorization_status: AUTHORIZED.has(e.target.value) ? edit.authorization_status : 'unconfirmed'})}>{types.map(type => <option key={type} value={type}>{t(humanize(type))}</option>)}</select></label>
          {AUTHORIZED.has(edit.relationship_type) && <label className="field">{t('Authorization')}<select value={edit.authorization_status} onChange={e => setEdit({...edit, authorization_status: e.target.value})}><option value="unconfirmed">{t('Not confirmed')}</option><option value="confirmed">{t('Confirmed')}</option></select></label>}
          <label className="field sd-span">{t('Notes')}<input value={edit.notes} maxLength={1000} onChange={e => setEdit({...edit, notes: e.target.value})}/></label>
        </div>
        <CategoryChecks leaves={leaves} value={edit.category_ids} onChange={category_ids => setEdit({...edit, category_ids})}/>
        <div className="sc-actions"><Button type="button" size="sm" variant="outline" onClick={() => setEdit(null)}>{t('Cancel')}</Button><Button type="button" size="sm" disabled={busy} onClick={() => void saveEdit(partner)}>{t('Save')}</Button></div>
      </td></tr> : null])}</tbody>
    </table></div> : <Empty title={t('No brand partners yet')} hint={t('Search existing brands, create new ones or import them from Excel.')}/>)}
  </section>;
}
