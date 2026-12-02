"use client";

import {useCallback, useEffect, useRef, useState} from 'react';
import {IconDownload, IconUpload} from '@tabler/icons-react';
import {Button} from '@/components/ui/button';
import {useToast} from '@/features/shared/toast';
import {api, json} from '@/lib/api/client';
import {useLocale} from '@/lib/locale';
import {Badge, CLASSIFICATION_LABEL, CLASSIFICATION_TONE, downloadFile, errorText, type Classification, type LeafOption, Pager} from './shared';

type ImportRow = {id: string; row_number: number; status: string; issue: string | null; row: Record<string, string>;
  classification: Classification | null; decision: string | null; result: {status: string} | null};
type Batch = {
  id: string; filename: string; status: string; rows: number; completed_rows: number; failure_reason: string | null; progress_percent: number;
  processing: 'inline' | 'background'; headers: string[]; mapping: Record<string, number>; suggested_mapping: Record<string, number>; fields: string[];
  sample_rows: string[][]; summary: {preview: Record<string, number>; results: Record<string, number>};
  items: ImportRow[]; total: number; limit: number; offset: number;
};
const FIELD_LABELS: Record<string, string> = {discipline: 'Discipline', main_category: 'Main Category', subcategory: 'Subcategory',
  description: 'Product Description', brand: 'Brand', model: 'Model', unit: 'Unit', specification: 'Specification', keywords: 'Matching Keywords (optional)'};
const RUNNING = new Set(['queued_preview', 'previewing', 'queued_apply', 'applying']);
const PREVIEW_TILES: [string, string][] = [['existing', 'Existing products'], ['new', 'New products'], ['already_assigned', 'Already assigned'],
  ['possible_duplicate', 'Possible duplicates'], ['new_brands', 'New brands'], ['invalid_categories', 'Invalid or ambiguous categories'], ['needs_review', 'Rows requiring review']];
const RESULT_TILES: [string, string][] = [['linked', 'Linked existing'], ['created', 'Created new'], ['already_assigned', 'Already exists'], ['skipped', 'Skipped'], ['failed', 'Failed']];
const PREVIEW_FILTERS = [['all', 'All rows'], ['review', 'Needs review'], ['existing', 'Existing'], ['new', 'New'], ['already_assigned', 'Already assigned'], ['possible_duplicate', 'Possible duplicates'], ['invalid', 'Invalid']];
const RESULT_FILTERS = [['all', 'All rows'], ['linked', 'Linked'], ['created', 'Created'], ['already_assigned', 'Already exists'], ['skipped', 'Skipped'], ['failed', 'Failed']];

