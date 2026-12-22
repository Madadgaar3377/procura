"use client";

import { useEffect, useState, type ReactNode } from 'react';
import {
  IconAdjustmentsHorizontal, IconAlertCircle, IconBookmarkFilled, IconChevronDown, IconFileSpreadsheet, IconInfoCircle, IconMapPin, IconSearch, IconSend, IconX,
} from '@tabler/icons-react';
import type { Schemas } from '@/lib/api/generated/schema';
import {
  activeFilterCount, ADVANCED_FILTER_KEYS, emptySupplierQuery, FALLBACK_NOTICE, POTENTIAL_PRODUCT_NOTICE, FILTER_KEYS, INVITATION_FILTERS, invitationKey,
  isPotential, isProductMatch, locationCoverage, LOCATION_KIND_LABELS, MATCH_TYPE_FILTERS, QUOTATION_FILTERS, SORTS,
  type FilterKey, type Match, type SupplierAction, type SupplierQuery, type SupplierView,
} from './matching-model';
import {
  ActionsMenu, BRAND_LABELS, brandStatus, CompanyMark, InvitationBadge, LocationBadge, MatchBadge, Sheet, VerifiedMark, type ActionContext,
} from './matching-ui';
import { EmptyRow, ErrorRow, Pager, SkeletonRows, type Translate } from './matching-panels';
import styles from './matched-suppliers.module.css';

type MatchResults = Schemas['MatchResults'];
type TextKey = 'q' | 'location' | 'brand';

const FILTER_NAMES: Record<FilterKey, string> = {
  discipline: 'Discipline', main_category_id: 'Main category', subcategory_id: 'Sub category', match_type: 'Match type',
  location: 'Location', brand: 'Brand', quotation: 'Quotation status', invitation: 'Invitation status',
};

