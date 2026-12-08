"use client";

import type { ReactNode } from 'react';
import Link from 'next/link';
import {
  IconAlertCircle, IconArrowUpRight, IconBookmark, IconBookmarkFilled, IconCircleCheck, IconFileInvoice, IconMail,
  IconMapPin, IconPhone, IconSend, IconWorld,
} from '@tabler/icons-react';
import {
  allowedActions, bestMatchType, deliveryLabel, invitationKey, INVITATION_LABELS, isPotential, isProductMatch,
  isSubmitted, locationCoverage, LOCATION_KIND_LABELS, MATCH_LABELS, MATCH_METHOD_LABELS, MATCH_TYPE_ORDER, reviewNotice,
  type Match, type SupplierAction,
} from './matching-model';
import { BRAND_LABELS, brandStatus, CompanyMark, MatchBadge, type ActionContext } from './matching-ui';
import { formatDate, type Translate } from './matching-panels';
import styles from './matched-suppliers.module.css';

function Section({ title, children }: { title: string; children: ReactNode }) {
  return <section className={styles.drawerSection}><h3>{title}</h3>{children}</section>;
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return <div><dt>{label}</dt><dd>{children}</dd></div>;
}

/** Everything the buyer may see about one supplier result. Private contacts and internal prices are never shown. */
export function SupplierDetails({ match, city, tr, arabic }: { match: Match; city?: string | null; tr: Translate; arabic: boolean }) {
  const product = isProductMatch(match);
  const potential = isPotential(match);
  // Strongest evidence first: exact, fuzzy, potential product, subcategory, main category.
  const lines = [...(match.item_matches || [])].sort((a, b) =>
    MATCH_TYPE_ORDER.indexOf(a.match_type) - MATCH_TYPE_ORDER.indexOf(b.match_type) || (a.line_number || 0) - (b.line_number || 0));
  const notice = reviewNotice(match);
  const type = bestMatchType(match);
  const location = locationCoverage(match, city);
  const brand = brandStatus(match);
  const requestedBrand = lines.find(line => line.brand_requested)?.brand_requested;
  const invitation = invitationKey(match);
  const taxonomy = [...new Map((match.matched_items || []).filter(item => item.main_category || item.subcategory)
    .map(item => [`${item.main_category}|${item.subcategory}`, item])).values()];
  const contacts = [
    match.business_email && { icon: <IconMail size={15}/>, label: tr('Business email'), value: <a href={`mailto:${match.business_email}`} dir="ltr">{match.business_email}</a> },
    match.business_phone && { icon: <IconPhone size={15}/>, label: tr('Business phone'), value: <a href={`tel:${match.business_phone}`} dir="ltr">{match.business_phone}</a> },
    match.website && { icon: <IconWorld size={15}/>, label: tr('Website'), value: <a href={/^https?:\/\//i.test(match.website) ? match.website : `https://${match.website}`} target="_blank" rel="noopener noreferrer nofollow" dir="ltr">{match.website}</a> },
  ].filter(Boolean) as { icon: ReactNode; label: string; value: ReactNode }[];
  const reason = product
    ? `${tr('Lists the requested product in its own product data for')} ${lines.filter(line => line.availability_confirmed).length || match.matched_item_count || 0} ${tr('of the RFQ items.')}`
    : potential ? tr(notice) : tr('Does not meet all RFQ requirements');
  return <div className={styles.drawerContent}>
    <div className={styles.drawerIdentity}>
      <CompanyMark name={match.supplier_name} logo={match.logo_url} size="lg"/>
      <div>
        <div className={styles.drawerBadges}>
          <span className={styles.groupBadge} data-group={product ? 'product' : 'potential'}>{product ? tr('Confirmed product match') : tr('Potential supplier')}</span>
          <MatchBadge match={match} tr={tr}/>
        </div>
        {match.verification_status === 'verified'
          ? <span className={styles.verified}><IconCircleCheck size={14}/>{tr('Verified company')}</span>
          : <span className={styles.unverified}>{tr('Verification pending')}</span>}
      </div>
    </div>

    {potential && <p className={styles.callout} data-tone="warning"><IconAlertCircle size={16}/>
      <span>{tr(notice)} {tr('Potential suppliers are never invited automatically. Invite only after reviewing the supplier.')}</span></p>}
    {match.invitation_review_required && <p className={styles.callout} data-tone="warning"><IconAlertCircle size={16}/>
      <span>{tr('Earlier invitation retained; current eligibility needs review.')}</span></p>}

    <Section title={tr('Company information')}>
      {match.description ? <p className={styles.drawerText}>{match.description}</p> : <p className={styles.muted}>{tr('No public company description.')}</p>}
    </Section>

    <Section title={tr('Matching reason')}>
      <dl className={styles.factGrid}>
        <Fact label={tr('Match type')}>{type ? tr(MATCH_LABELS[type]) : tr('Not eligible')}</Fact>
        <Fact label={tr('Result group')}>{product ? tr('Product Matches') : tr('Potential Suppliers')}</Fact>
      </dl>
      <p className={styles.drawerText}>{reason}</p>
      {product && <p className={styles.muted}>{tr('Technical compliance is not confirmed by this match; review specifications in the quotation.')}</p>}
    </Section>

    <Section title={`${tr('Matched RFQ items')} (${lines.length || match.matched_item_count || 0})`}>
      {lines.length ? <ol className={styles.lineList}>
        {lines.map(line => <li key={line.item_id}>
          <div className={styles.lineHead}>
            <span className={styles.lineNo}>{line.line_number || '•'}</span>
            <span className={styles.lineTitle}>{line.rfq_description}</span>
            <span className={styles.tag} data-type={line.match_type}>{tr(line.match_label)}</span>
          </div>
          <dl className={styles.lineFacts}>
            <Fact label={tr('Requested')}>{line.rfq_description}</Fact>
            <Fact label={tr('Supplier product')}>{line.supplier_product || <span className={styles.muted}>{tr('Product availability not confirmed')}</span>}</Fact>
            {line.match_method && MATCH_METHOD_LABELS[line.match_method] && <Fact label={tr('Matching evidence')}>{tr(MATCH_METHOD_LABELS[line.match_method])}</Fact>}
            {line.category && <Fact label={tr('Category')}>{line.category}</Fact>}
            {line.supplier_product && line.evidence_source && <Fact label={tr('Evidence')}>{tr(line.evidence_source)}</Fact>}
          </dl>
          {(line.matched_keywords?.length || line.missing_keywords?.length) ? <div className={styles.keywordList} aria-label={tr('Requested product words')}>
            {(line.matched_keywords || []).map(word => <span key={`m-${word}`} className={styles.keyword}>{word}</span>)}
            {(line.missing_keywords || []).map(word => <span key={`x-${word}`} className={styles.keyword} data-missing title={tr('Not found in the supplier product')}>{word}</span>)}
          </div> : null}
          {line.why?.length ? <>
            <h4 className={styles.whyTitle}>{tr('Why this supplier matched')}</h4>
            <ul className={styles.whyList}>{line.why.map(text => <li key={text}>{text}</li>)}</ul>
          </> : null}
          {line.unconfirmed_terms && <small className={styles.muted}>{tr('Not found in any supplier product data; confirm in the quotation')}: {line.unconfirmed_terms}</small>}
          {!line.availability_confirmed && line.related_product && <small className={styles.muted}>{tr('Related listing')}: {line.related_product}</small>}
        </li>)}
      </ol> : <p className={styles.muted}>{tr('No item-level matching detail was recorded for this supplier.')}</p>}
    </Section>

    <Section title={tr('Category and subcategory')}>
      {taxonomy.length ? <ul className={styles.taxonomyList}>{taxonomy.map(item => <li key={`${item.main_category}|${item.subcategory}`}>
        {item.discipline && <small>{item.discipline}</small>}
        <span>{[item.main_category, item.subcategory].filter(Boolean).join(' › ')}</span>
      </li>)}</ul>
        : match.matched_categories?.length ? <p className={styles.drawerText}>{match.matched_categories.join(' · ')}</p>
        : <p className={styles.muted}>{tr('Category not specified')}</p>}
    </Section>

    <Section title={tr('Location coverage')}>
      <p className={styles.locationLine} data-kind={location}><IconMapPin size={15}/>{tr(LOCATION_KIND_LABELS[location])}{location === 'exact' && city ? `: ${city}` : ''}</p>
      <dl className={styles.factGrid}>
        <Fact label={tr('RFQ delivery city')}>{city || tr('Delivery city not specified')}</Fact>
        <Fact label={tr('Service locations')}>{match.service_locations?.length ? match.service_locations.join(', ') : tr('Not specified')}</Fact>
      </dl>
    </Section>

    <Section title={tr('Brand compatibility')}>
      <p className={styles.drawerText}>{tr(BRAND_LABELS[brand] || 'Brand not stated')}{requestedBrand ? ` (${requestedBrand})` : ''}</p>
    </Section>

    <Section title={tr('Invitation history')}>
      <dl className={styles.factGrid}>
        <Fact label={tr('Invitation status')}><span className={styles.pill} data-invitation={invitation}>{tr(INVITATION_LABELS[invitation])}</span></Fact>
        <Fact label={tr('Invited')}>{match.invited_at ? formatDate(match.invited_at, arabic, false) : '—'}</Fact>
        {match.invitation_status && <>
          <Fact label={tr('Email')}>{tr(deliveryLabel(match.email_status))}</Fact>
          <Fact label={tr('SMS')}>{tr(deliveryLabel(match.sms_status))}</Fact>
          <Fact label={tr('Reminders sent')}>{match.reminder_count || 0}</Fact>
        </>}
      </dl>
      {!match.invitation_status && potential && <p className={styles.muted}>{tr('Potential suppliers are never invited automatically. Invite only after reviewing the supplier.')}</p>}
      {match.invitation_status && <p className={styles.muted}>{tr('A recorded invitation does not confirm email or SMS delivery.')}</p>}
    </Section>

    <Section title={tr('Quotation status')}>
      <dl className={styles.factGrid}>
        <Fact label={tr('Quotation')}>{isSubmitted(match.quotation_status) ? tr('Quotation received') : match.quotation_status === 'draft' ? tr('Draft in progress') : tr('Not submitted')}</Fact>
        <Fact label={tr('Pricing')}>{match.saved_price_available ? tr('Saved price available') : tr('Manual pricing required')}</Fact>
      </dl>
    </Section>

    <Section title={tr('Business contact')}>
      {contacts.length ? <ul className={styles.contactList}>{contacts.map(contact => <li key={contact.label}>{contact.icon}<span><small>{contact.label}</small>{contact.value}</span></li>)}</ul>
        : <p className={styles.muted}>{tr('No public business contact published.')}</p>}
      <p className={styles.muted}>{tr('Only contact details the supplier has chosen to publish are shown.')}</p>
    </Section>
  </div>;
}

/** Footer actions of the details drawer: the same permission rules as the row menu. */
export function SupplierActionsBar({ match, saved, can, busy, onAction, tr }: {
  match: Match; saved: boolean; can: ActionContext; busy: boolean; onAction: (match: Match, action: SupplierAction) => void; tr: Translate;
}) {
  const actions = allowedActions(match, can);
  return <div className={styles.drawerActions}>
    {actions.includes('profile') && match.profile_url && <Link className={styles.primaryButton} href={match.profile_url}>
      {tr('View supplier profile')}<IconArrowUpRight size={15} className={styles.flip}/></Link>}
    {actions.includes('quotation') && <Link className={styles.secondaryButton} href={`/app/buyer/quote/${match.quotation_id}`}><IconFileInvoice size={15}/>{tr('View quotation')}</Link>}
    {actions.includes('invite') && <button type="button" className={styles.secondaryButton} disabled={busy} onClick={() => onAction(match, 'invite')}><IconSend size={15}/>{tr('Send invitation')}</button>}
    {actions.includes('remind') && <button type="button" className={styles.secondaryButton} disabled={busy} onClick={() => onAction(match, 'remind')}><IconSend size={15}/>{tr('Send reminder')}</button>}
    {actions.includes('shortlist') && <button type="button" className={styles.secondaryButton} aria-pressed={saved} disabled={busy} onClick={() => onAction(match, 'shortlist')}>
      {saved ? <IconBookmarkFilled size={15}/> : <IconBookmark size={15}/>}{saved ? tr('Remove from shortlist') : tr('Shortlist supplier')}</button>}
  </div>;
}
