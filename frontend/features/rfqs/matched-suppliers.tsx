"use client";

import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import Link from 'next/link';
import {
  IconArrowUpRight, IconChevronRight, IconFileInvoice, IconListDetails, IconMailForward, IconPackage, IconPencil, IconRefresh,
  IconSearch, IconSelector, IconUsersGroup,
} from '@tabler/icons-react';
import { api, json } from '@/lib/api/client';
import { useApi } from '@/lib/api/use-api';
import { useServerList } from '@/features/shared/server-list';
import type { Schemas } from '@/lib/api/generated/schema';
import { useSession } from '@/features/auth/session';
import { State } from '@/features/shared/ui';
import { adminConfirm } from '@/features/shared/admin-confirm';
import { useLocale } from '@/lib/locale';
import { useToast } from '@/features/shared/toast';
import {
  initialViews, invitationResultsPath, isSubmitted, isSupplierView, matchingState, NOTIFICATION_GROUPS, notificationsPath,
  supplierResultsPath, TABS, toTab, type Match, type SupplierAction, type SupplierQuery, type SupplierView, type Tab, type ViewState,
} from './matching-model';
import styles from './matched-suppliers.module.css';
import { matchingArabic } from './matching-copy';
import { AdminMatchingDiagnostics } from './admin-matching-diagnostics';
import {
  formatDate, InvitationsPanel, NotificationsPanel, QuotationsPanel,
  type NotificationRecord, type NotificationRecords, type QuotationsSummary, type Translate,
} from './matching-panels';
import { SupplierPanel } from './matching-supplier-table';
import { Sheet, type ActionContext } from './matching-ui';
import { SupplierActionsBar, SupplierDetails } from './matching-supplier-drawer';
import { MatchingExportModal, type ExportScope } from './matching-export-modal';

type Favorite = { supplier_org_id: string; name: string; profile_url?: string | null };
type MatchResults = Schemas['MatchResults'];
type RfqRow = Schemas['RFQOut'];

const TAB_LABELS: Record<Tab, string> = {
  product: 'Product Matches', potential: 'Potential Suppliers', total: 'Total Results',
  invitations: 'Invitations', quotations: 'Quotations', notifications: 'Notifications',
};
const STAT_CARDS: { tab: Tab; label: string; hint: string; icon: typeof IconPackage; value: (data: MatchResults) => number | null | undefined }[] = [
  { tab: 'product', label: 'Product Matches', hint: 'List a requested product', icon: IconPackage, value: data => data.product_matches },
  { tab: 'potential', label: 'Potential Suppliers', hint: 'Relevant category only', icon: IconUsersGroup, value: data => data.potential_suppliers },
  { tab: 'total', label: 'Total Results', hint: 'Product and potential', icon: IconListDetails, value: data => data.total_results },
  { tab: 'invitations', label: 'Invitations', hint: 'Recorded for this RFQ', icon: IconMailForward, value: data => data.invited_suppliers },
  { tab: 'quotations', label: 'Quotations Received', hint: 'Submitted by suppliers', icon: IconFileInvoice, value: data => data.quotations_received },
];
const EDITABLE = ['draft', 'published', 'collecting_quotes'];