function Choice({ label, value, all, options, onChange, tr }: {
  label: string; value: string; all: string; options: [string, string][]; onChange: (value: string) => void; tr: Translate;
}) {
  return <label className={styles.field}><span className={styles.fieldLabel}>{tr(label)}</span>
    <select value={value} data-active={!!all && !!value} onChange={event => onChange(event.target.value)}>
      {all && <option value="">{tr(all)}</option>}
      {options.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
    </select></label>;
}

function SupplierToolbar({ view, query, setQuery, options, tr }: {
  view: SupplierView; query: SupplierQuery; setQuery: (next: Partial<SupplierQuery>) => void; options?: MatchResults['filter_options']; tr: Translate;
}) {
  const [draft, setDraft] = useState<Record<TextKey, string>>({ q: query.q, location: query.location, brand: query.brand });
  const [open, setOpen] = useState(false);
  // Text inputs commit after a short pause so typing does not send a request per keystroke.
  useEffect(() => { setDraft({ q: query.q, location: query.location, brand: query.brand }); }, [query.q, query.location, query.brand]);
  useEffect(() => {
    const next = { q: draft.q.trim(), location: draft.location.trim(), brand: draft.brand.trim() };
    if (next.q === query.q && next.location === query.location && next.brand === query.brand) return;
    const timer = window.setTimeout(() => setQuery(next), 400);
    return () => window.clearTimeout(timer);
  }, [draft, query.q, query.location, query.brand]); // eslint-disable-line react-hooks/exhaustive-deps
  const type = (key: TextKey, value: string) => setDraft(current => ({ ...current, [key]: value }));
  const filters = activeFilterCount(query);
  const subcategories = (options?.subcategories || []).filter(sub => !query.main_category_id || sub.parent_id === query.main_category_id);
  const clearAll = () => { setDraft({ q: '', location: '', brand: '' }); setQuery({ ...emptySupplierQuery(), sort: query.sort, limit: query.limit }); };
  const translated = (values: Record<string, string>) => Object.entries(values).map(([key, label]) => [key, tr(label)] as [string, string]);
  const valueName = (key: FilterKey, value: string) => key === 'match_type' ? tr(MATCH_TYPE_FILTERS[value] || value)
    : key === 'quotation' ? tr(QUOTATION_FILTERS[value] || value) : key === 'invitation' ? tr(INVITATION_FILTERS[value] || value)
    : key === 'main_category_id' ? options?.main_categories?.find(row => row.id === value)?.name || value
    : key === 'subcategory_id' ? options?.subcategories?.find(row => row.id === value)?.name || value : value;
  const chips: { key: FilterKey | 'q'; label: string; value: string }[] = [
    ...(query.q ? [{ key: 'q' as const, label: tr('Search'), value: query.q }] : []),
    ...FILTER_KEYS.filter(key => query[key]).map(key => ({ key, label: tr(FILTER_NAMES[key]), value: valueName(key, query[key]) })),
  ];
  const remove = (key: FilterKey | 'q') => {
    if (key === 'q' || key === 'location' || key === 'brand') type(key, '');
    setQuery(key === 'main_category_id' ? { main_category_id: '', subcategory_id: '' } : { [key]: '' });
  };
  const matchType = <Choice label="Match type" value={query.match_type} all="All match types" options={translated(MATCH_TYPE_FILTERS)}
    onChange={value => setQuery({ match_type: value })} tr={tr}/>;
  const invitation = <Choice label="Invitation status" value={query.invitation} all="Any invitation status" options={translated(INVITATION_FILTERS)}
    onChange={value => setQuery({ invitation: value })} tr={tr}/>;
  const quotation = <Choice label="Quotation status" value={query.quotation} all="Any quotation status" options={translated(QUOTATION_FILTERS)}
    onChange={value => setQuery({ quotation: value })} tr={tr}/>;
  const sort = <Choice label="Sort by" value={query.sort} all="" options={translated(SORTS)} onChange={value => setQuery({ sort: value })} tr={tr}/>;
  const location = <label className={styles.field}><span className={styles.fieldLabel}>{tr('Location')}</span>
    <span className={styles.inputIcon}><IconMapPin size={14} aria-hidden="true"/>
      <input value={draft.location} maxLength={100} placeholder={tr('Any city')} data-active={!!query.location} onChange={event => type('location', event.target.value)}/></span></label>;
  return <div className={styles.filterBar}>
    <div className={styles.filterRow} role="search" aria-label={tr('Search and filter suppliers')}>
      <label className={styles.search}><IconSearch size={15} aria-hidden="true"/><span className={styles.srOnly}>{tr('Search suppliers')}</span>
        <input type="search" value={draft.q} maxLength={120} placeholder={tr('Search supplier name')} onChange={event => type('q', event.target.value)}
          onKeyDown={event => { if (event.key === 'Enter') setQuery({ q: draft.q.trim() }); }}/></label>
      <div className={styles.quickFilters}>{matchType}{location}{invitation}{quotation}{sort}</div>
      <button type="button" className={styles.filterToggle} aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen(true)}>
        <IconAdjustmentsHorizontal size={15}/>{tr('Filters')}{filters > 0 && <span className={styles.count}>{filters}</span>}</button>
    </div>
    {chips.length > 0 && <div className={styles.chipRow} aria-label={tr('Active filters')} role="group">
      {chips.map(chip => <span key={chip.key} className={styles.filterChip}><span>{chip.label}: <strong>{chip.value}</strong></span>
        <button type="button" onClick={() => remove(chip.key)} aria-label={`${tr('Remove filter')}: ${chip.label}`}><IconX size={12}/></button></span>)}
      <button type="button" className={styles.textLink} onClick={clearAll}>{tr('Clear filters')}</button>
    </div>}
    <Sheet id={`matching-filters-${view}`} open={open} onClose={() => setOpen(false)} size="sm" tr={tr} title={tr('Advanced filters')}
      description={<p className={styles.muted}>{tr('Filters are applied on the server across every page of results.')}</p>}
      footer={<><button type="button" className={styles.secondaryButton} onClick={clearAll} disabled={!filters && !query.q}>{tr('Clear filters')}</button>
        <button type="button" className={styles.primaryButton} onClick={() => setOpen(false)}>{tr('Show results')}</button></>}>
      <div className={styles.filterForm}>
        <fieldset><legend>{tr('Matching')}</legend>{matchType}{sort}</fieldset>
        <fieldset><legend>{tr('Status')}</legend>{invitation}{quotation}</fieldset>
        <fieldset><legend>{tr('Classification')}</legend>
          <Choice label="Discipline" value={query.discipline} all="All disciplines" options={(options?.disciplines || []).map(name => [name, name])}
            onChange={value => setQuery({ discipline: value })} tr={tr}/>
          <Choice label="Main category" value={query.main_category_id} all="All main categories"
            options={(options?.main_categories || []).map(row => [row.id, row.name])} onChange={value => setQuery({ main_category_id: value, subcategory_id: '' })} tr={tr}/>
          <Choice label="Sub category" value={query.subcategory_id} all="All sub categories" options={subcategories.map(row => [row.id, row.name])}
            onChange={value => setQuery({ subcategory_id: value })} tr={tr}/>
        </fieldset>
        <fieldset><legend>{tr('Supplier')}</legend>{location}
          <label className={styles.field}><span className={styles.fieldLabel}>{tr('Brand')}</span>
            <input value={draft.brand} maxLength={100} placeholder={tr('Any brand')} data-active={!!query.brand} onChange={event => type('brand', event.target.value)}/></label>
        </fieldset>
        {ADVANCED_FILTER_KEYS.some(key => query[key]) && <p className={styles.muted}>{tr('Classification and brand filters narrow the results to suppliers with saved evidence for them.')}</p>}
      </div>
    </Sheet>
  </div>;
}

