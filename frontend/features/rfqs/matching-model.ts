import type { Schemas } from '@/lib/api/generated/schema';

export type Match = Schemas['MatchSummary'];
// Display page size only: the matching engine evaluates every supplier regardless.
export const PAGE_SIZE = 10;
export const PAGE_SIZES = [10, 20, 50] as const;
// Product matches: the supplier's own product data lists the requested product (stage 1).
export const isProductMatch = (match: Match) => match.status === 'eligible' || match.status === 'partial';
// Potential suppliers: category fallback only; product availability is not confirmed.
export const isPotential = (match: Match) => match.status === 'potential';
export const isRecommended = isProductMatch;
export type ItemMatch = NonNullable<Match['item_matches']>[number];
export const MATCH_LABELS: Record<string, string> = {
  exact_product: 'Exact Product Match', fuzzy_product: 'Fuzzy Product Match', potential_product: 'Potential Product Match',
  subcategory: 'Subcategory Match', main_category: 'Main Category Match',
};
/** Strongest first; also the default display order of match types. */
export const MATCH_TYPE_ORDER = ['exact_product', 'fuzzy_product', 'potential_product', 'subcategory', 'main_category'] as const;
export const FALLBACK_NOTICE = 'Relevant supplier category found. Requested product availability is not confirmed.';
export const POTENTIAL_PRODUCT_NOTICE = 'Related supplier product found. It is not confirmed to be the requested product; review it before inviting the supplier.';
/** Strongest per-line match type for a supplier row: exact > fuzzy > potential product > subcategory > main category. */
export function bestMatchType(match: Match): string | null {
  const types = (match.item_matches || []).map(row => row.match_type);
  return MATCH_TYPE_ORDER.find(type => types.includes(type as ItemMatch['match_type'])) || null;
}
/** Review notice for a potential supplier: related product evidence or category only. */
export const reviewNotice = (match: Match) =>
  (match.item_matches || []).some(line => line.match_type === 'potential_product')
  && !(match.item_matches || []).some(line => line.match_type === 'subcategory' || line.match_type === 'main_category')
    ? POTENTIAL_PRODUCT_NOTICE : FALLBACK_NOTICE;
/** Matching evidence wording for one line (backend match_method), never a confidence percentage. */
export const MATCH_METHOD_LABELS: Record<string, string> = {
  exact_material_link: 'Approved link to the requested Material Master product',
  exact_description: 'Identical product description',
  normalized_description: 'Same product words (case, punctuation, plurals, word order)',
  approved_alias: 'Approved product alias',
  fuzzy_description: 'Different wording or spelling of the product',
  relaxed_description: 'Same kind of product; some requested words not found',
  potential_description: 'Related product sharing identity words',
  subcategory: 'Approved subcategory capability',
  main_category: 'Approved main category capability',
};
export const isSubmitted = (status?: string | null) =>
  ['submitted', 'shortlisted', 'awarded', 'rejected'].includes(status || '');

// Unknown backend reasons are deliberately not echoed: internal item markers,
// identifiers and job diagnostics do not belong in a buyer-facing explanation.
export function eligibilityReason(match: Match): string {
  const reasons = match.reasons || [];
  if (match.status === 'location_mismatch' || match.service_coverage_status === 'not covered') return 'location';
  if (match.status === 'location_unconfirmed' || match.status === 'coverage_unknown') return 'coverage';
  if (match.status === 'brand_mismatch') return 'brand';
  if (match.status === 'insufficient_evidence') return 'broad_category';
  if (match.status === 'pending_approval') return 'approval';
  if (match.status === 'inactive') return 'inactive';
  if (reasons.includes('Missing required project qualifications.')) return 'qualifications';
  if (reasons.includes('Capability was rejected by administration.')) return 'rejected';
  if (match.status === 'no_capability' || reasons.some(reason => /no .*capability|material.*not found|hierarchy does not match/i.test(reason))) return 'capability';
  if (match.status === 'unverified') return 'verification';
  return 'requirements';
}

export type MatchEvidence = 'material' | 'description' | 'related' | 'subcategory' | 'category' | null;