export function ProductImport({supplierId, allLeaves, onDone}: {supplierId: string; allLeaves: LeafOption[]; onDone: () => void}) {
  const {t} = useLocale();
  const toast = useToast();
  const [batch, setBatch] = useState<Batch | null>(null);
  const [filter, setFilter] = useState('all'), [offset, setOffset] = useState(0);
  const [mapping, setMapping] = useState<Record<string, number>>({});
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const [remap, setRemap] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const base = `organizations/admin/suppliers/${supplierId}/product-imports`;
  const notified = useRef('');

  const load = useCallback(async (id: string, status = filter, start = offset) => {
    const next = await api<Batch>(`${base}/${id}?status=${status}&limit=10&offset=${start}`);
    setBatch(next);
    return next;
  }, [base, filter, offset]);

  useEffect(() => {
    if (!batch || !RUNNING.has(batch.status)) return;
    const timer = window.setTimeout(() => { load(batch.id).catch(() => {}); }, 1500);
    return () => window.clearTimeout(timer);
  }, [batch, load]);
  useEffect(() => {
    if (batch?.status === 'completed' && notified.current !== batch.id) {
      notified.current = batch.id;
      toast.success(t('Import completed'), `${batch.summary.results.linked || 0} ${t('linked')} · ${batch.summary.results.created || 0} ${t('created')}`);
      onDone();
    }
  }, [batch, onDone, t, toast]);
  useEffect(() => { if (batch) setMapping(batch.mapping && Object.keys(batch.mapping).length ? batch.mapping : batch.suggested_mapping); }, [batch?.id, batch?.status]); // eslint-disable-line react-hooks/exhaustive-deps

  async function upload(selected: File | undefined) {
    if (!selected) return;
    setBusy(true); setError(''); setFilter('all'); setOffset(0); setRemap(false);
    try {
      const body = new FormData();
      body.append('file', selected);
      setBatch(await api<Batch>(base, {method: 'POST', body}));
    } catch (e) { setError(errorText(e, t('Could not read the file'))); }
    finally { setBusy(false); if (file.current) file.current.value = ''; }
  }
  async function act(run: () => Promise<Batch | unknown>) {
    if (!batch) return;
    setBusy(true); setError('');
    try { await run(); await load(batch.id); }
    catch (e) { setError(errorText(e, t('Could not update the import'))); }
    finally { setBusy(false); }
  }
  const decide = (row: ImportRow, body: Record<string, unknown>) => act(() => api(`${base}/${batch!.id}/rows/${row.id}/decision`, {method: 'POST', body: json(body)}));

  const done = batch?.status === 'completed';
  const filters = done ? RESULT_FILTERS : PREVIEW_FILTERS;
  return <div className="sc-panel">
    <div className="sc-actions sc-actions-start">
      <Button type="button" variant="outline" onClick={() => void downloadFile('organizations/admin/supplier-catalog/product-import-template', 'supplier-products-template.xlsx').catch(() => setError(t('Could not download the template')))}><IconDownload size={16}/>{t('Download template')}</Button>
      <input ref={file} type="file" accept=".xlsx,.csv" hidden onChange={e => void upload(e.target.files?.[0])}/>
      <Button type="button" disabled={busy || (batch !== null && RUNNING.has(batch.status))} onClick={() => file.current?.click()}><IconUpload size={16}/>{batch ? t('Import another file') : t('Choose Excel file')}</Button>
      <span className="sd-muted">{t('Products are imported for this supplier only. Missing optional fields do not block the import.')}</span>
    </div>
    {error && <p className="notice warn" role="alert">{error}</p>}
    {batch && <section className="sc-import" aria-live="polite">
      <header className="sc-import-head">
        <strong>{batch.filename}</strong>
        <Badge tone={batch.status === 'failed' ? 'danger' : done ? 'success' : RUNNING.has(batch.status) ? 'info' : 'warning'}>{t(STATUS_TEXT[batch.status] || batch.status)}</Badge>
        <span className="sd-muted">{batch.rows} {t('rows')}{batch.processing === 'background' ? ` · ${t('processed in the background')}` : ''}</span>
      </header>
      {RUNNING.has(batch.status) && <div className="sc-progress" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={batch.progress_percent} aria-label={t('Import progress')}>
        <span style={{inlineSize: `${Math.max(3, batch.progress_percent)}%`}}/><small>{batch.progress_percent}% · {batch.completed_rows}/{batch.rows}</small>
      </div>}
      {batch.failure_reason && <p className="notice warn">{batch.failure_reason}</p>}

      {(batch.status === 'mapping_required' || remap) && <div className="sc-mapping">
        <p>{t('Match your spreadsheet columns to Procumaterial fields. Product Description and a category column are required.')}</p>
        <div className="sc-edit-grid">{batch.fields.map(field => <label className="field" key={field}>{t(FIELD_LABELS[field] || field)}
          <select value={mapping[field] ?? ''} onChange={e => setMapping(current => { const next = {...current}; if (e.target.value === '') delete next[field]; else next[field] = Number(e.target.value); return next; })}>
            <option value="">{t('Not in file')}</option>{batch.headers.map((h, i) => <option key={i} value={i}>{h}</option>)}
          </select></label>)}</div>
        {batch.sample_rows.length > 0 && <p className="sd-muted">{t('First row')}: {batch.sample_rows[0].filter(Boolean).slice(0, 6).join(' · ')}</p>}
        <div className="sc-actions">{remap && <Button type="button" variant="outline" onClick={() => setRemap(false)}>{t('Cancel')}</Button>}
          <Button type="button" disabled={busy} onClick={() => void act(async () => { await api(`${base}/${batch.id}/mapping`, {method: 'PUT', body: json({mapping})}); setRemap(false); })}>{t('Apply column mapping')}</Button></div>
      </div>}

      {(batch.status === 'preview_ready' || done) && <>
        <div className="sd-stats sc-tiles">{(done ? RESULT_TILES : PREVIEW_TILES).map(([key, label]) => {
          const value = (done ? batch.summary.results : batch.summary.preview)[key] || 0;
          return <div key={key} className={value && (key === 'needs_review' || key === 'failed' || key === 'invalid_categories') ? 'sc-tile-warn' : undefined}><strong>{value}</strong><span>{t(label)}</span></div>;
        })}</div>
        <nav className="sc-filters" aria-label={t('Filter import rows')}>{filters.map(([key, label]) => <button type="button" key={key} className={filter === key ? 'active' : ''} aria-pressed={filter === key}
          onClick={() => { setFilter(key); setOffset(0); void load(batch.id, key, 0); }}>{t(label)}</button>)}</nav>
        <div className="sd-table sc-table"><table>
          <thead><tr>{['Row', 'Category', 'Product description', 'Brand', 'Model', 'Unit', 'Status', done ? 'Result' : 'Review'].map(h => <th key={h} scope="col">{t(h)}</th>)}</tr></thead>
          <tbody>{batch.items.map(row => {
            const c = row.classification;
            return <tr key={row.id}>
              <td>{row.row_number}</td>
              <td>{[row.row.discipline, row.row.main_category, row.row.subcategory].filter(Boolean).join(' / ') || '—'}</td>
              <td>{row.row.description || '—'}{c?.material_name && c.status !== 'new' && c.material_name !== row.row.description && <small className="sc-block sd-muted">→ {c.material_name}</small>}</td>
              <td>{row.row.brand || '—'}{c?.new_brand && <small className="sc-block"><Badge tone="info">{t('New brand')}</Badge></small>}</td>
              <td>{row.row.model || '—'}</td><td>{row.row.unit || '—'}</td>
              <td><Badge tone={CLASSIFICATION_TONE[row.status] || 'neutral'}>{t(CLASSIFICATION_LABEL[row.status] || row.status)}</Badge>{row.issue && <small className="sc-block sd-muted">{t(row.issue)}</small>}</td>
              <td>{!done && c && <ReviewCell row={row} classification={c} leaves={allLeaves} busy={busy} onDecide={body => void decide(row, body)}/>}</td>
            </tr>;
          })}</tbody>
        </table></div>
        <Pager total={batch.total} offset={offset} limit={10} onChange={start => { setOffset(start); void load(batch.id, filter, start); }}/>
        {!done && <div className="sc-actions">
          <Button type="button" variant="outline" disabled={busy} onClick={() => setRemap(true)}>{t('Change column mapping')}</Button>
          <Button type="button" disabled={busy} onClick={() => void act(() => api(`${base}/${batch.id}/confirm`, {method: 'POST'}))}>
            {t('Confirm import')} ({(batch.summary.preview.existing || 0) + (batch.summary.preview.new || 0)} {t('products')})</Button>
        </div>}
      </>}
    </section>}
  </div>;
}