function ItemOutcomes({ rows, tr }: { rows?: MatchResults['item_summaries']; tr: Translate }) {
  if (!rows?.length) return null;
  const stage: Record<string, string> = {
    product: 'Product match', subcategory: 'Subcategory fallback', main_category: 'Main category fallback', no_match: 'No match',
  };
  return <details className={styles.outcomes} open={rows.some(row => row.stage !== 'product') && rows.length <= 5}>
    <summary>{tr('Matching outcome per RFQ item')}<span className={styles.count}>{rows.length}</span></summary>
    <ul>
      {rows.map(row => <li key={row.item_id} data-stage={row.stage}>
        <span>{row.line_number ? `${row.line_number}. ` : ''}{row.description}</span>
        <span className={styles.pill} data-stage={row.stage}>{tr(stage[row.stage])}</span>
        <small>{row.explanation}</small></li>)}
    </ul>
  </details>;
}

/** Explains what this tab contains; potential suppliers are never presented as confirmed matches. */
function ScopeNote({ view, tr }: { view: SupplierView; tr: Translate }) {
  const text = view === 'product'
    ? tr('Confirmed product matches list a requested product in their own product data. Only these suppliers are invited automatically, under the existing eligibility rules.')
    : view === 'potential'
      ? `${tr(FALLBACK_NOTICE)} ${tr('Potential suppliers list a related product or hold a relevant category, but do not confirm the requested product. They are never invited automatically.')}`
      : tr('Total results combine product matches and potential suppliers. Only product matches are invited automatically.');
  return <p className={styles.callout} data-tone={view === 'potential' ? 'warning' : 'info'}>
    {view === 'potential' ? <IconAlertCircle size={16}/> : <IconInfoCircle size={16}/>}<span>{text}</span></p>;
}

function ExpandedDetails({ match, city, onDetails, tr }: { match: Match; city?: string | null; onDetails: () => void; tr: Translate }) {
  const lines = match.item_matches || [];
  const brand = brandStatus(match);
  const requested = lines.find(line => line.brand_requested)?.brand_requested;
  const category = [...new Set([...lines.map(line => line.category), ...(match.matched_categories || [])].filter(Boolean))].join(' · ');
  const product = isProductMatch(match);
  return <div className={styles.details}>
    <div>
      <h4>{product ? tr('Why this supplier matched') : isPotential(match) ? tr('Why this supplier is a potential supplier') : tr('Why this supplier is not eligible')}</h4>
      {lines.length ? <ul className={styles.matchedItems} aria-label={tr('Matched RFQ items')}>
        {lines.map(line => <li key={line.item_id}>
          <span>{line.line_number ? `${line.line_number}. ` : ''}{line.rfq_description}</span>
          <small>{[tr(line.match_label), line.supplier_product ? `${tr('Supplier product')}: ${line.supplier_product}` : null,
            line.supplier_product && line.evidence_source ? tr(line.evidence_source) : null].filter(Boolean).join(' · ')}</small>
          {line.unconfirmed_terms && <small>{tr('Not found in any supplier product data; confirm in the quotation')}: {line.unconfirmed_terms}</small>}
          {!line.availability_confirmed && <small>{tr(line.match_type === 'potential_product' ? POTENTIAL_PRODUCT_NOTICE : FALLBACK_NOTICE)}{line.related_product ? ` ${tr('Related listing')}: ${line.related_product}` : ''}</small>}
        </li>)}
      </ul> : <p className={styles.muted}>{tr('No item-level matching detail was recorded for this supplier.')}</p>}
    </div>
    <dl className={styles.facts}>
      <div><dt>{tr('Category')}</dt><dd>{category || '—'}</dd></div>
      <div><dt>{tr('Brand')}</dt><dd>{tr(BRAND_LABELS[brand] || 'Brand not stated')}{requested ? ` (${requested})` : ''}</dd></div>
      <div className={styles.showTablet}><dt>{tr('Location coverage')}</dt><dd>{tr(LOCATION_KIND_LABELS[locationCoverage(match, city)])}</dd></div>
      <div><dt>{tr('Service locations')}</dt><dd>{match.service_locations?.length ? match.service_locations.join(', ') : '—'}</dd></div>
      <div><dt>{tr('Pricing')}</dt><dd>{match.saved_price_available ? tr('Saved price available') : tr('Manual pricing required')}</dd></div>
      <div className={styles.factAction}><button type="button" className={styles.textLink} onClick={onDetails}>{tr('Open full supplier details')}</button></div>
    </dl>
  </div>;
}