export function matchEvidence(match: Match): MatchEvidence {
  // match_strength is computed by the backend from persisted evidence markers.
  if (match.match_strength === 'exact') return 'material';
  if (match.match_strength === 'product') return 'description';
  if (match.match_strength === 'potential') return 'related';
  if (match.match_strength === 'capability') return 'subcategory';
  if (match.match_strength === 'broad') return 'category';
  const levels = match.match_levels || [];
  const reasons = match.reasons || [];
  if (levels.includes('exact material') || reasons.some(r => r.startsWith('Approved exact material capability in '))) return 'material';
  if (levels.includes('fuzzy description') || levels.includes('product family') || levels.includes('product alias')) return 'description';
  if (levels.includes('exact subcategory') || levels.includes('subcategory') || reasons.some(r => r.startsWith('Approved exact subcategory capability in '))) return 'subcategory';
  if (
    levels.includes('main category')
    || levels.includes('keyword/catalog match')
    || levels.includes('AI-assisted semantic match')
    || reasons.some(r => r.startsWith('Approved main category capability in ') || r.startsWith('Approved keyword/catalog match:') || r.startsWith('Approved AI-assisted semantic match:'))
  ) return 'category';
  return null;
}

export function matchingState(data?: Schemas['MatchResults'], stalled = false) {
  if (!data) return { label: 'loading', busy: false, inconsistent: false };
  const busy = ['published', 'matching_queued', 'matching_in_progress'].includes(data.progress);
  const eligible = data.matches.filter(isRecommended).length;
  const inconsistent = (data.progress === 'no_eligible_suppliers' && (eligible > 0 || (data.matched_suppliers || 0) > 0))
    || (data.matched_suppliers === 0 && eligible > 0)
    || (data.progress === 'invitations_available' && data.invited_suppliers === 0);
  const label = inconsistent || (busy && stalled) ? 'review'
    : data.progress === 'matching_failed' ? 'failed'
    : data.progress === 'matching_queued' || data.progress === 'published' ? 'queued'
    : data.progress === 'matching_in_progress' ? 'processing'
    : data.progress === 'no_eligible_suppliers' ? 'no_eligible'
    : data.progress === 'draft' ? 'draft'
    : data.progress === 'closed' ? 'closed' : 'completed';
  return { label, busy: busy && !stalled && !inconsistent, inconsistent };
}

// ---- Display state: tabs, server-side supplier queries and pagination ----

export const TABS = ['product', 'potential', 'total', 'invitations', 'quotations', 'notifications'] as const;
export type Tab = typeof TABS[number];
export type SupplierView = 'product' | 'potential' | 'total';
export const SUPPLIER_VIEWS: SupplierView[] = ['product', 'potential', 'total'];
export const isSupplierView = (value: unknown): value is SupplierView => SUPPLIER_VIEWS.includes(value as SupplierView);
// 'filtered' is the earlier name of the product view (kept for saved links).
export const toTab = (value: unknown): Tab | null => value === 'filtered' ? 'product' : TABS.includes(value as Tab) ? value as Tab : null;
export const isTab = (value: unknown): value is Tab => toTab(value) !== null;

export type SupplierQuery = {
  q: string; discipline: string; main_category_id: string; subcategory_id: string;
  match_type: string; location: string; brand: string; quotation: string; invitation: string;
  sort: string; limit: number; offset: number;
};
export const FILTER_KEYS = ['discipline', 'main_category_id', 'subcategory_id', 'match_type', 'location', 'brand', 'quotation', 'invitation'] as const;
export type FilterKey = typeof FILTER_KEYS[number];
/** Secondary filters kept in the advanced filters drawer on every screen size. */
export const ADVANCED_FILTER_KEYS: FilterKey[] = ['discipline', 'main_category_id', 'subcategory_id', 'brand'];
export const emptySupplierQuery = (): SupplierQuery => ({
  q: '', discipline: '', main_category_id: '', subcategory_id: '', match_type: '', location: '', brand: '', quotation: '', invitation: '',
  sort: 'relevance', limit: PAGE_SIZE, offset: 0,
});
export const activeFilterCount = (query: SupplierQuery) => FILTER_KEYS.filter(key => query[key]).length;

