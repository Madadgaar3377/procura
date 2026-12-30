"use client";

import {useEffect, useMemo, useRef, useState} from 'react';
import {IconCheck, IconPlus, IconX} from '@tabler/icons-react';
import {Button} from '@/components/ui/button';
import {AdminModal} from '@/features/shared/admin-modal';
import {adminConfirm} from '@/features/shared/admin-confirm';
import {useToast} from '@/features/shared/toast';
import {State} from '@/features/shared/ui';
import {api, json} from '@/lib/api/client';
import {ApiError} from '@/lib/api/errors';
import {useApi} from '@/lib/api/use-api';
import {useLocale} from '@/lib/locale';
import {CategoryPicker, type CategoryPickerHandle} from './category-picker';
import {ProductsBrands} from './products-brands';
import {Badge, type CategoryTree, errorText, type ProductPage, type Selection} from './shared';

const STEPS = ['Company Details', 'Materials, Products & Brands', 'Contact Persons', 'Assign Materials to Contact Persons', 'Review & Create Supplier'] as const;
const COMPANY_FIELDS: [string, string, string?][] = [
  ['name', 'Company name', 'text'], ['country', 'Country'], ['city', 'City'], ['address', 'Address'],
  ['website', 'Website', 'url'], ['cr_number', 'CR number'], ['vat_number', 'VAT number'],
  ['business_email', 'Business email', 'email'], ['business_phone', 'Business phone', 'tel'],
];
type Company = Record<string, string>;
type Contact = {id: string; name?: string | null; role?: string | null; email?: string | null; is_primary: boolean;
  assigned_capabilities?: {capability_id: string; category_id: string; category: string; materials: string[]; material_ids?: string[] | null; is_primary: boolean}[]};
type Detail = {company: Record<string, string | null>; contacts: Contact[]; capabilities?: {id: string; main_category: string; subcategory?: string | null; materials: {id: string; name: string}[]}[]; status: {profile_status: string}};
type Assignment = {category_id: string; material_ids: string[]; is_primary: boolean};
type DuplicateMatch = {id: string; company_name: string; city?: string | null; country?: string | null; cr_number?: string | null; vat_number?: string | null; verification_status?: string; products_count: number; capabilities_count: number; contacts_count: number; confidence_score: number; match_signals: string[]};

const emptyCompany = (): Company => ({name: '', country: 'Saudi Arabia', city: '', address: '', website: '', cr_number: '', vat_number: '', business_email: '', business_phone: '', description: ''});

/**
 * Four-step supplier creation. Step 1 creates the supplier as a draft (excluded from RFQ matching);
 * steps 2–4 save directly to it, so the administrator can close at any time and continue later.
 * "Finish" makes the supplier eligible for future RFQ matching (no rematching of existing RFQs).
 */