function MatchedProduct({ match, tr }: { match: Match; tr: Translate }) {
  const lines = match.item_matches || [];
  const confirmed = lines.filter(line => line.availability_confirmed);
  const shown = confirmed[0] || lines[0];
  const extra = Math.max(0, (confirmed.length || lines.length) - 1);
  const more = extra ? <span className={styles.more}>+{extra} {tr(extra === 1 ? 'more item' : 'more items')}</span> : null;
  if (shown?.supplier_product) {
    // The RFQ line is only repeated when it reads differently from the supplier's product.
    const same = shown.supplier_product.trim().toLocaleLowerCase() === shown.rfq_description.trim().toLocaleLowerCase();
    return <div className={styles.productCell}>
      <span className={styles.clamp} title={shown.supplier_product}>{shown.supplier_product}</span>
      {(!same || more) && <small>{!same && <span className={styles.clampOne} title={shown.rfq_description}>{tr('For')}: {shown.rfq_description}</span>}{more}</small>}
    </div>;
  }
  const category = shown?.category || match.matched_categories?.[0];
  return <div className={styles.productCell}>
    <span className={styles.clamp} title={category || undefined}>{category || shown?.rfq_description || '—'}</span>
    <small className={styles.notConfirmed}>{tr('Product availability not confirmed')}{more && <> · {more}</>}</small>
  </div>;
}

function SupplierRow({ match, city, columns, selectable, selected, onSelect, expanded, onExpand, saved, can, busy, onAction, tr }: {
  match: Match; city?: string | null; columns: number; selectable: boolean; selected: boolean; onSelect: (checked: boolean) => void;
  expanded: boolean; onExpand: () => void; saved: boolean; can: ActionContext; busy: boolean;
  onAction: (match: Match, action: SupplierAction) => void; tr: Translate;
}) {
  const detailsId = `match-details-${match.id}`;
  const name = match.supplier_name || tr('Supplier profile');
  return <>
    <tr className={styles.supplierRow} data-expanded={expanded} data-selected={selected} data-recommended={isProductMatch(match)} aria-busy={busy}
      onClick={event => { if (!(event.target as HTMLElement).closest('a,button,input,label,[role="menu"]')) onAction(match, 'details'); }}>
      {selectable && <td data-cell="select" className={styles.checkCol}>
        <input type="checkbox" checked={selected} disabled={busy} aria-label={`${tr('Select')} ${name}`} onChange={event => onSelect(event.target.checked)}/>
      </td>}
      <td data-cell="expand" className={styles.expandCol}><button type="button" className={styles.expand} aria-expanded={expanded} aria-controls={detailsId}
        aria-label={`${tr('Matching details')}: ${name}`} onClick={onExpand}><IconChevronDown size={16}/></button></td>
      <td data-cell="supplier"><div className={styles.supplierCell}>
        <CompanyMark name={match.supplier_name} logo={match.logo_url}/>
        <div className={styles.supplierText}>
          <button type="button" className={styles.supplierName} onClick={() => onAction(match, 'details')} title={tr('View details')}>{name}</button>
          <span className={styles.supplierMeta}><VerifiedMark match={match} tr={tr}/>
            {saved && <span className={styles.shortlisted}><IconBookmarkFilled size={12}/>{tr('Shortlisted')}</span>}</span>
        </div>
      </div></td>
      <td data-cell="product"><MatchedProduct match={match} tr={tr}/></td>
      <td data-cell="type"><MatchBadge match={match} tr={tr}/></td>
      <td data-cell="location" className={styles.hideTablet}><LocationBadge match={match} city={city} tr={tr}/></td>
      <td data-cell="invitation"><InvitationBadge match={match} tr={tr}/></td>
      <td data-cell="actions" className={styles.actionCol}>
        <ActionsMenu match={match} can={can} saved={saved} busy={busy} onAction={onAction} tr={tr}/></td>
    </tr>
    {expanded && <tr className={styles.detailsRow} id={detailsId}><td colSpan={columns}>
      <ExpandedDetails match={match} city={city} onDetails={() => onAction(match, 'details')} tr={tr}/></td></tr>}
  </>;
}