/** Searchable RFQ selector: search and paging run on the server through useServerList. */
function RfqPicker({ list, currentId, current, choose, tr, t }: {
  list: ReturnType<typeof useServerList<RfqRow>>; currentId: string; current?: Pick<RfqRow, 'reference' | 'project_name' | 'title'>;
  choose: (id: string) => void; tr: Translate; t: Translate;
}) {
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!open) return;
    wrap.current?.querySelector<HTMLInputElement>('input[type="search"]')?.focus();
    const outside = (event: Event) => { if (!wrap.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener('pointerdown', outside);
    return () => document.removeEventListener('pointerdown', outside);
  }, [open]);
  const onKeyDown = (event: KeyboardEvent) => {
    if (!open) return;
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setOpen(false); wrap.current?.querySelector<HTMLButtonElement>('button')?.focus(); return; }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    const options = [...(wrap.current?.querySelectorAll<HTMLElement>('[role="option"]') || [])];
    if (!options.length) return;
    event.preventDefault();
    const index = options.indexOf(document.activeElement as HTMLElement);
    options[(index + (event.key === 'ArrowDown' ? 1 : -1) + options.length) % options.length].focus();
  };
  return <div className={styles.picker} ref={wrap} onKeyDown={onKeyDown}>
    <button type="button" id="matching-rfq" className={styles.pickerButton} aria-haspopup="listbox" aria-expanded={open}
      aria-controls="matching-rfq-list" onClick={() => setOpen(value => !value)}>
      <IconSearch size={15} aria-hidden="true"/>
      <span>{current ? `${current.reference} · ${current.project_name || current.title}` : tr('Select an RFQ')}</span>
      <IconSelector size={15} aria-hidden="true"/>
    </button>
    {open && <div className={styles.pickerPanel}>
      {list.controls}
      <div role="listbox" id="matching-rfq-list" aria-label={tr('RFQs')} className={styles.pickerList}>
        {list.rows.map(row => <button key={row.id} type="button" role="option" aria-selected={row.id === currentId}
          onClick={() => { choose(row.id); setOpen(false); }}>
          <span className={styles.mono}>{row.reference}</span>
          <span className={styles.pickerTitle}>{row.project_name || row.title}</span>
          <small>{[row.city, t(String(row.status || '').replaceAll('_', ' '))].filter(Boolean).join(' · ')}</small>
        </button>)}
        {!list.rows.length && !list.loading && <p className={styles.muted}>{tr('No RFQs found.')}</p>}
      </div>
    </div>}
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
  const [detail, setDetail] = useState<Match | null>(null);
  const [selectedExport, setSelectedExport] = useState<{ rfq: string; byTab: Record<SupplierView, string[]> }>({
    rfq: currentId, byTab: { product: [], potential: [], total: [] },
  });
  const [exportModal, setExportModal] = useState<{ scope: ExportScope; supplierIds: string[] } | null>(null);
  const exportByTab = selectedExport.rfq === currentId ? selectedExport.byTab : { product: [], potential: [], total: [] };
  const setTabSelection = (view: SupplierView) => (ids: string[]) => setSelectedExport(prev => ({
    rfq: currentId,
    byTab: { ...(prev.rfq === currentId ? prev.byTab : { product: [], potential: [], total: [] }), [view]: [...new Set(ids)] },
  }));
  const [busyIds, setBusyIds] = useState<string[]>([]);
  // Guards against a second click before React re-renders the disabled state.
  const inFlight = useRef<Set<string>>(new Set());
  // Previous rows stay visible while a new page or filter loads, never across RFQs.
  const keepPreviousData = pollState.rfq === currentId;

  const qRfqs = useServerList<RfqRow>(embedded ? null : user.is_admin ? 'rfqs' : org ? `rfqs?org_id=${org.id}` : null, 'Search RFQs');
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
  const supplierQueries = { product: results, potential: potentialResults, total: totalResults };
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
    setSelected(value); setViewState(initialViews(value)); setDetail(null);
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

  // Refresh re-reads saved results only; it never re-runs supplier matching.
  const refresh = () => {
    setStalled(false); setPollRevision(v => v + 1); results.reload();
    if (!rfqDetail) detailQuery.reload();
    if (activeQuery !== results) activeQuery?.reload();
  };
  const reloadSuppliers = () => { results.reload(); if (tab === 'potential') potentialResults.reload(); if (tab === 'total') totalResults.reload(); };
  const toggleFavorite = async (supplierId: string, saved: boolean) => {
    if (!org) return;
    try {
      await api(`organizations/${org.id}/favorites/${supplierId}`, { method: saved ? 'DELETE' : 'PUT' });
      setFavoriteOverrides(previous => ({ ...previous, [supplierId]: !saved }));
      toast.success(saved ? tr('Removed from shortlist') : tr('Added to shortlist'));
    } catch { toast.error(t('Action failed'), tr('Could not update the shortlist.')); }
  };
  const favoriteIds = new Set((favorites.data || []).map(row => row.supplier_org_id));
  const saved = (supplierId: string) => favoriteOverrides[supplierId] ?? favoriteIds.has(supplierId);
  const categories = useMemo(() => new Map((effectiveCategories || []).map(c => [c.id, arabic && c.name_ar ? c.name_ar : c.name_en])), [effectiveCategories, arabic]);
  // Main category names read "Discipline - Category"; the backend groups disciplines the same way.
  const taxonomy = useMemo(() => {
    const names = [...new Set((effectiveDetail?.items || []).map(item => categories.get(item.main_category_id || '')).filter(Boolean) as string[])];
    const split = names.map(name => { const [discipline, ...rest] = name.split(' - '); return { discipline: discipline.trim(), category: rest.join(' - ').trim() || discipline.trim() }; });
    return { disciplines: [...new Set(split.map(row => row.discipline))].join(' · '), categories: [...new Set(split.map(row => row.category))].join(' · ') };
  }, [effectiveDetail, categories]);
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
  const pendingTotal = invitationResults.data?.pending_suppliers ?? data?.pending_suppliers ?? 0;
  // ids: one supplier, the selected suppliers, or undefined = every pending supplier.
  const sendReminders = async (ids?: string[]) => {
    if (reminding || !remindersEnabled || (ids && !ids.length)) return;
    // Bulk reminders reach several suppliers at once, so they are confirmed first.
    if (!ids || ids.length > 1) {
      const count = ids?.length ?? pendingTotal;
      if (!await adminConfirm(`${tr('Send a reminder to')} ${count} ${tr('suppliers who have not submitted a quotation?')} ${tr('Suppliers within their reminder cooldown are skipped.')}`)) return;
    }
    setReminding(true);
    try {
      const outcome = await api<{ queued: number; message: string }>(`rfqs/${currentId}/reminders`,
        { method: 'POST', body: json(ids ? { invitation_ids: ids } : {}) });
      if (outcome.queued) toast.success(tr('Reminders queued'), outcome.message);
      else toast.error(tr('No reminder was queued'), outcome.message);
      setSelectedReminders([]); invitationResults.reload(); reloadSuppliers(); notifications.reload();
    } catch (error) { toast.error(t('Action failed'), error instanceof Error ? error.message : tr('Could not record reminders. Please refresh and try again.')); }
    finally { setReminding(false); }
  };
  // Admins retry the delivery itself; buyers can only queue a fresh reminder to the supplier.
  const retryNotification = async (record: NotificationRecord) => {
    try {
      if (user.is_admin) {
        if (record.status === 'uncertain' && !await adminConfirm(tr('Confirm you checked the provider/mailbox logs and this message was NOT accepted. Retrying an accepted message could send a duplicate.'))) return;
        await api(`notifications/admin/outbox/${record.id}/retry`, {
          method: 'POST',
          body: json({ confirmed_not_accepted: record.status === 'uncertain' }),
        });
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
  const retryAllFailed = async () => {
    if (!user.is_admin || !currentId) return;
    if (!await adminConfirm(tr('Retry all failed email and SMS notifications for this RFQ?'))) return;
    try {
      const outcome = await api<{ retried: number; skipped: number }>('notifications/admin/outbox/retry-failed', {
        method: 'POST',
        body: json({ rfq_id: currentId, channel: views.notifications.channel || null }),
      });
      if (outcome.retried) {
        toast.success(tr('Delivery retry queued'), outcome.skipped ? `${outcome.retried} · ${outcome.skipped} ${tr('skipped')}` : String(outcome.retried));
      } else {
        toast.error(tr('No notification was queued'));
      }
      notifications.reload();
    } catch (error) { toast.error(t('Action failed'), error instanceof Error ? error.message : tr('Could not retry this notification.')); }
  };
  // Buyer-approved invitation of category fallback suppliers: availability must be confirmed.
  // Returns false when the buyer cancels, so a selection is kept.
  const invitePotential = async (supplierIds: string[]) => {
    if (!supplierIds.length) return false;
    const message = supplierIds.length === 1
      ? `${tr('Send an RFQ invitation to this potential supplier?')} ${tr('The supplier is asked to confirm product availability.')}`
      : `${tr('Send RFQ invitations to')} ${supplierIds.length} ${tr('potential suppliers?')} ${tr('Each supplier is asked to confirm product availability.')}`;
    if (!await adminConfirm(message)) return false;
    try {
      const outcome = await api<{ invited: number }>(`matching/rfqs/${currentId}/potential-invitations`,
        { method: 'POST', body: json({ supplier_org_ids: supplierIds }) });
      if (outcome.invited) toast.success(tr('Invitation queued'), `${outcome.invited} · ${tr('The supplier is asked to confirm product availability.')}`);
      else toast.error(tr('No invitation was queued'), tr('This supplier was already invited or is no longer a potential supplier.'));
      reloadSuppliers();
    } catch (error) { toast.error(t('Action failed'), error instanceof Error ? error.message : tr('Could not invite this supplier.')); }
    return true;
  };
  const can: ActionContext = { shortlist: !!org, invite: !!org && !user.is_admin && remindersEnabled, remind: remindersEnabled };
  const runAction = (match: Match, action: SupplierAction) => {
    if (action === 'details') { setDetail(match); return; }
    if (action === 'profile' || action === 'quotation') return;
    const key = match.supplier_org_id;
    if (inFlight.current.has(key)) return;
    inFlight.current.add(key);
    setBusyIds(current => [...current, key]);
    const work = action === 'shortlist' ? toggleFavorite(key, saved(key))
      : action === 'invite' ? invitePotential([key])
      : action === 'remind' && match.invitation_id ? sendReminders([match.invitation_id]) : Promise.resolve();
    void Promise.resolve(work).finally(() => { inFlight.current.delete(key); setBusyIds(current => current.filter(value => value !== key)); });
  };
  const activeRows = (isSupplierView(tab) ? supplierQueries[tab].data?.matches : undefined) || [];
  const detailMatch = detail ? activeRows.find(row => row.id === detail.id) || detail : null;

  const stateLabels: Record<string, string> = {
    loading: tr('Loading status'), queued: tr('Matching in progress'), processing: tr('Matching in progress'),
    completed: tr('Matching completed'), no_eligible: tr('No eligible suppliers found'),
    failed: tr('Matching failed'), review: tr('Status needs review'),
    draft: tr('Draft RFQ'), closed: tr('RFQ closed'),
  };
  const number = (value?: number | null) => value == null ? '—' : new Intl.NumberFormat(arabic ? 'ar-SA' : 'en-GB').format(value);
  const notificationTotal = notifications.data ? NOTIFICATION_GROUPS.reduce((sum, key) => sum + (notifications.data?.counts[key] || 0), 0) : undefined;
  const tabCounts: Record<Tab, number | null | undefined> = {
    product: data?.product_matches, potential: data?.potential_suppliers, total: data?.total_results,
    invitations: data?.invited_suppliers, quotations: data?.quotations_received, notifications: notificationTotal,
  };
  const openTab = (next: Tab) => { setTab(next); if (typeof document !== 'undefined') document.getElementById('matching-tabs')?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); };
  const onTabKey = (event: KeyboardEvent) => {
    const index = TABS.indexOf(tab);
    const forward = arabic ? 'ArrowLeft' : 'ArrowRight';
    const back = arabic ? 'ArrowRight' : 'ArrowLeft';
    const next = event.key === forward ? TABS[(index + 1) % TABS.length] : event.key === back ? TABS[(index + TABS.length - 1) % TABS.length]
      : event.key === 'Home' ? TABS[0] : event.key === 'End' ? TABS[TABS.length - 1] : null;
    if (!next) return;
    event.preventDefault(); setTab(next);
    document.getElementById(`matching-tab-${next}`)?.focus();
  };
  const compareHref = `/app/buyer/compare?rfq=${currentId}`;
  const noQuotations = !!data && !data.quotations_received;
  const crumbRoot = user.is_admin ? { href: '/app/admin/dashboard', label: 'Platform' } : { href: '/app/buyer/dashboard', label: 'Buyer workspace' };
  const editable = !!rfq && EDITABLE.includes(rfq.status);

  return <div className={styles.workspace} dir={arabic ? 'rtl' : 'ltr'} data-embedded={embedded}>
    <header className={styles.pageHeader}>
      {!embedded && <nav aria-label={tr('Breadcrumb')} className={styles.breadcrumb}><ol>
        <li><Link href={crumbRoot.href}>{tr(crumbRoot.label)}</Link><IconChevronRight size={12} className={styles.flip} aria-hidden="true"/></li>
        {!user.is_admin && <li><Link href="/app/buyer/rfqs">{tr('My RFQs')}</Link><IconChevronRight size={12} className={styles.flip} aria-hidden="true"/></li>}
        <li aria-current="page">{tr('Matched suppliers')}</li>
      </ol></nav>}
      <div className={styles.headerRow}>
        <div className={styles.titleBlock}>
          {embedded ? <h2>{tr('Matched suppliers')}</h2> : <h1>{tr('Matched suppliers')}</h1>}
          <p>{tr('Review suppliers matched to this RFQ, compare their evidence and manage invitations and quotations.')}</p>
        </div>
        <div className={styles.headerActions}>
          {currentId && <span role="status" className={styles.status} data-state={state.label}>{stateLabels[state.label]}
            {state.busy && data?.suppliers_evaluated ? <small>{number(data.suppliers_evaluated)} {tr('evaluated')}</small> : null}</span>}
          <button type="button" className={styles.secondaryButton} onClick={refresh} disabled={!currentId || results.fetching} aria-busy={results.fetching}>
            <IconRefresh size={15} className={results.fetching ? styles.spin : undefined}/>{t('Refresh')}</button>
          {currentId && (noQuotations
            ? <span className={styles.primaryButton} aria-disabled="true" title={tr('No quotations received yet')}>{tr('Compare quotations')}</span>
            : <Link className={styles.primaryButton} href={compareHref}>{tr('Compare quotations')}<IconArrowUpRight size={15} className={styles.flip}/></Link>)}
        </div>
      </div>
    </header>

    {(!embedded || rfq) && <section className={styles.rfqPanel} aria-labelledby={rfq ? 'matching-selected-rfq-title' : undefined} aria-label={rfq ? undefined : tr('RFQ selection')}>
      <div className={styles.rfqTop}>
        {rfq ? <div className={styles.rfqIdentity}>
          <div className={styles.rfqEyebrow}><span className={styles.mono}>{rfq.reference}</span>
            <span className={styles.pill} data-rfq-status={rfq.status}>{t(rfq.status.replaceAll('_', ' '))}</span></div>
          <h2 id="matching-selected-rfq-title">{rfq.project_name || rfq.title}</h2>
          {rfq.project_name && rfq.title && rfq.project_name !== rfq.title && <p className={styles.muted}>{rfq.title}</p>}
        </div> : <div className={styles.rfqIdentity}><span className={styles.fieldLabel}>{tr('Selected RFQ')}</span>
          <p className={styles.muted}>{qRfqs.loading ? tr('Loading RFQs…') : tr('Select an RFQ to see supplier recommendations.')}</p></div>}
        {!embedded && <div className={styles.rfqActions}>
          <RfqPicker list={qRfqs} currentId={currentId} current={rfq} choose={choose} tr={tr} t={t}/>
          {rfq && <Link className={styles.secondaryButton} href={`/app/buyer/rfqs/${rfq.id}`}>{tr('View RFQ')}</Link>}
          {rfq && editable && !user.is_admin && <Link className={styles.secondaryButton} href={`/app/buyer/rfqs/${rfq.id}?edit=1`}><IconPencil size={14}/>{tr('Edit RFQ')}</Link>}
        </div>}
      </div>
      {rfq && <dl className={styles.rfqFacts}>
        <div><dt>{tr('Delivery location')}</dt><dd>{rfq.city || tr('Delivery city not specified')}</dd></div>
        <div><dt>{tr('Discipline')}</dt><dd>{taxonomy.disciplines || tr('Category not specified')}</dd></div>
        <div><dt>{tr('Category')}</dt><dd>{taxonomy.categories || tr('Category not specified')}</dd></div>
        <div><dt>{tr('Total requested quantity')}</dt><dd>{quantities || tr('No quantities recorded')}</dd></div>
        {rfq.response_deadline && <div><dt>{tr('Response deadline')}</dt><dd>{formatDate(rfq.response_deadline, arabic)}</dd></div>}
      </dl>}
    </section>}
    {!embedded && <State error={qRfqs.error} retry={qRfqs.reload}/>}
    {!rfqDetail && <State error={detailQuery.error} retry={detailQuery.reload}/>}

    {currentId && <>
      <ul className={styles.stats} aria-label={tr('RFQ summary')}>
        {STAT_CARDS.map(card => <li key={card.tab}>
          <button type="button" className={styles.statCard} data-active={tab === card.tab} aria-controls="matching-tabpanel" onClick={() => openTab(card.tab)}>
            <span className={styles.statIcon} aria-hidden="true"><card.icon size={18}/></span>
            <span className={styles.statLabel}>{tr(card.label)}</span>
            <span className={styles.statValue}>{results.loading && !data ? <span className={styles.statSkeleton} aria-hidden="true"/> : number(data ? card.value(data) : null)}</span>
            <span className={styles.statHint}>{tr(card.hint)}</span>
          </button>
        </li>)}
      </ul>
      {results.error && !data && <State error={results.error} retry={results.reload}/>}
      {(state.inconsistent || stalled) && <div role="alert" className={styles.warning}>{state.inconsistent
        ? tr('The matching status and recorded results disagree. Review the available results and refresh; contact support if this continues.')
        : tr('Matching status has not updated. Automatic refresh is paused; these are the latest available results. Refresh or contact support.')}</div>}
      {data?.delivery_city_issue && <p role="alert" className={styles.warning}>
        {tr('Delivery city needs correction')}: “{rfq?.city}”. {tr(data.delivery_city_issue)} {tr('It was skipped as a matching signal; no supplier was rejected because of it.')}
        {editable && rfq && <> <Link href={`/app/buyer/rfqs/${rfq.id}?edit=1`}>{tr('Edit RFQ')}</Link></>}</p>}
      {state.label === 'failed' && <p role="alert" className={styles.warning}>{data?.explanation || tr('Matching could not finish. Refresh to check for an update or contact support.')}</p>}
      <div className={styles.tabsWrap}>
        <div className={styles.tabs} id="matching-tabs" role="tablist" aria-label={tr('Matched supplier sections')} onKeyDown={onTabKey}>
          {TABS.map(key => <button key={key} type="button" role="tab" id={`matching-tab-${key}`} aria-selected={tab === key}
            aria-controls="matching-tabpanel" tabIndex={tab === key ? 0 : -1} onClick={() => setTab(key)}>
            {tr(TAB_LABELS[key])}{tabCounts[key] != null && <span className={styles.count}>{number(tabCounts[key])}</span>}</button>)}
        </div>
      </div>
      <section className={styles.panel} role="tabpanel" id="matching-tabpanel" aria-labelledby={`matching-tab-${tab}`}>
        {isSupplierView(tab) && <SupplierPanel key={tab} view={tab} label={tr(TAB_LABELS[tab])} pagerLabel={tr(`${TAB_LABELS[tab]} pages`)}
          query={views[tab]} setQuery={setSupplierQuery(tab)} result={supplierQueries[tab]} city={rfq?.city} saved={saved} can={can}
          busyIds={busyIds} onAction={runAction} inviteMany={invitePotential}
          selectedIds={exportByTab[tab]} onSelectionChange={setTabSelection(tab)}
          onExport={() => setExportModal({ scope: tab, supplierIds: exportByTab[tab] })}
          busyMatching={state.busy} tr={tr} arabic={arabic}/>}
        {tab === 'invitations' && <InvitationsPanel data={invitationResults.data} loading={invitationResults.loading} fetching={invitationResults.fetching}
          error={invitationResults.error} reload={invitationResults.reload} page={views.invitations}
          setPage={page => updateViews(current => ({ ...current, invitations: page }))}
          selected={reminders} setSelected={setSelectedReminders} eligible={eligibleReminderIds} reminding={reminding}
          remindersEnabled={remindersEnabled} remindersDisabledReason={remindersDisabledReason} sendReminders={sendReminders}
          pendingTotal={pendingTotal} compareHref={compareHref}
          onExportSelected={supplierIds => setExportModal({ scope: 'invitations', supplierIds })}
          tr={tr} arabic={arabic}/>}
        {tab === 'quotations' && <QuotationsPanel data={quotationsSummary.data} loading={quotationsSummary.loading} fetching={quotationsSummary.fetching}
          error={quotationsSummary.error} reload={quotationsSummary.reload} page={views.quotations}
          setPage={page => updateViews(current => ({ ...current, quotations: page }))} rfqId={currentId} tr={tr} t={t} arabic={arabic}/>}
        {tab === 'notifications' && <NotificationsPanel data={notifications.data} loading={notifications.loading} fetching={notifications.fetching}
          error={notifications.error} reload={notifications.reload} query={views.notifications}
          setQuery={query => updateViews(current => ({ ...current, notifications: query }))} retry={retryNotification}
          retryAll={user.is_admin ? retryAllFailed : undefined}
          admin={!!user.is_admin} remindersEnabled={remindersEnabled} tr={tr} arabic={arabic}/>}
      </section>
      {user.is_admin && !embedded && <AdminMatchingDiagnostics rfqId={currentId} onRerunDone={results.reload} />}
    </>}
    <Sheet id="matching-supplier-details" open={!!detailMatch} onClose={() => setDetail(null)} tr={tr}
      title={detailMatch?.supplier_name || tr('Supplier profile')}
      description={rfq && <p className={styles.muted}>{tr('Supplier result for')} {rfq.reference}</p>}
      footer={detailMatch && <SupplierActionsBar match={detailMatch} saved={saved(detailMatch.supplier_org_id)} can={can}
        busy={busyIds.includes(detailMatch.supplier_org_id)} onAction={runAction} tr={tr}/>}>
      {detailMatch && <SupplierDetails match={detailMatch} city={rfq?.city} tr={tr} arabic={arabic}/>}
    </Sheet>
    {exportModal && currentId && (
      <MatchingExportModal
        open
        rfqId={currentId}
        rfqReference={rfq?.reference || currentId}
        scope={exportModal.scope}
        supplierIds={exportModal.supplierIds}
        onClose={() => setExportModal(null)}
        tr={tr}
        arabic={arabic}
      />
    )}
  </div>;
}