export function SupplierWizard({supplierId: initialId, initialStep = 0, onClose, onChanged, onCreated}: {
  supplierId?: string; initialStep?: number; onClose: () => void; onChanged: () => void; onCreated?: (id: string) => void;
}) {
  const {t, arabic} = useLocale();
  const toast = useToast();
  const [supplierId, setSupplierId] = useState(initialId || '');
  const [step, setStep] = useState(initialId ? initialStep : 0);
  const [company, setCompany] = useState<Company>(emptyCompany);
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const [duplicate, setDuplicate] = useState<DuplicateMatch | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const submitting = useRef(false);
  const [recoverableDraft, setRecoverableDraft] = useState('');
  const picker = useRef<CategoryPickerHandle>(null);
  const detail = useApi<Detail>(supplierId ? `organizations/admin/suppliers/${supplierId}` : null);
  const loaded = useRef(false);

  useEffect(() => {
    if (initialId) return;
    try { setRecoverableDraft(localStorage.getItem('procumaterial:supplier-draft') || ''); } catch {/* Storage may be unavailable. */}
  }, [initialId]);

  async function resumeDraft() {
    if (!recoverableDraft || busy) return;
    setBusy(true);
    try {
      const saved = await api<Detail>(`organizations/admin/suppliers/${recoverableDraft}`);
      if (saved.status.profile_status !== 'draft') throw new Error(t('This draft is no longer available.'));
      setSupplierId(recoverableDraft); setStep(1); setRecoverableDraft('');
      toast.info(t('Draft restored successfully'));
    } catch (e) {
      try { localStorage.removeItem('procumaterial:supplier-draft'); } catch {/* Storage may be unavailable. */}
      setRecoverableDraft('');
      toast.error(t('Could not restore draft'), errorText(e, t('Please start a new supplier.')));
    } finally { setBusy(false); }
  }

  useEffect(() => {
    if (!detail.data || loaded.current) return;
    loaded.current = true;
    const next = emptyCompany();
    for (const key of Object.keys(next)) next[key] = String(detail.data.company[key] ?? next[key] ?? '');
    setCompany(next);
  }, [detail.data]);

  async function saveCompany(): Promise<boolean> {
    if (company.name.trim().length < 2) { setError(t('Company name is required')); return false; }
    if (company.business_email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(company.business_email.trim())) { setError(t('Enter a valid business email')); return false; }
    setBusy(true); setError(''); setFieldErrors({});
    try {
      const values = Object.fromEntries(Object.entries(company).map(([k, v]) => [k, v.trim() || null]));
      if (!supplierId) {
        const check = await api<{matches: DuplicateMatch[]}>('organizations/admin/suppliers/duplicate-check', {method: 'POST', body: json({...values, name: company.name.trim(), contacts: [], draft: true})});
        if (check.matches?.length) { setDuplicate(check.matches[0]); return false; }
        const created = await api<{id: string}>('organizations/admin/suppliers', {method: 'POST', body: json({...values, name: company.name.trim(), contacts: [], draft: true})});
        setSupplierId(created.id);
        try { localStorage.setItem('procumaterial:supplier-draft', created.id); } catch {/* Storage may be unavailable. */}
        toast.success(t('Company details saved successfully'));
      } else {
        const current = detail.data?.company || {};
        const changes = Object.fromEntries(Object.entries(values).filter(([k, v]) => (current[k] || null) !== v && !(k === 'name' && !v)));
        if (Object.keys(changes).length) {
          await api(`organizations/admin/suppliers/${supplierId}`, {method: 'PATCH', body: json(changes)});
          toast.success(t('Company details saved successfully'));
        }
      }
      onChanged();
      return true;
    } catch (e) { const message=errorText(e, t('Unable to save supplier')); if (e instanceof ApiError) { setFieldErrors(e.fieldErrors); const detail = e.detail as {code?: string; supplier?: DuplicateMatch} | null; if (e.status === 409 && detail?.code === 'supplier_duplicate_candidate' && detail.supplier) { setDuplicate(detail.supplier); return false; } } setError(message); toast.error(t(e instanceof ApiError && e.status === 409 ? 'Supplier already exists' : 'Unable to save supplier'), e instanceof ApiError && e.status === 422 ? t('Check the highlighted fields.') : message); return false; }
    finally { setBusy(false); }
  }

  async function next() {
    if (submitting.current || busy) return;
    submitting.current = true;
    try {
      if (step === 0 && !(await saveCompany())) return;
      if (step === 1 && picker.current && !(await picker.current.save())) return;
      setStep(s => Math.min(STEPS.length - 1, s + 1));
    } finally { submitting.current = false; }
  }
  async function goTo(index: number) {
    if (!supplierId || index === step) return;
    if (step === 1 && picker.current?.dirty && !(await adminConfirm(t('Save the selected categories before leaving this step?')))) return;
    if (step === 1 && picker.current?.dirty && !(await picker.current.save())) return;
    setStep(index);
  }
  async function finish() {
    if (submitting.current || !supplierId) return;
    submitting.current = true;
    setBusy(true); setError('');
    try {
      const result = await api<{profile_status: string}>(`organizations/admin/suppliers/${supplierId}/finish-draft`, {method: 'POST'});
      try { localStorage.removeItem('procumaterial:supplier-draft'); } catch {/* Storage may be unavailable. */}
      toast.success(t('Supplier created successfully'), result.profile_status === 'complete' ? t('Profile complete. New RFQs can now match this supplier.') : t('Optional profile details can be completed later.'));
      onChanged(); onCreated?.(supplierId); onClose();
    } catch (e) { const message=errorText(e, t('Unable to save supplier')); setError(message); toast.error(t('Unable to save supplier'), message); }
    finally { setBusy(false); submitting.current = false; }
  }
  async function close() {
    if (!supplierId && company.name.trim() && !(await adminConfirm(t('Discard this new supplier? Nothing has been saved yet.')))) return;
    onClose();
  }

  return <AdminModal open normalize={false} size="xl" busy={busy} className="live-dialog supplier-detail-dialog supplier-details-v2 sc-wizard" aria-labelledby="sc-wizard-title" onRequestClose={() => void close()}>
    <header className="sd-header">
      <div className="sd-title">
        <h2 id="sc-wizard-title">{supplierId ? company.name || t('Supplier') : t('Add supplier company')}</h2>
        <div className="sd-title-meta">{supplierId ? <Badge tone="warning">{t(detail.data?.status.profile_status === 'draft' || !detail.data ? 'Draft' : 'Saved')}</Badge> : <><span className="sd-muted">{t('Step 1 creates a draft you can finish later.')}</span>{recoverableDraft && <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void resumeDraft()}>{t('Resume saved draft')}</Button>}</>}</div>
      </div>
      <div className="sd-header-actions">
        {supplierId && <Button type="button" variant="outline" disabled={busy} onClick={onClose}>{t('Save draft & close')}</Button>}
        <Button type="button" variant="ghost" size="icon" className="admin-modal-close" aria-label={arabic ? 'إغلاق النافذة' : 'Close dialog'} disabled={busy} onClick={() => void close()}><IconX size={20}/></Button>
      </div>
      <ol className="sc-steps" aria-label={t('Supplier setup steps')}>
        {STEPS.map((label, index) => <li key={label} className={index === step ? 'active' : index < step ? 'done' : ''}>
          <button type="button" disabled={!supplierId || busy} aria-current={index === step ? 'step' : undefined} onClick={() => void goTo(index)}>
            <span className="sc-step-num">{index < step ? <IconCheck size={14}/> : index + 1}</span>{t(label)}
          </button>
        </li>)}
      </ol>
    </header>
    <div className="admin-modal-body sd-body">
      <h3 className="sc-current-step">{t(STEPS[step])}</h3>
      {error && <p className="notice warn" role="alert">{error}</p>}
      {duplicate && <section className="notice warn" role="alert" aria-label={t('Existing supplier match')}>
        <h3>{t('An existing supplier may match this company')}</h3>
        <p><strong>{duplicate.company_name}</strong> · {[duplicate.city, duplicate.country].filter(Boolean).join(', ') || t('Location not provided')}</p>
        <p>{t('CR number')}: {duplicate.cr_number || '—'} · {t('VAT number')}: {duplicate.vat_number || '—'}</p>
        <p>{t('Verification')}: {duplicate.verification_status || '—'} · {t('Products')}: {duplicate.products_count} · {t('Capabilities')}: {duplicate.capabilities_count} · {t('Contacts')}: {duplicate.contacts_count}</p>
        <div className="sc-actions">
          <Button type="button" onClick={() => { setSupplierId(duplicate.id); setDuplicate(null); setStep(1); }}>{t('Open existing supplier')}</Button>
          <Button type="button" variant="outline" onClick={() => { setSupplierId(duplicate.id); setDuplicate(null); setStep(1); }}>{t('Add products & capabilities')}</Button>
          <Button type="button" variant="outline" onClick={() => { setSupplierId(duplicate.id); setDuplicate(null); setStep(2); }}>{t('Add contact persons')}</Button>
          <Button type="button" variant="ghost" onClick={() => setDuplicate(null)}>{t('Review and continue editing')}</Button>
        </div>
      </section>}
      {step === 0 && <form className="sc-company" onSubmit={e => { e.preventDefault(); void next(); }}>
        <div className="sd-form-grid">{COMPANY_FIELDS.map(([key, label, type]) => <label className="field" key={key}>{t(label)}{key === 'name' && ' *'}
          <input type={type || 'text'} required={key === 'name'} aria-invalid={!!fieldErrors[key]} value={company[key] || ''} maxLength={key === 'business_phone' ? 30 : 300} onChange={e => setCompany({...company, [key]: e.target.value})}/>{fieldErrors[key] && <small role="alert">{fieldErrors[key]}</small>}</label>)}
          <label className="field sd-span">{t('Company description')}<textarea rows={3} maxLength={5000} value={company.description} onChange={e => setCompany({...company, description: e.target.value})}/></label>
        </div>
        <button type="submit" hidden/>
      </form>}
      {step === 1 && supplierId && <>
        <p className="sd-muted">{t('Save the supplier categories, then add the products this supplier actually supplies.')}</p>
        <CategoryPicker ref={picker} supplierId={supplierId} onSaved={onChanged}/>
        <ProductsBrands supplierId={supplierId} onChanged={onChanged}/>
      </>}
      {step === 2 && supplierId && <ContactsReview mode="contacts" supplierId={supplierId} detail={detail} onChanged={onChanged} onBusyChange={setBusy}/>}
      {step === 3 && supplierId && <ContactsReview mode="assignments" supplierId={supplierId} detail={detail} onChanged={onChanged} onBusyChange={setBusy} onBackToMaterials={() => setStep(1)}/>}
      {step === 4 && supplierId && <Review supplierId={supplierId} detail={detail.fetching ? undefined : detail.data} goTo={goTo}/>}
    </div>
    <footer className="admin-modal-footer sc-wizard-footer">
      <Button type="button" variant="outline" disabled={busy || step === 0} onClick={() => void goTo(step - 1)}>{t('Back')}</Button>
      <span className="sd-muted">{t('Step')} {step + 1} / {STEPS.length}</span>
      {step < STEPS.length - 1
        ? <Button type="button" disabled={busy} onClick={() => void next()}>{busy ? t('Saving...') : step === 0 && !supplierId ? t('Save draft & continue') : t('Save & continue')}</Button>
        : <Button type="button" disabled={busy || detail.fetching || !detail.data} onClick={() => void finish()}>{busy ? t('Saving...') : t('Create Supplier')}</Button>}
    </footer>
  </AdminModal>;
}