const STATUS_TEXT: Record<string, string> = {mapping_required: 'Column mapping required', queued_preview: 'Preparing preview', previewing: 'Preparing preview',
  preview_ready: 'Preview ready', queued_apply: 'Queued for import', applying: 'Importing', completed: 'Completed', failed: 'Failed'};

function ReviewCell({row, classification: c, leaves, busy, onDecide}: {row: ImportRow; classification: Classification; leaves: LeafOption[]; busy: boolean; onDecide: (body: Record<string, unknown>) => void}) {
  const {t} = useLocale();
  const [category, setCategory] = useState('');
  if (c.status === 'possible_duplicate') {
    return <select disabled={busy} value={row.decision || 'auto'} aria-label={t('Review decision')} onChange={e => {
      const value = e.target.value;
      if (value.startsWith('use_existing:')) onDecide({decision: 'use_existing', material_id: value.split(':')[1]});
      else onDecide({decision: value});
    }}>
      <option value="auto">{t('Undecided (skipped)')}</option>
      {c.candidates.map(candidate => <option key={candidate.id} value={`use_existing:${candidate.id}`}>{t('Use existing')}: {candidate.name}{candidate.unit ? ` (${candidate.unit})` : ''}</option>)}
      <option value="create_new">{t('Create as a new product')}</option>
      <option value="skip">{t('Skip row')}</option>
    </select>;
  }
  if (c.status === 'invalid' && row.row.description) {
    return <div className="sc-inline-fix">
      <select value={category} disabled={busy} onChange={e => setCategory(e.target.value)} aria-label={t('Choose category')}><option value="">{t('Choose category')}</option>{leaves.map(l => <option key={l.id} value={l.id}>{l.discipline} · {l.label}</option>)}</select>
      <button type="button" className="sc-link" disabled={busy || !category} onClick={() => { const leaf = leaves.find(l => l.id === category); if (leaf) onDecide({decision: 'auto', ...(leaf.sub ? {main_category_id: leaf.mainId, subcategory_id: leaf.id} : {main_category_id: leaf.id})}); }}>{t('Apply')}</button>
    </div>;
  }
  if (c.status === 'existing' || c.status === 'new') {
    return row.decision === 'skip' ? <button type="button" className="sc-link" disabled={busy} onClick={() => onDecide({decision: 'auto'})}>{t('Include')}</button>
      : <button type="button" className="sc-link" disabled={busy} onClick={() => onDecide({decision: 'skip'})}>{t('Skip row')}</button>;
  }
  return <span className="sd-muted">—</span>;
}
