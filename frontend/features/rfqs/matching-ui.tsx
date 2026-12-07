"use client";

import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode } from 'react';
import Link from 'next/link';
import {
  IconBookmark, IconBookmarkFilled, IconCircleCheck, IconDotsVertical, IconEye, IconFileInvoice, IconMapPin, IconMapPinCheck,
  IconMapPinOff, IconSend, IconUserCircle, IconX,
} from '@tabler/icons-react';
import { assetUrl } from '@/lib/api/client';
import {
  allowedActions, bestMatchType, companyInitials, invitationKey, INVITATION_LABELS, locationCoverage, LOCATION_KIND_LABELS,
  MATCH_LABELS, type LocationKind, type Match, type SupplierAction,
} from './matching-model';
import type { Translate } from './matching-panels';
import styles from './matched-suppliers.module.css';

export type ActionContext = { shortlist: boolean; invite: boolean; remind: boolean };

export const BRAND_LABELS: Record<string, string> = {
  confirmed: 'Requested brand listed', conflict: 'Different brands listed', unconfirmed: 'Brand not stated', not_requested: 'No brand requested',
};
export const brandStatus = (match: Match) =>
  (match.item_matches || []).map(line => line.brand).find(value => value && value !== 'not_requested') || 'not_requested';

/**
 * Side sheet on a native modal <dialog>: focus is trapped, Escape closes it and the
 * page behind is inert. It opens from the inline end, so RTL opens from the left.
 */
export function Sheet({ id, open, onClose, title, description, footer, children, tr, size = 'md' }: {
  id: string; open: boolean; onClose: () => void; title: ReactNode; description?: ReactNode; footer?: ReactNode;
  children: ReactNode; tr: Translate; size?: 'sm' | 'md';
}) {
  const ref = useRef<HTMLDialogElement | null>(null);
  useEffect(() => {
    const node = ref.current;
    if (!node || !open) return;
    const opener = document.activeElement as HTMLElement | null;
    const overflow = document.body.style.overflow;
    if (!node.open) node.showModal();
    document.body.style.overflow = 'hidden';
    return () => {
      document.body.style.overflow = overflow;
      if (node.open) node.close();
      if (opener?.isConnected) opener.focus({ preventScroll: true });
    };
  }, [open]);
  return <dialog ref={ref} id={id} className={styles.sheet} data-size={size} aria-labelledby={`${id}-title`}
    onCancel={event => { event.preventDefault(); onClose(); }}
    onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
    {open && <div className={styles.sheetInner}>
      <header className={styles.sheetHeader}>
        <div className={styles.sheetTitle}><h2 id={`${id}-title`}>{title}</h2>{description}</div>
        <button type="button" className={styles.iconButton} onClick={onClose} aria-label={tr('Close')}><IconX size={17}/></button>
      </header>
      <div className={styles.sheetBody}>{children}</div>
      {footer && <footer className={styles.sheetFooter}>{footer}</footer>}
    </div>}
  </dialog>;
}

/** Public company logo, or initials when there is none or it fails to load. */
export function CompanyMark({ name, logo, size = 'md' }: { name?: string | null; logo?: string | null; size?: 'md' | 'lg' }) {
  const src = logo ? assetUrl(logo) : '';
  return <span className={styles.companyMark} data-size={size} aria-hidden="true">
    <span>{companyInitials(name)}</span>
    {src && <img src={src} alt="" loading="lazy" decoding="async" onError={event => { event.currentTarget.hidden = true; }}/>}
  </span>;
}

export function MatchBadge({ match, tr }: { match: Match; tr: Translate }) {
  const type = bestMatchType(match);
  return type ? <span className={styles.tag} data-type={type}>{tr(MATCH_LABELS[type])}</span>
    : <span className={styles.tag} data-type="none">{tr('Not eligible')}</span>;
}

const LOCATION_ICONS: Record<LocationKind, typeof IconMapPin> = {
  exact: IconMapPinCheck, other_cities: IconMapPin, unspecified: IconMapPinOff, country: IconMapPin, no_city: IconMapPinOff, city_issue: IconMapPinOff,
};
export function LocationBadge({ match, city, tr }: { match: Match; city?: string | null; tr: Translate }) {
  const kind = locationCoverage(match, city);
  const Icon = LOCATION_ICONS[kind];
  const label = tr(LOCATION_KIND_LABELS[kind]);
  const others = match.service_locations || [];
  // Exact matches name the city; other cases explain the coverage without implying a match.
  const text = kind === 'exact' && city ? city : label;
  const tip = kind === 'other_cities' && others.length ? `${label}: ${others.join(', ')}` : label;
  return <span className={styles.location} data-kind={kind} title={tip}>
    <Icon size={14} aria-hidden="true"/><span>{text}</span>{text !== label && <span className={styles.srOnly}> — {label}</span>}
  </span>;
}