/* ------------------------------------------------------------------ step 4 */

function ContactsReview({supplierId, detail, onChanged, mode, onBackToMaterials, onBusyChange}: {supplierId: string; detail: {data?: Detail; loading: boolean; error?: Error; reload: () => void}; onChanged: () => void; mode: 'contacts' | 'assignments'; onBackToMaterials?: () => void; onBusyChange: (busy: boolean) => void}) {
  const {t} = useLocale();
  const toast = useToast();
  const base = `organizations/admin/suppliers/${supplierId}`;
  const selection = useApi<Selection>(`${base}/capability-selection`);
  const tree = useApi<CategoryTree>('organizations/admin/supplier-catalog/category-tree', {staleTimeMs: 300000});
  const products = useApi<ProductPage>(`${base}/catalog/products?limit=100`);
  const [extraProducts, setExtraProducts] = useState<ProductPage['items']>([]);
  const partners = useApi<{items: unknown[]}>(`${base}/brand-partners`);
  const [form, setForm] = useState({name: '', role: '', email: '', phone: '', fax: ''});
  const [editing, setEditing] = useState<{id: string; assignments: Record<string, Assignment>} | null>(null);
  const [assignmentSearch, setAssignmentSearch] = useState('');
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const saving = useRef(false);
  useEffect(() => {
    if (mode !== 'assignments' || !products.data || products.data.total <= 100) { setExtraProducts([]); return; }
    let cancelled = false;
    async function load() {
      const rows: ProductPage['items'] = [];
      for (let offset = 100; offset < (products.data?.total || 0); offset += 100) {
        const page = await api<ProductPage>(`${base}/catalog/products?limit=100&offset=${offset}`);
        rows.push(...page.items);
      }
      if (!cancelled) setExtraProducts(rows);
    }
    void load().catch(() => { if (!cancelled) setError(t('Could not load all supplier products. Please try again.')); });
    return () => { cancelled = true; };
  }, [base, mode, products.data, t]);
  const labels = useMemo(() => {
    const map = new Map<string, string>();
    for (const d of tree.data?.disciplines || []) for (const m of d.main_categories) {
      map.set(m.id, `${t(d.name)} · ${m.name_en}`);
      for (const s of m.subcategories) map.set(s.id, `${m.name_en} / ${s.name_en}`);
    }
    return map;
  }, [tree.data, t]);
  const categories = selection.data?.category_ids || [];
  const productsByCategory = useMemo(() => {
    const map = new Map<string, {id: string; name: string; description: string}[]>();
    for (const row of [...(products.data?.items || []), ...extraProducts]) {
      const list = map.get(row.category_id) || [];
      if (!list.some(p => p.id === row.material_id)) list.push({id: row.material_id, description: row.description, name: [row.description, row.brand, row.model].filter(Boolean).join(' · ')});
      map.set(row.category_id, list);
    }
    return map;
  }, [products.data, extraProducts]);

  async function addContact() {
    if (saving.current || (!form.name.trim() && !form.email.trim() && !form.phone.trim())) return;
    saving.current = true;
    setBusy(true); onBusyChange(true); setError('');
    try { await api(`${base}/contacts`, {method: 'POST', body: json(form)}); toast.success(t('Contact person added successfully')); setForm({name: '', role: '', email: '', phone: '', fax: ''}); detail.reload(); onChanged(); }
    catch (e) { const message=errorText(e, t('Could not add contact')); setError(message); toast.error(t('Could not add contact'), message); }
    finally { setBusy(false); onBusyChange(false); saving.current = false; }
  }
  function startAssign(contact: Contact) {
    const assignments: Record<string, Assignment> = {};
    for (const a of contact.assigned_capabilities || []) {
      assignments[a.category_id] = {category_id: a.category_id, material_ids: a.material_ids || [], is_primary: a.is_primary};
    }
    setEditing({id: contact.id, assignments});
  }
  async function saveAssignments() {
    if (!editing || saving.current) return;
    saving.current = true;
    setBusy(true); onBusyChange(true); setError('');
    try {
      await api(`${base}/contacts/${editing.id}/assignments`, {method: 'PUT', body: json({assignments: Object.values(editing.assignments)})});
      toast.success(t('Contact assignments saved')); setEditing(null); detail.reload(); onChanged();
    } catch (e) { const message=errorText(e, t('Could not save assignments')); setError(message); toast.error(t('Could not save assignments'), message); }
    finally { setBusy(false); onBusyChange(false); saving.current = false; }
  }
  const toggleCategory = (id: string, on: boolean) => setEditing(e => {
    if (!e) return e;
    const assignments = {...e.assignments};
    if (on) assignments[id] = {category_id: id, material_ids: [], is_primary: false}; else delete assignments[id];
    return {...e, assignments};
  });
  const patchAssignment = (id: string, next: Partial<Assignment>) => setEditing(e => e ? {...e, assignments: {...e.assignments, [id]: {...e.assignments[id], ...next}}} : e);

  const contacts = detail.data?.contacts || [];
  return <>
    {mode === 'assignments' && <div className="sd-stats sc-tiles">
      <div><strong>{categories.length}</strong><span>{t('Capability categories')}</span></div>
      <div><strong>{products.data?.total ?? '—'}</strong><span>{t('Products')}</span></div>
      <div><strong>{products.data?.facets.brands.length ?? '—'}</strong><span>{t('Product brands')}</span></div>
      <div><strong>{partners.data?.items.length ?? '—'}</strong><span>{t('Brand partners')}</span></div>
      <div><strong>{contacts.length}</strong><span>{t('Contacts')}</span></div>
    </div>}
    {mode === 'assignments' && !products.data?.total && <div className="notice warn"><p>{t('No materials have been added to this supplier yet. Add materials before assigning them to a contact.')}</p><Button type="button" variant="outline" onClick={onBackToMaterials}>{t('Back to Materials')}</Button></div>}
    {mode === 'assignments' && !categories.length && <p className="notice warn">{t('No capability categories selected. The supplier will not match RFQs until categories are added.')}</p>}
    <section className="sd-section">
      <header><h3>{t(mode === 'contacts' ? 'Contact Persons' : 'Contact assignments')}</h3></header>
      {mode === 'assignments' && <p className="sd-muted">{t('Assign each contact to the categories, and optionally the specific products, they handle. RFQ notifications for those products go to them first.')}</p>}
      <State loading={detail.loading && !detail.data} error={detail.error} retry={detail.reload}/>
      {contacts.map(contact => <div className="sd-contact" key={contact.id}>
        <header><div><h4>{contact.name || contact.email || t('Unnamed contact')}{contact.is_primary && <> <Badge tone="info">{t('Primary')}</Badge></>}</h4>
          <p className="sd-muted">{[contact.role, contact.email].filter(Boolean).join(' · ')}</p>
          <p className="sd-muted">{contact.assigned_capabilities?.length ? contact.assigned_capabilities.map(a => a.material_ids?.length ? `${a.category} (${a.material_ids.length} ${t('products')})` : a.category).join('; ') : t('No specific assignment')}</p></div>
          {mode === 'assignments' && <Button type="button" size="sm" variant="outline" disabled={!products.data?.total} onClick={() => editing?.id === contact.id ? setEditing(null) : startAssign(contact)}>{t('Assign categories & products')}</Button>}
        </header>
        {mode === 'assignments' && editing?.id === contact.id && <div className="sd-contact-edit">
          <label className="field">{t('Search supplier products')}<input type="search" value={assignmentSearch} onChange={event => setAssignmentSearch(event.target.value)}/></label>
          {categories.map(id => {
            const on = Boolean(editing.assignments[id]);
            const options = productsByCategory.get(id) || [];
            return <div key={id} className="sc-assign">
              <label className="sc-inline-check"><input type="checkbox" checked={on} onChange={e => toggleCategory(id, e.target.checked)}/>{labels.get(id) || id}</label>
              {on && <div className="sc-assign-body">
                <label className="sc-inline-check"><input type="checkbox" checked={editing.assignments[id].is_primary} onChange={e => patchAssignment(id, {is_primary: e.target.checked})}/>{t('Primary contact for this category')}</label>
                {options.length > 0 && <fieldset className="sd-checks"><legend>{t('Specific products (leave empty for the whole category)')}</legend>
                  <Button type="button" size="sm" variant="outline" onClick={() => patchAssignment(id, {material_ids: options.map(p => p.id)})}>{t('Select all products in category')}</Button>
                  {options.filter(p => p.name.toLocaleLowerCase().includes(assignmentSearch.toLocaleLowerCase())).map(p => <label key={p.id}><input type="checkbox" checked={editing.assignments[id].material_ids.includes(p.id)} onChange={e => patchAssignment(id, {material_ids: e.target.checked ? [...editing.assignments[id].material_ids, p.id] : editing.assignments[id].material_ids.filter(x => x !== p.id)})}/>{p.name}</label>)}
                </fieldset>}
              </div>}
            </div>;
          })}
          {!categories.length && <p className="sd-muted">{t('Select capability categories first')}</p>}
          <div className="sc-actions"><Button type="button" size="sm" variant="outline" onClick={() => setEditing(null)}>{t('Cancel')}</Button><Button type="button" size="sm" disabled={busy} onClick={() => void saveAssignments()}>{t('Save assignments')}</Button></div>
        </div>}
      </div>)}
      {mode === 'contacts' && <fieldset className="sc-fieldset"><legend>{t('Add contact')}</legend><div className="sd-form-grid">
        {(['name', 'role', 'email', 'phone', 'fax'] as const).map(key => <label className="field" key={key}>{t(key === 'name' ? 'Full name' : key === 'role' ? 'Designation' : key === 'email' ? 'Email addresses' : key === 'phone' ? 'Mobile / telephone numbers' : 'Fax')}
          <input type={key === 'email' ? 'email' : key === 'phone' || key === 'fax' ? 'tel' : 'text'} multiple={key === 'email'} value={form[key]} onChange={e => setForm({...form, [key]: e.target.value})}/></label>)}
      </div><div className="sc-actions"><Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void addContact()}><IconPlus size={15}/>{t('Add contact')}</Button></div></fieldset>}
      {error && <p className="notice warn" role="alert">{error}</p>}
    </section>
  </>;
}

