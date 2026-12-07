"use client";

import { useState } from 'react';
import { IconBan, IconCopy, IconExternalLink, IconX } from '@tabler/icons-react';
import { api, json } from '@/lib/api/client';
import { useApi } from '@/lib/api/use-api';
import { useServerList } from '@/features/shared/server-list';
import { Heading, State } from '@/features/shared/ui';
import { adminConfirm } from '@/features/shared/admin-confirm';
import { useToast } from '@/features/shared/toast';
import { useLocale } from '@/lib/locale';
import type { Schemas } from '@/lib/api/generated/schema';
import styles from './document-verification.module.css';

type Record_ = Schemas['AdminVerificationOut'];
type Detail = Schemas['AdminVerificationDetail'];

const EVENT_LABELS: Record<string, string> = {
  issued: 'Issued', backfilled: 'Registered from history', fingerprint_registered: 'PDF fingerprint registered',
  superseded: 'Superseded by a newer revision', revoked: 'Revoked',
};

const formatDate = (value: string | null | undefined, arabic: boolean) => value
  ? new Intl.DateTimeFormat(arabic ? 'ar-SA-u-ca-gregory' : 'en-GB', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Riyadh' }).format(new Date(value))
  : '—';

function StatusPill({ status, t }: { status: string; t: (value: string) => string }) {
  return <span className={styles.pill} data-status={status}>{t(status === 'valid' ? 'Valid' : status === 'superseded' ? 'Superseded' : 'Revoked')}</span>;
}

function RecordDetail({ id, onClose, onChanged }: { id: string; onClose: () => void; onChanged: () => void }) {
  const { t, arabic } = useLocale();
  const toast = useToast();
  const detail = useApi<Detail>(`admin/document-verifications/${id}`);
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const record = detail.data;
  const revoke = async () => {
    if (!record || busy || reason.trim().length < 10) return;
    if (!await adminConfirm(`${t('Revoke verification')} ${record.public_reference} (${t('revision')} ${record.revision})? ${t('Anyone checking this code will see that the document was revoked. This cannot be undone.')}`)) return;
    setBusy(true);
    try {
      await api(`admin/document-verifications/${record.id}/revoke`, { method: 'POST', body: json({ reason: reason.trim() }) });
      toast.success(t('Verification revoked'));
      setReason(''); detail.reload(); onChanged();
    } catch (error) { toast.error(t('Action failed'), error instanceof Error ? error.message : t('Could not revoke this record.')); }
    finally { setBusy(false); }
  };
  return <section className={`panel ${styles.detail}`} aria-label={t('Verification record')}>
    <div className={styles.detailHead}>
      <h2>{record ? `${record.public_reference} · ${t('revision')} ${record.revision}` : t('Verification record')}</h2>
      <button type="button" className={styles.iconButton} onClick={onClose} aria-label={t('Close')}><IconX size={18}/></button>
    </div>
    <State loading={detail.loading && !record} error={detail.error} retry={detail.reload}/>
    {record && <>
      <dl className={styles.facts}>
        <div><dt>{t('Status')}</dt><dd><StatusPill status={record.status} t={t}/></dd></div>
        <div><dt>{t('Document type')}</dt><dd>{record.document_type === 'rfq' ? 'RFQ' : t('Quotation')}</dd></div>
        <div><dt>{t('Issuer')}</dt><dd>{record.issuer_name || '—'}</dd></div>
        <div><dt>{t('Issued')}</dt><dd>{formatDate(record.issued_at, arabic)}</dd></div>
        <div><dt>{t('Source revision')}</dt><dd>{record.source_revision}</dd></div>
        <div><dt>{t('Public lookups')}</dt><dd>{record.verification_count} · {formatDate(record.last_verified_at, arabic)}</dd></div>
        <div><dt>{t('Integrity checks')}</dt><dd>{record.integrity_check_count} · {formatDate(record.last_integrity_check_at, arabic)}</dd></div>
        <div className={styles.wide}><dt>{t('Verification code')}</dt><dd dir="ltr" className={styles.mono}>{record.verification_code}</dd></div>
        <div className={styles.wide}><dt>{t('Internal document ID')}</dt><dd dir="ltr" className={styles.mono}>{record.document_id}</dd></div>
        {record.status === 'revoked' && <div className={styles.wide}><dt>{t('Revocation reason')}</dt><dd>{record.revocation_reason} · {formatDate(record.revoked_at, arabic)}</dd></div>}
        {record.backfilled && <div className={styles.wide}><dt>{t('Origin')}</dt><dd>{t('Registered from historical data. No original PDF bytes exist, so integrity checks report “unavailable” until a new PDF is issued.')}</dd></div>}
      </dl>
      <h3>{t('Revisions')}</h3>
      <ol className={styles.list}>{record.revisions.map(rev => <li key={rev.id} data-current={rev.id === record.id}>
        <span>{t('Revision')} {rev.revision}</span><StatusPill status={rev.status} t={t}/><span className={styles.mono} dir="ltr">{rev.verification_code}</span>
        <span>{formatDate(rev.issued_at, arabic)}</span></li>)}</ol>
      <h3>{t('Registered PDF fingerprints')}</h3>
      {record.fingerprints.length ? <ul className={styles.list}>{record.fingerprints.map(print => <li key={print.sha256}>
        <span>{print.variant}</span><span className={styles.mono} dir="ltr">{print.sha256.slice(0, 16)}…</span>
        <span>{Math.round(print.size_bytes / 1024)} KB</span><span>{formatDate(print.created_at, arabic)}</span></li>)}</ul>
        : <p className={styles.muted}>{t('No PDF has been issued for this record yet.')}</p>}
      <h3>{t('Activity')}</h3>
      <ul className={styles.list}>{record.events.map((event, index) => <li key={`${event.created_at}-${index}`}>
        <span>{t(EVENT_LABELS[event.event] || event.event)}</span>
        <span className={styles.muted}>{[event.detail.variant, event.detail.reason].filter(Boolean).map(String).join(' · ')}</span>
        <span>{formatDate(event.created_at, arabic)}</span></li>)}</ul>
      {record.status !== 'revoked' && <form className={styles.revoke} onSubmit={event => { event.preventDefault(); void revoke(); }}>
        <label>{t('Revoke this verification record')}
          <textarea value={reason} onChange={event => setReason(event.target.value)} minLength={10} maxLength={500} rows={3} required
            placeholder={t('Reason (minimum 10 characters), for example: issued in error or reported forgery')}/></label>
        <p className={styles.muted}>{t('Revocation is for documents that must no longer be relied on. Closing an RFQ or an expired quotation does not require revocation.')}</p>
        <button type="submit" className={styles.danger} disabled={busy || reason.trim().length < 10}><IconBan size={16}/>{busy ? t('Revoking…') : t('Revoke verification')}</button>
      </form>}
    </>}
  </section>;
}

/** Admin workspace: search, filter and manage public document verification records. */
export default function DocumentVerificationAdmin() {
  const { t, arabic } = useLocale();
  const toast = useToast();
  const [type, setType] = useState('');
  const [status, setStatus] = useState('');
  const [selected, setSelected] = useState('');
  const filters = new URLSearchParams();
  if (type) filters.set('document_type', type);
  if (status) filters.set('status', status);
  const base = `admin/document-verifications${filters.size ? `?${filters.toString()}` : ''}`;
  const list = useServerList<Record_>(base, 'Search by reference, code or document ID');
  const copy = async (url: string) => {
    try { await navigator.clipboard.writeText(url); toast.success(t('Verification link copied')); }
    catch { toast.error(t('Action failed'), t('Copy is not available in this browser.')); }
  };
  return <>
    <Heading title={t('Document verification')} description={t('Public authenticity records for issued RFQs and quotations. Only the reference, type, revision, issue date and status are ever shown publicly.')}/>
    <div className={styles.toolbar}>
      {list.controls}
      <label className="field">{t('Document type')}<select value={type} onChange={event => setType(event.target.value)}>
        <option value="">{t('All types')}</option><option value="rfq">RFQ</option><option value="quotation">{t('Quotation')}</option></select></label>
      <label className="field">{t('Status')}<select value={status} onChange={event => setStatus(event.target.value)}>
        <option value="">{t('All statuses')}</option><option value="valid">{t('Valid')}</option><option value="superseded">{t('Superseded')}</option>
        <option value="revoked">{t('Revoked')}</option></select></label>
    </div>
    <State loading={list.loading && !list.data} error={list.error} retry={list.reload}/>
    <div className={styles.tableWrap}>
      <table className={styles.table}>
        <thead><tr><th>{t('Reference')}</th><th>{t('Type')}</th><th>{t('Revision')}</th><th>{t('Status')}</th><th>{t('Issued')}</th>
          <th>{t('Issuer')}</th><th>{t('Lookups')}</th><th>{t('PDF integrity')}</th><th><span className="sr-only">{t('Actions')}</span></th></tr></thead>
        <tbody>
          {list.rows.map(row => <tr key={row.id} data-selected={row.id === selected}>
            <td><button type="button" className={styles.link} onClick={() => setSelected(row.id)}>{row.public_reference}</button></td>
            <td>{row.document_type === 'rfq' ? 'RFQ' : t('Quotation')}</td>
            <td>{row.revision}</td>
            <td><StatusPill status={row.status} t={t}/></td>
            <td>{formatDate(row.issued_at, arabic)}</td>
            <td>{row.issuer_name || '—'}</td>
            <td>{row.verification_count}</td>
            <td>{row.fingerprint_count ? `${row.fingerprint_count} ${t('registered')}` : row.backfilled ? t('Historical, no original') : t('Not yet issued')}</td>
            <td className={styles.actions}>
              <button type="button" className={styles.iconButton} onClick={() => void copy(row.verification_url)} aria-label={`${t('Copy verification link')}: ${row.public_reference}`} title={t('Copy verification link')}><IconCopy size={16}/></button>
              <a className={styles.iconButton} href={row.verification_url} target="_blank" rel="noopener noreferrer" aria-label={`${t('Open public verification page')}: ${row.public_reference}`} title={t('Open public verification page')}><IconExternalLink size={16}/></a>
            </td>
          </tr>)}
          {!list.loading && !list.rows.length && <tr><td colSpan={9} className={styles.empty}>{t('No verification records match these filters.')}</td></tr>}
        </tbody>
      </table>
    </div>
    {selected && <RecordDetail key={selected} id={selected} onClose={() => setSelected('')} onChanged={list.reload}/>}
  </>;
}