export function InvitationBadge({ match, tr }: { match: Match; tr: Translate }) {
  const key = invitationKey(match);
  return <span className={styles.pill} data-invitation={key}>{tr(INVITATION_LABELS[key])}</span>;
}

export const ACTION_LABELS: Record<SupplierAction, string> = {
  details: 'View details', profile: 'View supplier profile', shortlist: 'Shortlist supplier', invite: 'Send invitation',
  remind: 'Send reminder', quotation: 'View quotation',
};
const ACTION_ICONS: Record<SupplierAction, typeof IconEye> = {
  details: IconEye, profile: IconUserCircle, shortlist: IconBookmark, invite: IconSend, remind: IconSend, quotation: IconFileInvoice,
};

/**
 * Compact row actions. The menu is fixed-positioned so the scrolling table never clips
 * it; only actions allowed for this supplier's status and the viewer are listed.
 */
export function ActionsMenu({ match, can, saved, busy, onAction, tr }: {
  match: Match; can: ActionContext; saved: boolean; busy: boolean; onAction: (match: Match, action: SupplierAction) => void; tr: Translate;
}) {
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<CSSProperties>({});
  const wrap = useRef<HTMLDivElement | null>(null);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const actions = allowedActions(match, can);
  useEffect(() => {
    if (!open) return;
    wrap.current?.querySelector<HTMLElement>('[role="menuitem"]:not([aria-disabled="true"])')?.focus();
    const outside = (event: Event) => { if (!wrap.current?.contains(event.target as Node)) setOpen(false); };
    const dismiss = () => setOpen(false);
    document.addEventListener('pointerdown', outside);
    window.addEventListener('resize', dismiss);
    window.addEventListener('scroll', dismiss, true);
    return () => {
      document.removeEventListener('pointerdown', outside);
      window.removeEventListener('resize', dismiss);
      window.removeEventListener('scroll', dismiss, true);
    };
  }, [open]);
  const toggle = () => {
    const rect = trigger.current?.getBoundingClientRect();
    if (rect && !open) {
      const rtl = getComputedStyle(trigger.current!).direction === 'rtl';
      const below = window.innerHeight - rect.bottom > 280;
      setPosition({
        ...(below ? { top: rect.bottom + 4 } : { bottom: window.innerHeight - rect.top + 4 }),
        ...(rtl ? { left: Math.max(8, rect.left) } : { right: Math.max(8, window.innerWidth - rect.right) }),
      });
    }
    setOpen(value => !value);
  };
  const close = (focus = true) => { setOpen(false); if (focus) trigger.current?.focus(); };
  const onKeyDown = (event: KeyboardEvent) => {
    if (!open) return;
    const items = [...(wrap.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') || [])];
    const index = items.indexOf(document.activeElement as HTMLElement);
    const move = event.key === 'ArrowDown' ? 1 : event.key === 'ArrowUp' ? -1 : 0;
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); }
    else if (event.key === 'Tab') setOpen(false);
    else if (move && items.length) { event.preventDefault(); items[(index + move + items.length) % items.length].focus(); }
    else if (event.key === 'Home' || event.key === 'End') { event.preventDefault(); items.at(event.key === 'Home' ? 0 : -1)?.focus(); }
  };
  const name = match.supplier_name || tr('Supplier profile');
  return <div className={styles.menuWrap} ref={wrap} onKeyDown={onKeyDown}>
    <button type="button" ref={trigger} className={styles.iconButton} aria-haspopup="menu" aria-expanded={open}
      aria-label={`${tr('Actions')}: ${name}`} onClick={toggle} disabled={busy} aria-busy={busy}><IconDotsVertical size={16}/></button>
    {open && <div className={styles.menu} role="menu" aria-label={`${tr('Actions')}: ${name}`} style={position}>
      {actions.map(action => {
        const Icon = action === 'shortlist' && saved ? IconBookmarkFilled : ACTION_ICONS[action];
        const label = action === 'shortlist' && saved ? tr('Remove from shortlist') : tr(ACTION_LABELS[action]);
        const href = action === 'profile' ? match.profile_url : action === 'quotation' ? `/app/buyer/quote/${match.quotation_id}` : null;
        return href
          ? <Link key={action} role="menuitem" tabIndex={-1} href={href} onClick={() => close(false)}><Icon size={15}/>{label}</Link>
          : <button key={action} type="button" role="menuitem" tabIndex={-1} disabled={busy}
            onClick={() => { close(action !== 'details'); onAction(match, action); }}><Icon size={15}/>{label}</button>;
      })}
    </div>}
  </div>;
}

export function VerifiedMark({ match, tr }: { match: Match; tr: Translate }) {
  return match.verification_status === 'verified'
    ? <span className={styles.verified}><IconCircleCheck size={13}/>{tr('Verified')}</span>
    : <span className={styles.unverified}>{tr('Verification pending')}</span>;
}
