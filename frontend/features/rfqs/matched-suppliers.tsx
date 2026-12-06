"use client";

import { useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import {
  IconAdjustmentsHorizontal, IconArrowUpRight, IconChevronDown, IconCircleCheck, IconMapPin, IconRefresh, IconSearch,
  IconStar, IconStarFilled, IconX,
} from '@tabler/icons-react';
import { api, json } from '@/lib/api/client';
import { useApi } from '@/lib/api/use-api';
import { useServerList } from '@/features/shared/server-list';
import type { Schemas } from '@/lib/api/generated/schema';
import { useSession } from '@/features/auth/session';
import { State } from '@/features/shared/ui';
import { Button } from '@/components/ui/button';
import { useLocale } from '@/lib/locale';
import { useToast } from '@/features/shared/toast';
import {
  activeFilterCount, bestMatchType, deliveryLabel, eligibilityReason, emptySupplierQuery, FALLBACK_NOTICE, initialViews,
  invitationResultsPath, isPotential, isProductMatch, isSubmitted, isSupplierView, MATCH_LABELS, matchingState,
  notificationsPath, supplierResultsPath, TABS, toTab,
  type Match, type SupplierQuery, type SupplierView, type Tab, type ViewState,
} from './matching-model';
import styles from './matched-suppliers.module.css';
import { matchingArabic } from './matching-copy';
import { AdminMatchingDiagnostics } from './admin-matching-diagnostics';
import {
  EmptyRow, ErrorRow, InvitationsPanel, NotificationsPanel, Pager, QuotationsPanel, SkeletonRows,
  type NotificationRecord, type NotificationRecords, type QuotationsSummary, type Translate,
} from './matching-panels';

type Favorite = { supplier_org_id: string; name: string; profile_url?: string | null };
type MatchResults = Schemas['MatchResults'];

const TAB_LABELS: Record<Tab, string> = {
  product: 'Product Matches', potential: 'Potential Suppliers', total: 'Total Results',
  invitations: 'Invitations', quotations: 'Quotations', notifications: 'Notifications',
};
// Server-side match_type filter values (strongest saved evidence per supplier).
const MATCH_TYPES: Record<string, string> = {
  exact: 'Exact Product Match', product: 'Fuzzy Product Match', capability: 'Subcategory Match', broad: 'Main Category Match',
};
const STRENGTH: Record<string, string> = { exact_product: 'exact', fuzzy_product: 'product', subcategory: 'capability', main_category: 'broad' };
const LOCATION_LABELS: Record<string, string> = {
  covered: 'Delivery city covered', not_covered: 'Serves other cities', unknown: 'Coverage not stated',
  not_specified: 'Delivery city not specified', invalid_city: 'Delivery city needs correction', country_conflict: 'Different country',
};
const BRAND_LABELS: Record<string, string> = {
  confirmed: 'Requested brand listed', conflict: 'Different brands listed', unconfirmed: 'Brand not stated', not_requested: 'No brand requested',
};
const SORTS: Record<string, string> = { relevance: 'Best match', score: 'Match score', name: 'Name A–Z', name_desc: 'Name Z–A' };

function reasonText(match: Match, tr: Translate) {
  const reasons: Record<string, string> = {
    location: tr('Delivery location not covered'), verification: tr('Company verification required'),
    approval: tr('Capability approval pending'), inactive: tr('Supplier is currently inactive'),
    capability: tr('Required material capability not found'), coverage: tr('Delivery coverage unconfirmed'),
    brand: tr('Mandatory brand not confirmed in saved supplier data'), broad_category: tr('Category capability only — product evidence required'),
    qualifications: tr('Required project qualifications missing'), rejected: tr('Capability was not approved'),
    requirements: tr('Does not meet all RFQ requirements'),
  };
  return reasons[eligibilityReason(match)] || tr('Does not meet all RFQ requirements');
}

function SupplierRow({ match, city, favorite, toggle, expanded, onExpand, invite, tr }: {
  match: Match; city?: string; favorite: boolean; toggle: (id: string, saved: boolean) => Promise<void>;
  expanded: boolean; onExpand: () => void; invite?: (match: Match) => Promise<void>; tr: Translate;
}) {
  const [busy, setBusy] = useState(false);
  const product = isProductMatch(match);
  const potential = isPotential(match);
  const lines = match.item_matches || [];
  const first = lines.find(line => line.availability_confirmed) || lines[0];
  const type = bestMatchType(match);
  const location = first?.location || (match.service_coverage_status === 'covered' ? 'covered' : undefined);
  const coverage = location === 'covered' ? { tone: 'positive', text: city || tr('Covered') }
    : location === 'not_covered' || location === 'country_conflict' ? { tone: 'warning', text: tr(LOCATION_LABELS[location]) }
    : { tone: 'neutral', text: match.service_locations?.[0] || tr(LOCATION_LABELS[location || 'unknown'] || 'Coverage not stated') };
  const brandStatus = lines.map(line => line.brand).find(value => value && value !== 'not_requested') || 'not_requested';
  const invitation = match.invitation_status === 'accepted' ? tr('Accepted') : match.invitation_status === 'declined' ? tr('Declined')
    : match.invitation_status ? tr('Invited') : tr('Not invited');
  const category = first?.category || match.matched_categories?.[0] || '';
  const detailsId = `match-details-${match.id}`;
  const name = match.supplier_name || tr('Supplier profile');
  return <>
    <tr className={styles.supplierRow} data-expanded={expanded} data-recommended={product}>
      <td className={styles.expandCol}><button type="button" className={styles.expand} aria-expanded={expanded} aria-controls={detailsId}
        aria-label={`${tr('Matching details')}: ${name}`} onClick={onExpand}><IconChevronDown size={16}/></button></td>
      <td><span className={styles.supplierName}>
        {match.profile_url ? <Link href={match.profile_url}>{name}</Link> : <span>{name}</span>}
        {match.verification_status === 'verified'
          ? <span className={styles.verified} title={tr('Verified company')}><IconCircleCheck size={13}/><span>{tr('Verified')}</span></span>
          : <span className={styles.unverified}>{tr('Verification pending')}</span>}
      </span></td>
      <td className={styles.hideSm}><span className={styles.stack}>
        <span className={styles.product} title={first?.rfq_description}>{first?.rfq_description || '—'}</span>
        <small className={styles.muted} title={first?.supplier_product || undefined}>
          {first?.supplier_product ? `${tr('Supplier product')}: ${first.supplier_product}` : tr('Product availability not confirmed')}</small>
      </span></td>
      <td>{type ? <span className={styles.tag} data-strength={STRENGTH[type]}>{tr(MATCH_LABELS[type])}</span>
        : <span className={styles.tag} data-strength="ineligible" title={reasonText(match, tr)}>{tr('Not eligible')}</span>}</td>
      <td className={styles.hideMd}>{category || '—'}</td>
      <td className={styles.num}>{lines.filter(line => product ? line.availability_confirmed : true).length || match.matched_item_count || 0}</td>
      <td className={styles.hideSm}><span className={styles.coverage} data-tone={coverage.tone}><IconMapPin size={13}/>{coverage.text}</span></td>
      <td className={styles.hideMd}>{tr(BRAND_LABELS[brandStatus] || 'Brand not stated')}</td>
      <td className={styles.hideMd}>{invitation}</td>
      <td className={styles.actionCol}><div className={styles.rowActions}>
        {potential && invite && !match.invitation_status && <button type="button" className={styles.textLink} disabled={busy}
          onClick={async () => { setBusy(true); try { await invite(match); } finally { setBusy(false); } }}>{tr('Invite')}</button>}
        {match.profile_url && <Link className={styles.textLink} href={match.profile_url} aria-label={`${tr('View profile')}: ${name}`}>{tr('Profile')}<IconArrowUpRight size={13} className={styles.flip}/></Link>}
        <button type="button" className={styles.favorite} disabled={busy}
          aria-label={`${favorite ? tr('Remove from favorites') : tr('Save as favorite')}: ${match.supplier_name}`}
          aria-pressed={favorite} onClick={async () => { setBusy(true); try { await toggle(match.supplier_org_id, favorite); } finally { setBusy(false); } }}>
          {favorite ? <IconStarFilled size={16}/> : <IconStar size={16}/>}</button>
      </div></td>
    </tr>
    {expanded && <tr className={styles.detailsRow} id={detailsId}><td colSpan={10}><div className={styles.details}>
      <div>
        <h4>{product ? tr('Why this supplier matched') : potential ? tr('Why this supplier is a potential supplier') : tr('Why this supplier is not eligible')}</h4>
        {lines.length ? <ul className={styles.matchedItems} aria-label={tr('Matched RFQ items')}>
          {lines.map(line => <li key={line.item_id}>
            <span>{line.line_number ? `${line.line_number}. ` : ''}{line.rfq_description}</span>
            <small>{[tr(line.match_label), line.supplier_product ? `${tr('Supplier product')}: ${line.supplier_product}` : null,
              line.supplier_product ? line.evidence_source : null, line.category].filter(Boolean).join(' › ')}</small>
            {line.unconfirmed_terms && <small>{tr('Not found in any supplier product data; confirm in the quotation')}: {line.unconfirmed_terms}</small>}
            {!line.availability_confirmed && <small>{tr(FALLBACK_NOTICE)}{line.related_product ? ` ${tr('Related listing')}: ${line.related_product}` : ''}</small>}
          </li>)}
        </ul> : <p className={styles.reason}>{reasonText(match, tr)}</p>}
        {product && <p className={styles.muted}>{tr('Technical compliance is not confirmed by this match; review specifications in the quotation.')}</p>}
        {potential && <p className={styles.muted}>{tr('Potential suppliers are never invited automatically. Invite only after reviewing the supplier.')}</p>}
        {match.invitation_review_required && <p className={styles.muted}>{tr('Earlier invitation retained; current eligibility needs review.')}</p>}
      </div>
      <dl className={styles.facts}>
        <div><dt>{tr('Matched RFQ items')}</dt><dd>{lines.length || match.matched_item_count || 0}</dd></div>
        <div><dt>{tr('Pricing')}</dt><dd>{match.saved_price_available ? tr('Saved price available') : tr('Manual pricing required')}</dd></div>
        <div><dt>{tr('Service locations')}</dt><dd>{match.service_locations?.length ? match.service_locations.join(', ') : '—'}</dd></div>
        <div><dt>{tr('Brand')}</dt><dd>{tr(BRAND_LABELS[brandStatus] || 'Brand not stated')}{lines.find(line => line.brand_requested)?.brand_requested ? ` (${lines.find(line => line.brand_requested)?.brand_requested})` : ''}</dd></div>
        {match.invitation_status && <div><dt>{tr('Delivery')}</dt><dd>{tr('Email')}: {tr(deliveryLabel(match.email_status))} · {tr('SMS')}: {tr(deliveryLabel(match.sms_status))}</dd></div>}
        <div><dt>{tr('Quotation')}</dt><dd>{match.quotation_status ? tr(match.quotation_status) : tr('Not submitted')}</dd></div>
      </dl>
    </div></td></tr>}
  </>;
}

function SupplierToolbar({ query, setQuery, options, tr }: {
  query: SupplierQuery; setQuery: (next: Partial<SupplierQuery>) => void; options?: MatchResults['filter_options']; tr: Translate;
}) {
  const [draft, setDraft] = useState(query.q);
  const [location, setLocation] = useState(query.location);
  const [brand, setBrand] = useState(query.brand);
  const [open, setOpen] = useState(() => activeFilterCount(query) > 0);
  // Text inputs commit after a short pause so typing does not send a request per keystroke.
  useEffect(() => { setDraft(query.q); }, [query.q]);
  useEffect(() => { setLocation(query.location); }, [query.location]);
  useEffect(() => { setBrand(query.brand); }, [query.brand]);
  useEffect(() => {
    if (draft.trim() === query.q && location.trim() === query.location && brand.trim() === query.brand) return;
    const timer = window.setTimeout(() => setQuery({ q: draft.trim(), location: location.trim(), brand: brand.trim() }), 400);
    return () => window.clearTimeout(timer);
  }, [draft, location, brand, query.q, query.location, query.brand]); // eslint-disable-line react-hooks/exhaustive-deps
  const filters = activeFilterCount(query);
  const subcategories = (options?.subcategories || []).filter(sub => !query.main_category_id || sub.parent_id === query.main_category_id);
  return <div className={styles.filterBar}>
    <div className={styles.filterRow}>
      <label className={styles.search}><IconSearch size={15} aria-hidden="true"/><span className={styles.srOnly}>{tr('Search suppliers')}</span>
        <input type="search" value={draft} maxLength={120} placeholder={tr('Search supplier name')} onChange={event => setDraft(event.target.value)}
          onKeyDown={event => { if (event.key === 'Enter') setQuery({ q: draft.trim() }); }}/></label>
      <label className={styles.inlineField}><span className={styles.srOnly}>{tr('Match type')}</span>
        <select value={query.match_type} onChange={event => setQuery({ match_type: event.target.value })}>
          <option value="">{tr('All match types')}</option>
          {Object.entries(MATCH_TYPES).map(([key, label]) => <option key={key} value={key}>{tr(label)}</option>)}
        </select></label>
      <label className={styles.inlineField}><span className={styles.srOnly}>{tr('Quotation availability')}</span>
        <select value={query.quotation} onChange={event => setQuery({ quotation: event.target.value })}>
          <option value="">{tr('Any quotation status')}</option>
          <option value="received">{tr('Quotation received')}</option><option value="saved_price">{tr('Saved price available')}</option>
          <option value="manual">{tr('Manual pricing required')}</option>
        </select></label>
      <label className={styles.inlineField}><span className={styles.srOnly}>{tr('Sort by')}</span>
        <select value={query.sort} onChange={event => setQuery({ sort: event.target.value })}>
          {Object.entries(SORTS).map(([key, label]) => <option key={key} value={key}>{tr(label)}</option>)}
        </select></label>
      <button type="button" className={styles.filterToggle} aria-expanded={open} onClick={() => setOpen(value => !value)}>
        <IconAdjustmentsHorizontal size={15}/>{tr('More filters')}{filters > 0 && <span className={styles.count}>{filters}</span>}</button>
      {(filters > 0 || query.q) && <button type="button" className={styles.clear} onClick={() => setQuery({ ...emptySupplierQuery(), sort: query.sort, limit: query.limit })}>
        <IconX size={13}/>{tr('Clear')}</button>}
    </div>
    {open && <div className={styles.filterRow} role="group" aria-label={tr('Supplier filters')}>
      <label className={styles.inlineField}><span className={styles.srOnly}>{tr('Discipline')}</span>
        <select value={query.discipline} onChange={event => setQuery({ discipline: event.target.value })}>
          <option value="">{tr('All disciplines')}</option>{(options?.disciplines || []).map(name => <option key={name} value={name}>{name}</option>)}
        </select></label>
      <label className={styles.inlineField}><span className={styles.srOnly}>{tr('Main category')}</span>
        <select value={query.main_category_id} onChange={event => setQuery({ main_category_id: event.target.value, subcategory_id: '' })}>
          <option value="">{tr('All main categories')}</option>{(options?.main_categories || []).map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
        </select></label>
      <label className={styles.inlineField}><span className={styles.srOnly}>{tr('Sub category')}</span>
        <select value={query.subcategory_id} onChange={event => setQuery({ subcategory_id: event.target.value })}>
          <option value="">{tr('All sub categories')}</option>{subcategories.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
        </select></label>
      <label className={styles.textField}><span className={styles.srOnly}>{tr('Location')}</span>
        <input value={location} maxLength={100} placeholder={tr('Location')} onChange={event => setLocation(event.target.value)}/></label>
      <label className={styles.textField}><span className={styles.srOnly}>{tr('Brand')}</span>
        <input value={brand} maxLength={100} placeholder={tr('Brand')} onChange={event => setBrand(event.target.value)}/></label>
    </div>}
  </div>;
}

function ItemOutcomes({ rows, tr }: { rows?: MatchResults['item_summaries']; tr: Translate }) {
  if (!rows?.length) return null;
  const stage: Record<string, string> = {
    product: 'Product match', subcategory: 'Subcategory fallback', main_category: 'Main category fallback', no_match: 'No match',
  };
  return <details className={styles.note} open={rows.some(row => row.stage !== 'product') && rows.length <= 5}>
    <summary>{tr('Matching outcome per RFQ item')}</summary>
    <ul className={styles.matchedItems}>
      {rows.map(row => <li key={row.item_id}><span>{row.line_number ? `${row.line_number}. ` : ''}{row.description} — {tr(stage[row.stage])}</span>
        <small>{row.explanation}</small></li>)}
    </ul>
  </details>;
}

function SupplierPanel({ view, query, setQuery, result, city, saved, toggleFavorite, invite, busyMatching, tr, arabic }: {
  view: SupplierView; query: SupplierQuery; setQuery: (next: Partial<SupplierQuery>) => void;
  result: { data?: MatchResults; loading: boolean; fetching: boolean; error?: Error; reload: () => void };
  city?: string; saved: (id: string) => boolean; toggleFavorite: (id: string, saved: boolean) => Promise<void>;
  invite?: (match: Match) => Promise<void>; busyMatching: boolean; tr: Translate; arabic: boolean;
}) {
  const [expanded, setExpanded] = useState('');
  const data = result.data;
  const rows = data?.matches || [];
  const total = data?.page_total ?? (view === 'product' ? data?.product_matches : view === 'potential' ? data?.potential_suppliers : data?.total_results) ?? 0;
  const filtered = activeFilterCount(query) > 0 || !!query.q;
  const columns = 10;
  const nameSort = query.sort === 'name' ? 'ascending' : query.sort === 'name_desc' ? 'descending' : 'none';
  const empty = view === 'product' ? tr('No supplier lists the requested products in its own product data.')
    : view === 'potential' ? tr('No potential suppliers: category fallback was not needed or found no supplier.')
    : tr('No supplier results recorded yet.');
  return <div className={styles.panelBody}>
    <SupplierToolbar query={query} setQuery={setQuery} options={data?.filter_options} tr={tr}/>
    {view === 'product' && <ItemOutcomes rows={data?.item_summaries} tr={tr}/>}
    {view === 'potential' && <p className={styles.note}>{tr(FALLBACK_NOTICE)} {tr('Potential suppliers hold a relevant category but do not list the requested product. They are never invited automatically.')}</p>}
    {view === 'total' && <p className={styles.note}>{tr('Total results combine product matches and potential suppliers. Only product matches are invited automatically.')}</p>}
    <div className={styles.tableWrap} data-busy={result.fetching && !!data} aria-busy={result.fetching}>
      <table className={styles.table}>
        <caption className={styles.srOnly}>{tr(TAB_LABELS[view])}</caption>
        <thead><tr>
          <th scope="col" className={styles.expandCol}><span className={styles.srOnly}>{tr('Details')}</span></th>
          <th scope="col" aria-sort={nameSort}><button type="button" className={styles.sortButton}
            onClick={() => setQuery({ sort: query.sort === 'name' ? 'name_desc' : 'name' })}>{tr('Supplier')}<IconChevronDown size={13} data-dir={nameSort}/></button></th>
          <th scope="col" className={styles.hideSm}>{tr('Matched RFQ item / supplier product')}</th><th scope="col">{tr('Match type')}</th>
          <th scope="col" className={styles.hideMd}>{tr('Category')}</th><th scope="col" className={styles.num}>{tr('Items')}</th>
          <th scope="col" className={styles.hideSm}>{tr('Location')}</th><th scope="col" className={styles.hideMd}>{tr('Brand')}</th>
          <th scope="col" className={styles.hideMd}>{tr('Invitation')}</th><th scope="col" className={styles.actionCol}><span className={styles.srOnly}>{tr('Actions')}</span></th>
        </tr></thead>
        <tbody>
          {result.error && !data ? <ErrorRow error={result.error} retry={result.reload} columns={columns} tr={tr}/>
            : result.loading && !data ? <SkeletonRows rows={query.limit} columns={columns}/>
            : !rows.length ? <EmptyRow columns={columns}>{filtered ? <><strong>{tr('No suppliers match these filters.')}</strong>
              <button type="button" className={styles.textLink} onClick={() => setQuery({ ...emptySupplierQuery(), sort: query.sort, limit: query.limit })}>{tr('Clear filters')}</button></>
              : busyMatching ? tr('Matching is underway. Suppliers will appear here.')
              : view === 'product' ? <>{empty} {data?.explanation}</> : empty}</EmptyRow>
            : rows.map(match => <SupplierRow key={match.id} match={match} city={city} favorite={saved(match.supplier_org_id)} toggle={toggleFavorite}
              invite={invite} expanded={expanded === match.id} onExpand={() => setExpanded(value => value === match.id ? '' : match.id)} tr={tr}/>)}
        </tbody>
      </table>
    </div>
    <Pager offset={query.offset} limit={query.limit} total={total} noun="suppliers" label={tr(`${TAB_LABELS[view]} pages`)}
      busy={result.fetching} onChange={page => setQuery(page)} tr={tr} arabic={arabic}/>
  </div>;
}

export function Matching({
  id,
  embedded = false,
  rfqDetail,
  categoriesData,
}: {
  id?: string;
  embedded?: boolean;
  rfqDetail?: Schemas['RFQDetail'];
  categoriesData?: Schemas['CategoryOut'][];
}) {
  const { t, arabic } = useLocale();
  const tr: Translate = en => arabic ? matchingArabic[en] || t(en) : en;
  const { org, user } = useSession();
  const toast = useToast();
  const [selected, setSelected] = useState(() => id || (typeof window !== 'undefined' ? new URLSearchParams(window.location.search).get('rfq') || '' : ''));
  const currentId = id || selected;
  const [tab, setTabState] = useState<Tab>(() => {
    const value = !embedded && typeof window !== 'undefined' ? new URLSearchParams(window.location.search).get('tab') : null;
    return toTab(value) || 'product';
  });
  // Per-tab pagination and filters survive tab switches; a different RFQ starts fresh.
  const [viewState, setViewState] = useState<ViewState>(() => initialViews(currentId));
  const views = viewState.rfq === currentId ? viewState : initialViews(currentId);
  const [favoriteOverrides, setFavoriteOverrides] = useState<Record<string, boolean>>({});
  const [selectedReminders, setSelectedReminders] = useState<string[]>([]);
  const [reminding, setReminding] = useState(false);
  const [clock, setClock] = useState(Date.now());
  const [stalled, setStalled] = useState(false);
  const [pollRevision, setPollRevision] = useState(0);
  const [pollState] = useState(() => ({ key: '', started: 0, lastAdvance: 0, evaluated: 0, count: 0, wasBusy: false, rfq: '' }));
  // Previous rows stay visible while a new page or filter loads, never across RFQs.
  const keepPreviousData = pollState.rfq === currentId;

  const qRfqs = useServerList<Schemas['RFQOut']>(embedded ? null : user.is_admin ? 'rfqs' : org ? `rfqs?org_id=${org.id}` : null, 'Search RFQs');
  const detailQuery = useApi<Schemas['RFQDetail']>(currentId && !rfqDetail ? `rfqs/${currentId}` : null, { staleTimeMs: 120000 });
  const taxonomyQuery = useApi<Schemas['CategoryOut'][]>(currentId && !categoriesData ? 'taxonomy/categories' : null, { staleTimeMs: 1800000 });
  const effectiveDetail = rfqDetail ?? detailQuery.data;
  const effectiveCategories = categoriesData ?? taxonomyQuery.data;
  // The product page also carries the RFQ-wide counts and matching status for the header.
  const results = useApi<MatchResults>(currentId ? supplierResultsPath(currentId, 'product', views.product) : null, { staleTimeMs: 4000, keepPreviousData });
  const potentialResults = useApi<MatchResults>(currentId && tab === 'potential' ? supplierResultsPath(currentId, 'potential', views.potential) : null, { staleTimeMs: 15000, keepPreviousData });
  const totalResults = useApi<MatchResults>(currentId && tab === 'total' ? supplierResultsPath(currentId, 'total', views.total) : null, { staleTimeMs: 15000, keepPreviousData });
  const invitationResults = useApi<MatchResults>(currentId && tab === 'invitations' ? invitationResultsPath(currentId, views.invitations) : null, { staleTimeMs: 10000, keepPreviousData });
  const quotationsSummary = useApi<QuotationsSummary>(currentId && tab === 'quotations' ? `matching/rfqs/${currentId}/quotations-summary` : null, { staleTimeMs: 15000 });
  const notifications = useApi<NotificationRecords>(currentId && tab === 'notifications' ? notificationsPath(currentId, views.notifications) : null, { staleTimeMs: 15000, keepPreviousData });
  const favorites = useApi<Favorite[]>(org && currentId && (isSupplierView(tab)) ? `organizations/${org.id}/favorites?limit=100&offset=0` : null, { staleTimeMs: 300000 });
  const rfq = effectiveDetail?.rfq;
  const data = results.data;
  const state = matchingState(data, stalled);
  const terminalStatus = data?.matching_status === 'completed' || data?.matching_status === 'failed';
  const busyProgress = !terminalStatus && (data?.progress === 'published' || data?.progress === 'matching_queued' || data?.progress === 'matching_in_progress');
  const activeQuery = tab === 'potential' ? potentialResults : tab === 'total' ? totalResults : tab === 'invitations' ? invitationResults : tab === 'quotations' ? quotationsSummary : tab === 'notifications' ? notifications : null;

  const updateViews = (change: (current: ViewState) => ViewState) => setViewState(previous => change(previous.rfq === currentId ? previous : initialViews(currentId)));
  const setSupplierQuery = (view: SupplierView) => (next: Partial<SupplierQuery>) => updateViews(current => {
    // Paging passes its own offset; any filter, search or sort change returns to page one.
    return { ...current, [view]: { ...current[view], ...next, offset: next.offset ?? 0 } };
  });
  const setTab = (next: Tab) => {
    setTabState(next);
    if (!embedded && typeof window !== 'undefined') {
      const url = new URL(window.location.href);
      if (next === 'product') url.searchParams.delete('tab'); else url.searchParams.set('tab', next);
      window.history.replaceState({}, '', url.toString());
    }
  };
  const choose = (value: string) => {
    setSelected(value); setViewState(initialViews(value));
    setSelectedReminders([]); setStalled(false); setPollRevision(revision => revision + 1);
    if (!embedded && typeof window !== 'undefined') {
      const url = new URL(window.location.href); url.searchParams.set('rfq', value);
      window.history.replaceState({}, '', url.toString());
    }
  };
  useEffect(() => { pollState.rfq = currentId; }, [currentId, pollState]);
  useEffect(() => { if (!currentId && qRfqs.rows[0]) choose(qRfqs.rows[0].id); }, [currentId, qRfqs.rows]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { setSelectedReminders([]); setStalled(false); }, [currentId]);
  useEffect(() => { setFavoriteOverrides({}); }, [org?.id]);
  // Polling reads the latest query handles through a ref so that a poll's own
  // fetching flag never restarts the timer (which would defeat the backoff).
  const live = useRef({ results, activeQuery });
  live.current = { results, activeQuery };
  useEffect(() => {
    if (busyProgress) {
      pollState.wasBusy = true;
    } else if (pollState.wasBusy && terminalStatus) {
      // Matching finished: refresh the open tab once, then polling stops.
      pollState.wasBusy = false;
      live.current.activeQuery?.reload();
    }
    if (!busyProgress || state.inconsistent) return;
    const key = `${currentId}:${pollRevision}`;
    if (pollState.key !== key) {
      pollState.key = key; pollState.started = Date.now(); pollState.lastAdvance = pollState.started;
      pollState.evaluated = data?.suppliers_evaluated || 0; pollState.count = 0;
    }
    if ((data?.suppliers_evaluated || 0) > pollState.evaluated) {
      pollState.evaluated = data?.suppliers_evaluated || 0;
      pollState.lastAdvance = Date.now();
    }
    const delay = () => pollState.count === 0 ? 1500
      : pollState.count === 1 ? 2000 : Math.min(15_000, 3000 * 2 ** Math.min(pollState.count - 1, 3));
    let timer: number;
    const poll = () => {
      if (Date.now() - pollState.lastAdvance >= 60_000 || Date.now() - pollState.started >= 180_000 || pollState.count >= 24) { setStalled(true); return; }
      const current = live.current.results;
      if (document.visibilityState === 'visible' && !current.fetching) {
        current.reload();
        pollState.count += 1;
      }
      timer = window.setTimeout(poll, delay());
    };
    timer = window.setTimeout(poll, delay());
    return () => window.clearTimeout(timer);
  }, [currentId, busyProgress, terminalStatus, state.inconsistent, pollRevision, data?.suppliers_evaluated, pollState]);
  const invitations = invitationResults.data?.invitations || [];
  const waitingReminder = invitations.some(row => row.next_reminder_at && new Date(row.next_reminder_at).getTime() > Date.now());
  useEffect(() => {
    if (!waitingReminder) return;
    const timer = window.setInterval(() => setClock(Date.now()), 30_000);
    return () => window.clearInterval(timer);
  }, [waitingReminder]);

  const refresh = () => {
    setStalled(false); setPollRevision(v => v + 1); results.reload();
    if (!rfqDetail) detailQuery.reload();
    activeQuery?.reload();
  };
  const toggleFavorite = async (supplierId: string, saved: boolean) => {
    if (!org) return;
    try {
      await api(`organizations/${org.id}/favorites/${supplierId}`, { method: saved ? 'DELETE' : 'PUT' });
      setFavoriteOverrides(previous => ({ ...previous, [supplierId]: !saved }));
      toast.success(saved ? t('Removed from favorites') : t('Saved as favorite'));
    } catch { toast.error(t('Action failed'), tr('Could not update favorites.')); }
  };
  const favoriteIds = new Set((favorites.data || []).map(row => row.supplier_org_id));
  const saved = (supplierId: string) => favoriteOverrides[supplierId] ?? favoriteIds.has(supplierId);
  const categories = useMemo(() => new Map((effectiveCategories || []).map(c => [c.id, arabic && c.name_ar ? c.name_ar : c.name_en])), [effectiveCategories, arabic]);
  const mainCategories = [...new Set((effectiveDetail?.items || []).map(item => categories.get(item.main_category_id || '')).filter(Boolean))].join(' · ');
  const quantities = Object.entries((effectiveDetail?.items || []).reduce<Record<string, number>>((totals, item) => {
    totals[item.unit] = (totals[item.unit] || 0) + Number(item.quantity); return totals;
  }, {})).map(([unit, quantity]) => `${new Intl.NumberFormat(arabic ? 'ar-SA' : 'en-GB').format(quantity)} ${unit}`).join(' · ');
  // Cooldowns are per supplier: the backend marks each pending invitation it will accept.
  // Closed, cancelled and expired RFQs never offer reminder actions (the API returns 409).
  const remindersEnabled = data?.reminders_enabled !== false;
  const remindersDisabledReason = data?.reminders_disabled_reason || tr('Reminders are not available for this RFQ.');
  const eligibleReminderIds = new Set(invitations.filter(row => remindersEnabled && row.reminder_eligible && !isSubmitted(row.quotation_status)
    && (!row.next_reminder_at || new Date(row.next_reminder_at).getTime() <= clock)).map(row => row.id));
  const reminders = selectedReminders.filter(value => eligibleReminderIds.has(value));
  // ids: one supplier, the selected suppliers, or undefined = every pending supplier.
  const sendReminders = async (ids?: string[]) => {
    if (reminding || !remindersEnabled || (ids && !ids.length)) return;
    setReminding(true);
    try {
      const outcome = await api<{ queued: number; message: string }>(`rfqs/${currentId}/reminders`,
        { method: 'POST', body: json(ids ? { invitation_ids: ids } : {}) });
      if (outcome.queued) toast.success(tr('Reminders queued'), outcome.message);
      else toast.error(tr('No reminder was queued'), outcome.message);
      setSelectedReminders([]); invitationResults.reload(); results.reload(); notifications.reload();
    } catch (error) { toast.error(t('Action failed'), error instanceof Error ? error.message : tr('Could not record reminders. Please refresh and try again.')); }
    finally { setReminding(false); }
  };
  // Admins retry the delivery itself; buyers can only queue a fresh reminder to the supplier.
  const retryNotification = async (record: NotificationRecord) => {
    try {
      if (user.is_admin) {
        await api(`notifications/admin/outbox/${record.id}/retry`, { method: 'POST' });
        toast.success(tr('Delivery retry queued'));
      } else if (record.invitation_id) {
        const outcome = await api<{ queued: number; message: string }>(`rfqs/${currentId}/reminders`,
          { method: 'POST', body: json({ invitation_ids: [record.invitation_id] }) });
        if (outcome.queued) toast.success(tr('Reminders queued'), outcome.message);
        else toast.error(tr('No reminder was queued'), outcome.message);
      }
      notifications.reload();
    } catch (error) { toast.error(t('Action failed'), error instanceof Error ? error.message : tr('Could not retry this notification.')); }
  };
  const stateLabels: Record<string, string> = {
    loading: tr('Loading status'), queued: tr('Matching in progress'), processing: tr('Matching in progress'),
    completed: tr('Matching completed'), no_eligible: tr('No eligible suppliers found'),
    failed: tr('Matching failed'), review: tr('Status needs review'),
    draft: tr('Draft RFQ'), closed: tr('RFQ closed'),
  };
  const number = (value?: number | null) => value == null ? '—' : new Intl.NumberFormat(arabic ? 'ar-SA' : 'en-GB').format(value);
  // Actual database counts of saved results, suppliers deduplicated by organization.
  const stats = [
    { label: tr('Product Matches'), value: data?.product_matches, tab: 'product' as Tab },
    { label: tr('Potential Suppliers'), value: data?.potential_suppliers, tab: 'potential' as Tab },
    { label: tr('Total Results'), value: data?.total_results, tab: 'total' as Tab },
    { label: tr('Invitations recorded'), value: data?.invited_suppliers, tab: 'invitations' as Tab },
    { label: tr('Quotations received'), value: data?.quotations_received, tab: 'quotations' as Tab },
  ];
  // Buyer-approved invitation of a category fallback supplier: availability must be confirmed.
  const invitePotential = async (match: Match) => {
    try {
      const outcome = await api<{ invited: number }>(`matching/rfqs/${currentId}/potential-invitations`,
        { method: 'POST', body: json({ supplier_org_ids: [match.supplier_org_id] }) });
      if (outcome.invited) toast.success(tr('Invitation queued'), tr('The supplier is asked to confirm product availability.'));
      else toast.error(tr('No invitation was queued'), tr('This supplier was already invited or is no longer a potential supplier.'));
      potentialResults.reload(); totalResults.reload(); results.reload();
    } catch (error) { toast.error(t('Action failed'), error instanceof Error ? error.message : tr('Could not invite this supplier.')); }
  };
  const onTabKey = (event: React.KeyboardEvent) => {
    const index = TABS.indexOf(tab);
    const forward = arabic ? 'ArrowLeft' : 'ArrowRight';
    const back = arabic ? 'ArrowRight' : 'ArrowLeft';
    const next = event.key === forward ? TABS[(index + 1) % TABS.length] : event.key === back ? TABS[(index + TABS.length - 1) % TABS.length]
      : event.key === 'Home' ? TABS[0] : event.key === 'End' ? TABS[TABS.length - 1] : null;
    if (!next) return;
    event.preventDefault(); setTab(next);
    document.getElementById(`matching-tab-${next}`)?.focus();
  };

  return <div className={styles.workspace} dir={arabic ? 'rtl' : 'ltr'} data-embedded={embedded}>
    <header className={styles.header}>
      <div className={styles.headerTop}>
        <div className={styles.titleBlock}>
          {embedded ? <h2>{tr('Matched suppliers')}</h2> : <h1>{tr('Matched suppliers')}</h1>}
          {currentId && <span role="status" className={styles.status} data-state={state.label}>{stateLabels[state.label]}</span>}
        </div>
        <div className={styles.headerActions}>
          {currentId && <Link className={styles.textLink} href={`/app/buyer/compare?rfq=${currentId}`}>{tr('Compare quotations')}<IconArrowUpRight size={14} className={styles.flip}/></Link>}
          <Button variant="outline" size="sm" onClick={refresh} disabled={!currentId || results.fetching}><IconRefresh size={15}/>{t('Refresh')}</Button>
        </div>
      </div>
      {!embedded && <div className={styles.selector} aria-label={tr('RFQ selection')} role="group">
        <label htmlFor="matching-rfq">{tr('RFQ')}</label>
        <select id="matching-rfq" value={currentId} onChange={event => choose(event.target.value)}>
          <option value="">{tr('Select an RFQ')}</option>
          {rfq && !qRfqs.rows.some(row => row.id === rfq.id) && <option value={rfq.id}>{rfq.reference} · {rfq.project_name || rfq.title}</option>}
          {qRfqs.rows.map(item => <option key={item.id} value={item.id}>{item.reference} · {item.project_name || item.title}</option>)}
        </select>
        <details className={styles.rfqSearch}><summary>{tr('Find another RFQ')}</summary>{qRfqs.controls}</details>
      </div>}
      {!embedded && <State loading={qRfqs.loading} error={qRfqs.error} retry={qRfqs.reload}/>}
      {rfq && <div className={styles.rfqMeta}>
        {!embedded && <strong>{rfq.project_name || rfq.title}</strong>}
        <span><IconMapPin size={13}/>{rfq.city || tr('Delivery city not specified')}</span>
        <span>{mainCategories || tr('Category not specified')}</span><span>{quantities || tr('No quantities recorded')}</span>
        <span>{t(rfq.status.replaceAll('_', ' '))}</span>
        {!embedded && <span className={styles.metaLinks}><Link href={`/app/buyer/rfqs/${rfq.id}`}>{tr('View RFQ')}</Link>
          {['draft', 'published', 'collecting_quotes'].includes(rfq.status) && <Link href={`/app/buyer/rfqs/${rfq.id}?edit=1`}>{tr('Edit RFQ')}</Link>}</span>}
      </div>}
      {!rfqDetail && <State error={detailQuery.error} retry={detailQuery.reload}/>}
      {currentId && <dl className={styles.stats} aria-label={tr('RFQ summary')}>
        {stats.map(stat => <div key={stat.label}><dt>{stat.label}</dt><dd>{results.loading && !data ? <span className={styles.statSkeleton} aria-hidden="true"/> : number(stat.value)}</dd></div>)}
      </dl>}
    </header>
    {!currentId && !qRfqs.loading && <p className={styles.empty}>{tr('Select an RFQ to see supplier recommendations.')}</p>}
    {currentId && <>
      {results.error && !data && <State error={results.error} retry={results.reload}/>}
      {(state.inconsistent || stalled) && <div role="alert" className={styles.warning}>{state.inconsistent
        ? tr('The matching status and recorded results disagree. Review the available results and refresh; contact support if this continues.')
        : tr('Matching status has not updated. Automatic refresh is paused; these are the latest available results. Refresh or contact support.')}</div>}
      {data?.delivery_city_issue && <p role="alert" className={styles.warning}>
        {tr('Delivery city needs correction')}: “{rfq?.city}”. {tr(data.delivery_city_issue)} {tr('It was skipped as a matching signal; no supplier was rejected because of it.')}
        {rfq && ['draft', 'published', 'collecting_quotes'].includes(rfq.status) && <> <Link href={`/app/buyer/rfqs/${rfq.id}?edit=1`}>{tr('Edit RFQ')}</Link></>}</p>}
      {state.label === 'failed' && <p role="alert" className={styles.warning}>{data?.explanation || tr('Matching could not finish. Refresh to check for an update or contact support.')}</p>}
      <div className={styles.tabs} role="tablist" aria-label={tr('Matched supplier sections')} onKeyDown={onTabKey}>
        {TABS.map(key => <button key={key} type="button" role="tab" id={`matching-tab-${key}`} aria-selected={tab === key}
          aria-controls="matching-tabpanel" tabIndex={tab === key ? 0 : -1} onClick={() => setTab(key)}>{tr(TAB_LABELS[key])}</button>)}
      </div>
      <section className={styles.panel} role="tabpanel" id="matching-tabpanel" aria-labelledby={`matching-tab-${tab}`}>
        {tab === 'product' && <SupplierPanel view="product" query={views.product} setQuery={setSupplierQuery('product')} result={results}
          city={rfq?.city} saved={saved} toggleFavorite={toggleFavorite} busyMatching={state.busy} tr={tr} arabic={arabic}/>}
        {tab === 'potential' && <SupplierPanel view="potential" query={views.potential} setQuery={setSupplierQuery('potential')} result={potentialResults}
          city={rfq?.city} saved={saved} toggleFavorite={toggleFavorite} invite={org && !user.is_admin ? invitePotential : undefined}
          busyMatching={state.busy} tr={tr} arabic={arabic}/>}
        {tab === 'total' && <SupplierPanel view="total" query={views.total} setQuery={setSupplierQuery('total')} result={totalResults}
          city={rfq?.city} saved={saved} toggleFavorite={toggleFavorite} busyMatching={state.busy} tr={tr} arabic={arabic}/>}
        {tab === 'invitations' && <InvitationsPanel data={invitationResults.data} loading={invitationResults.loading} fetching={invitationResults.fetching}
          error={invitationResults.error} reload={invitationResults.reload} page={views.invitations}
          setPage={page => updateViews(current => ({ ...current, invitations: page }))}
          selected={reminders} setSelected={setSelectedReminders} eligible={eligibleReminderIds} reminding={reminding}
          remindersEnabled={remindersEnabled} remindersDisabledReason={remindersDisabledReason} sendReminders={sendReminders}
          pendingTotal={invitationResults.data?.pending_suppliers ?? data?.pending_suppliers ?? 0} compareHref={`/app/buyer/compare?rfq=${currentId}`} tr={tr} arabic={arabic}/>}
        {tab === 'quotations' && <QuotationsPanel data={quotationsSummary.data} loading={quotationsSummary.loading} fetching={quotationsSummary.fetching}
          error={quotationsSummary.error} reload={quotationsSummary.reload} page={views.quotations}
          setPage={page => updateViews(current => ({ ...current, quotations: page }))} rfqId={currentId} tr={tr} t={t} arabic={arabic}/>}
        {tab === 'notifications' && <NotificationsPanel data={notifications.data} loading={notifications.loading} fetching={notifications.fetching}
          error={notifications.error} reload={notifications.reload} query={views.notifications}
          setQuery={query => updateViews(current => ({ ...current, notifications: query }))} retry={retryNotification}
          admin={!!user.is_admin} remindersEnabled={remindersEnabled} tr={tr} arabic={arabic}/>}
      </section>
      {user.is_admin && !embedded && <AdminMatchingDiagnostics rfqId={currentId} onRerunDone={results.reload} />}
    </>}
  </div>;
}