export function SupplierPanel({ view, label, pagerLabel, query, setQuery, result, city, saved, can, busyIds, onAction, inviteMany, selectedIds, onSelectionChange, onExport, busyMatching, tr, arabic }: {
  view: SupplierView; label: string; pagerLabel: string; query: SupplierQuery; setQuery: (next: Partial<SupplierQuery>) => void;
  result: { data?: MatchResults; loading: boolean; fetching: boolean; error?: Error; reload: () => void };
  city?: string | null; saved: (id: string) => boolean; can: ActionContext; busyIds: string[];
  onAction: (match: Match, action: SupplierAction) => void; inviteMany: (ids: string[]) => Promise<boolean>;
  selectedIds: string[]; onSelectionChange: (ids: string[]) => void; onExport: () => void;
  busyMatching: boolean; tr: Translate; arabic: boolean;
}) {
  const [expanded, setExpanded] = useState('');
  const [inviting, setInviting] = useState(false);
  const data = result.data;
  const rows = data?.matches || [];
  const total = data?.page_total ?? (view === 'product' ? data?.product_matches : view === 'potential' ? data?.potential_suppliers : data?.total_results) ?? 0;
  const filtered = activeFilterCount(query) > 0 || !!query.q;
  const selectable = true;
  const pageIds = rows.map(row => row.supplier_org_id);
  const invitableIds = new Set(rows.filter(row => isPotential(row) && invitationKey(row) === 'not_invited').map(row => row.supplier_org_id));
  const invitableChosen = selectedIds.filter(id => invitableIds.has(id));
  const columns = 8;
  const nameSort = query.sort === 'name' ? 'ascending' : query.sort === 'name_desc' ? 'descending' : 'none';
  const empty = view === 'product' ? tr('No supplier lists the requested products in its own product data.')
    : view === 'potential' ? tr('No potential suppliers: category fallback was not needed or found no supplier.')
    : tr('No supplier results recorded yet.');
  const clear = () => setQuery({ ...emptySupplierQuery(), sort: query.sort, limit: query.limit });
  const inviteSelected = async () => {
    if (inviting || !invitableChosen.length) return;
    setInviting(true);
    try { if (await inviteMany(invitableChosen)) onSelectionChange(selectedIds.filter(id => !invitableIds.has(id))); } finally { setInviting(false); }
  };
  let body: ReactNode;
  if (result.error && !data) body = <ErrorRow error={result.error} retry={result.reload} columns={columns} tr={tr}/>;
  else if (result.loading && !data) body = <SkeletonRows rows={query.limit} columns={columns}/>;
  else if (!rows.length) body = <EmptyRow columns={columns}>{filtered
    ? <><strong>{tr('No suppliers match these filters.')}</strong><span>{tr('Try removing a filter or searching for another supplier.')}</span>
      <button type="button" className={styles.secondaryButton} onClick={clear}>{tr('Clear filters')}</button></>
    : busyMatching ? <><strong>{tr('Matching is underway.')}</strong><span>{tr('Suppliers will appear here as soon as they are evaluated.')}</span></>
    : <><strong>{empty}</strong>{view === 'product' && data?.explanation && <span>{data.explanation}</span>}</>}</EmptyRow>;
  else body = rows.map(match => <SupplierRow key={match.id} match={match} city={city} columns={columns} selectable={selectable}
    selected={selectedIds.includes(match.supplier_org_id)}
    onSelect={checked => onSelectionChange(checked ? [...new Set([...selectedIds, match.supplier_org_id])] : selectedIds.filter(id => id !== match.supplier_org_id))}
    expanded={expanded === match.id} onExpand={() => setExpanded(value => value === match.id ? '' : match.id)}
    saved={saved(match.supplier_org_id)} can={can} busy={busyIds.includes(match.supplier_org_id) || (inviting && invitableChosen.includes(match.supplier_org_id))}
    onAction={onAction} tr={tr}/>);
  const allSelected = pageIds.length > 0 && pageIds.every(id => selectedIds.includes(id));
  return <div className={styles.panelBody}>
    <ScopeNote view={view} tr={tr}/>
    <SupplierToolbar view={view} query={query} setQuery={setQuery} options={data?.filter_options} tr={tr}/>
    {view === 'product' && <ItemOutcomes rows={data?.item_summaries} tr={tr}/>}
    {selectedIds.length > 0 ? <div className={styles.bulkBar} role="region" aria-label={tr('Bulk actions')}>
      <span role="status">{selectedIds.length} {tr(selectedIds.length === 1 ? 'supplier selected' : 'suppliers selected')}</span>
      <button type="button" className={styles.primaryButton} disabled={inviting} onClick={onExport}>
        <IconFileSpreadsheet size={15}/>{tr('Export Selected to Excel')}</button>
      {view === 'potential' && can.invite && invitableChosen.length > 0 && <button type="button" className={styles.secondaryButton} disabled={inviting} onClick={() => void inviteSelected()}>
        <IconSend size={15}/>{inviting ? tr('Sending…') : `${tr('Invite selected')} (${invitableChosen.length})`}</button>}
      <button type="button" className={styles.textLink} disabled={inviting} onClick={() => onSelectionChange([])}>{tr('Clear Selection')}</button>
    </div> : <div className={styles.toolbar} style={{ justifyContent: 'flex-end', alignItems: 'center', gap: '10px' }}>
      <span className={styles.muted}>{tr('Select suppliers using the checkboxes to export to Excel.')}</span>
      <button type="button" className={styles.secondaryButton} disabled title={tr('Select at least one supplier before exporting.')}>
        <IconFileSpreadsheet size={15}/>{tr('Export Selected to Excel')}</button>
    </div>}
    <div className={styles.tableWrap} data-busy={result.fetching && !!data} aria-busy={result.fetching}>
      <table className={`${styles.table} ${styles.supplierTable}`}>
        <caption className={styles.srOnly}>{label}</caption>
        <thead><tr>
          <th scope="col" className={styles.checkCol}><input type="checkbox" checked={allSelected} disabled={!pageIds.length || inviting}
            aria-label={tr('Select all suppliers on this page')}
            onChange={event => onSelectionChange(event.target.checked ? [...new Set([...selectedIds, ...pageIds])] : selectedIds.filter(id => !pageIds.includes(id)))}/></th>
          <th scope="col" className={styles.expandCol}><span className={styles.srOnly}>{tr('Details')}</span></th>
          <th scope="col" aria-sort={nameSort}><button type="button" className={styles.sortButton}
            onClick={() => setQuery({ sort: query.sort === 'name' ? 'name_desc' : 'name' })}>{tr('Supplier')}<IconChevronDown size={13} data-dir={nameSort}/></button></th>
          <th scope="col">{tr('Matched product')}</th>
          <th scope="col">{tr('Match type')}</th>
          <th scope="col" className={styles.hideTablet}>{tr('Location coverage')}</th>
          <th scope="col">{tr('Invitation status')}</th>
          <th scope="col" className={styles.actionCol}><span className={styles.srOnly}>{tr('Actions')}</span></th>
        </tr></thead>
        <tbody>{body}</tbody>
      </table>
    </div>
    <Pager offset={query.offset} limit={query.limit} total={total} noun="suppliers" label={pagerLabel}
      busy={result.fetching} onChange={page => setQuery(page)} tr={tr} arabic={arabic}/>
  </div>;
}