// Server-side filter values (see matching/rfqs/{id}/results).
export const MATCH_TYPE_FILTERS: Record<string, string> = {
  exact: 'Exact Product Match', product: 'Fuzzy Product Match', potential: 'Potential Product Match',
  capability: 'Subcategory Match', broad: 'Main Category Match',
};
export const QUOTATION_FILTERS: Record<string, string> = {
  received: 'Quotation received', saved_price: 'Saved price available', manual: 'Manual pricing required',
};
export const INVITATION_FILTERS: Record<string, string> = {
  not_invited: 'Not invited', pending: 'Invitation pending', accepted: 'Accepted', declined: 'Declined',
};
export const SORTS: Record<string, string> = { relevance: 'Best match', score: 'Match score', name: 'Name A–Z', name_desc: 'Name Z–A' };

/** Company initials for the logo fallback (two letters, script-aware). */
export function companyInitials(name?: string | null) {
  const words = (name || '').replace(/[^\p{L}\p{N}\s]/gu, ' ').trim().split(/\s+/).filter(Boolean);
  if (!words.length) return '—';
  return words.slice(0, 2).map(word => Array.from(word)[0]).join('').toLocaleUpperCase();
}

export type LocationKind = 'exact' | 'other_cities' | 'unspecified' | 'country' | 'no_city' | 'city_issue';
/**
 * Delivery coverage from the saved per-line location signals. Location ranks results,
 * it never rejects a supplier, so this is display only.
 */
export function locationCoverage(match: Match, rfqCity?: string | null): LocationKind {
  const signals = (match.item_matches || []).map(line => line.location).filter(Boolean) as string[];
  if (signals.includes('invalid_city')) return 'city_issue';
  if (!rfqCity?.trim() || signals.includes('not_specified')) return 'no_city';
  if (signals.includes('covered') || match.service_coverage_status === 'covered') return 'exact';
  if (signals.includes('country_conflict')) return 'country';
  const city = rfqCity.trim().toLocaleLowerCase();
  const cities = (match.service_locations || []).map(value => value.trim().toLocaleLowerCase());
  if (cities.includes(city)) return 'exact';
  if (signals.includes('not_covered') || match.service_coverage_status === 'not covered' || cities.length) return 'other_cities';
  return 'unspecified';
}
export const LOCATION_KIND_LABELS: Record<LocationKind, string> = {
  exact: 'Exact delivery location match', other_cities: 'Serves other cities', unspecified: 'Location coverage not specified',
  country: 'Different country', no_city: 'Delivery city not specified', city_issue: 'Delivery city needs correction',
};

export type InvitationKey = 'quoted' | 'accepted' | 'declined' | 'pending' | 'not_invited';
export function invitationKey(match: Pick<Match, 'invitation_status' | 'quotation_status'>): InvitationKey {
  if (isSubmitted(match.quotation_status)) return 'quoted';
  if (match.invitation_status === 'accepted') return 'accepted';
  if (match.invitation_status === 'declined') return 'declined';
  if (match.invitation_status && match.invitation_status !== 'cancelled') return 'pending';
  return 'not_invited';
}
export const INVITATION_LABELS: Record<InvitationKey, string> = {
  quoted: 'Quotation received', accepted: 'Accepted', declined: 'Declined', pending: 'Invitation pending', not_invited: 'Not invited',
};

/** Supplier actions allowed by the supplier's current status and the viewer's permissions. */
export type SupplierAction = 'details' | 'profile' | 'shortlist' | 'invite' | 'remind' | 'quotation';
export function allowedActions(match: Match, can: { shortlist: boolean; invite: boolean; remind: boolean }): SupplierAction[] {
  const key = invitationKey(match);
  const actions: SupplierAction[] = ['details'];
  if (match.profile_url) actions.push('profile');
  if (can.shortlist) actions.push('shortlist');
  // Potential suppliers are only ever invited by an explicit buyer decision.
  if (can.invite && isPotential(match) && key === 'not_invited') actions.push('invite');
  if (can.remind && match.invitation_id && (key === 'pending' || key === 'accepted')) actions.push('remind');
  if (match.quotation_id) actions.push('quotation');
  return actions;
}