function Review({supplierId, detail, goTo}: {supplierId: string; detail?: Detail; goTo: (step: number) => Promise<void>}) {
  const {t} = useLocale();
  const partners = useApi<{items: {id: string; brand: string}[]}>(`organizations/admin/suppliers/${supplierId}/brand-partners`);
  const products = useApi<ProductPage>(`organizations/admin/suppliers/${supplierId}/catalog/products?limit=20`);
  if (!detail) return <p className="sd-muted">{t('Loading supplier review...')}</p>;
  const capabilities = detail.capabilities || [];
  return <div className="sc-review">
    <section className="sd-section"><header><h3>{t('Company Details')}</h3><Button type="button" variant="outline" size="sm" onClick={() => void goTo(0)}>{t('Edit')}</Button></header>
      <p>{detail.company.name} · {[detail.company.city, detail.company.country].filter(Boolean).join(', ')}</p>
      <p className="sd-muted">{[detail.company.address, detail.company.business_email, detail.company.business_phone].filter(Boolean).join(' · ')}</p>
    </section>
    <section className="sd-section"><header><h3>{t('Materials, Products & Brands')}</h3><Button type="button" variant="outline" size="sm" onClick={() => void goTo(1)}>{t('Edit')}</Button></header>
      {capabilities.map(cap => <p key={cap.id}>{[cap.main_category, cap.subcategory].filter(Boolean).join(' / ')} · {cap.materials.map(m => m.name).join(', ') || t('No products added')}</p>)}
      {!capabilities.length && <p className="sd-muted">{t('No categories or products added')}</p>}
      <p><strong>{t('Products')}:</strong> {products.data?.total ?? 0}</p>
      {products.data?.items.map(item => <p className="sd-muted" key={item.id}>{[item.description, item.brand, item.model].filter(Boolean).join(' · ')}</p>)}
      <p><strong>{t('Brand partners')}:</strong> {partners.data?.items.map(item => item.brand).join(', ') || t('None')}</p>
    </section>
    <section className="sd-section"><header><h3>{t('Contact Persons')}</h3><Button type="button" variant="outline" size="sm" onClick={() => void goTo(2)}>{t('Edit')}</Button></header>
      {detail.contacts.map(contact => <p key={contact.id}>{contact.name || contact.email} · {contact.role || ''}</p>)}
      {!detail.contacts.length && <p className="sd-muted">{t('No contacts added')}</p>}
    </section>
    <section className="sd-section"><header><h3>{t('Contact assignments')}</h3><Button type="button" variant="outline" size="sm" onClick={() => void goTo(3)}>{t('Edit')}</Button></header>
      {detail.contacts.map(contact => <p key={contact.id}>{contact.name || contact.email}: {contact.assigned_capabilities?.map(a => `${a.category}${a.materials.length ? ` (${a.materials.join(', ')})` : ''}`).join('; ') || t('No specific assignments')}</p>)}
    </section>
  </div>;
}