export type PageQuery = { limit: number; offset: number };
export type NotificationQuery = PageQuery & { channel: string; group: string };
export type ViewState = {
  rfq: string;
  product: SupplierQuery;
  potential: SupplierQuery;
  total: SupplierQuery;
  invitations: PageQuery;
  quotations: PageQuery & { kind: 'automatic' | 'manual' };
  notifications: NotificationQuery;
};
export const initialViews = (rfq: string): ViewState => ({
  rfq, product: emptySupplierQuery(), potential: emptySupplierQuery(), total: emptySupplierQuery(),
  invitations: { limit: PAGE_SIZE, offset: 0 },
  quotations: { limit: PAGE_SIZE, offset: 0, kind: 'automatic' },
  notifications: { limit: PAGE_SIZE, offset: 0, channel: '', group: '' },
});

/** Server-side paged, filtered and sorted supplier results. Only non-default values are sent. */
export function supplierResultsPath(rfqId: string, view: SupplierView, query: SupplierQuery) {
  const params = new URLSearchParams({ limit: String(query.limit), offset: String(query.offset) });
  if (view !== 'product') params.set('view', view);
  const q = query.q.trim();
  if (q) params.set('q', q);
  for (const key of FILTER_KEYS) {
    const value = String(query[key] || '').trim();
    if (value) params.set(key, value);
  }
  if (query.sort && query.sort !== 'relevance') params.set('sort', query.sort);
  return `matching/rfqs/${rfqId}/results?${params.toString()}`;
}

/** Invitation pages reuse the results endpoint with a single supplier row. */
export const invitationResultsPath = (rfqId: string, page: PageQuery) =>
  `matching/rfqs/${rfqId}/results?limit=1&offset=0&invitation_limit=${page.limit}&invitation_offset=${page.offset}`;

export function notificationsPath(rfqId: string, query: NotificationQuery) {
  const params = new URLSearchParams({ limit: String(query.limit), offset: String(query.offset) });
  if (query.channel) params.set('channel', query.channel);
  if (query.group) params.set('group', query.group);
  return `matching/rfqs/${rfqId}/notifications?${params.toString()}`;
}

/** 1-based inclusive display range, e.g. {from: 1, to: 10, total: 94}. */
export function pageRange(offset: number, limit: number, total: number) {
  if (!total) return { from: 0, to: 0, total: 0, page: 1, pages: 1 };
  const from = Math.min(offset + 1, total);
  return { from, to: Math.min(offset + limit, total), total, page: Math.floor(offset / limit) + 1, pages: Math.max(1, Math.ceil(total / limit)) };
}

// Buyer-facing delivery groups returned by matching/rfqs/{id}/notifications.
export const NOTIFICATION_GROUPS = ['queued', 'accepted', 'delivered', 'failed', 'bounced', 'skipped'] as const;
export const NOTIFICATION_GROUP_LABELS: Record<string, string> = {
  queued: 'Queued', accepted: 'Provider accepted', delivered: 'Delivered', failed: 'Failed', bounced: 'Bounced', skipped: 'Skipped',
};
export const DELIVERY_LABELS: Record<string, string> = {
  not_queued: 'Not sent', queued: 'Queued', sending: 'Sending', retry_scheduled: 'Retry scheduled',
  accepted: 'Accepted by provider', sent: 'Sent', delivered: 'Delivered', failed: 'Failed', hard_bounced: 'Bounced',
  soft_bounced: 'Soft bounce, retrying', suppressed: 'Address suppressed', skipped: 'Not sent', uncertain: 'Outcome uncertain',
  simulated: 'Simulated (test mode)',
};
export const deliveryLabel = (status?: string | null) => DELIVERY_LABELS[status || 'not_queued'] || status || 'Not sent';
export const FAILURE_REASON_LABELS: Record<string, string> = {
  no_contact: 'No valid contact', invalid_contact: 'Invalid contact', opted_out: 'Recipient opted out',
  suppressed: 'Address suppressed', invalid_recipient: 'Invalid recipient', duplicate_suppressed: 'Duplicate suppressed',
  invitation_no_longer_eligible: 'Invitation no longer eligible', authorization_changed: 'Authorization changed',
  eligibility_review_required: 'Eligibility review required', rfq_closed_or_expired: 'RFQ closed or expired',
  superseded_not_eligible: 'Superseded', whatsapp_not_configured: 'WhatsApp not configured',
  provider_error: 'Provider error', hard_bounced: 'Hard bounce', soft_bounced: 'Soft bounce',
};
export const failureReasonLabel = (reason?: string | null) =>
  reason ? FAILURE_REASON_LABELS[reason] || reason.replaceAll('_', ' ') : '';
