"use client";
import { useEffect, useState } from 'react';
import { ApiError } from '@/lib/api/errors';
import { api, json } from '@/lib/api/client';
import { useApi } from '@/lib/api/use-api';
import { AdminModal, FormField, ModalBody, ModalFooter, ModalHeader } from '@/features/shared/admin-modal';
import { State } from '@/features/shared/ui';
import { Button } from '@/components/ui/button';
import { useLocale } from '@/lib/locale';
import { useToast } from '@/features/shared/toast';
import type { Schemas } from '@/lib/api/generated/schema';

function toLocalDateTimeInput(value: string | Date): string {
  const date = typeof value === 'string' ? new Date(value) : value;
  if (Number.isNaN(date.getTime())) return '';
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

export function ReopenRFQModal({
  rfqId,
  open,
  isAdmin = true,
  onClose,
  onSuccess,
}: {
  rfqId: string;
  open: boolean;
  isAdmin?: boolean;
  onClose: () => void;
  onSuccess: () => void;
}) {
  const { t, arabic } = useLocale();
  const toast = useToast();
  const preview = useApi<Schemas['ReopenPreviewOut']>(open && rfqId ? `rfqs/${rfqId}/reopen-preview` : null);
  const [newDeadline, setNewDeadline] = useState('');
  const [reason, setReason] = useState('');
  const [rerunMatching, setRerunMatching] = useState(true);
  const [notifySuppliers, setNotifySuppliers] = useState(true);
  const [publicVisible, setPublicVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!preview.data) return;
    const suggested = new Date(Date.now() + 7 * 24 * 60 * 60 * 1000);
    setNewDeadline(toLocalDateTimeInput(suggested));
    setPublicVisible(preview.data.public_display_authorized);
    setReason('');
    setError('');
  }, [preview.data]);

  async function handleConfirm(event: React.FormEvent) {
    event.preventDefault();
    if (!preview.data || busy) return;
    const parsed = new Date(newDeadline);
    if (!newDeadline || Number.isNaN(parsed.getTime()) || parsed.getTime() <= Date.now()) {
      setError(t('Response deadline must be in the future'));
      return;
    }
    if (preview.data.reason_required && reason.trim().length < 3) {
      setError(t('A reason is required to reopen a cancelled RFQ'));
      return;
    }
    setBusy(true);
    setError('');
    try {
      const result = await api<Schemas['RFQReopenOut']>(`rfqs/${rfqId}/reopen`, {
        method: 'POST',
        body: json({
          expected_revision: preview.data.revision,
          new_deadline: parsed.toISOString(),
          reason: reason.trim() || null,
          rerun_matching: rerunMatching,
          notify_invited_suppliers: notifySuppliers,
          ...(isAdmin ? { public_display_authorized: publicVisible } : {}),
        }),
      });
      toast.success(
        t('RFQ reopened successfully'),
        `${t('Status')}: ${t(result.new_status.replaceAll('_', ' '))} · ${t('Quotations preserved')}: ${result.quotations_preserved} · ${t('Invitations preserved')}: ${result.invitations_preserved}`,
      );
      onSuccess();
      onClose();
    } catch (cause) {
      const msg =
        cause instanceof ApiError && cause.status === 409
          ? cause.message
          : cause instanceof Error
            ? cause.message
            : t('Could not reopen RFQ');
      setError(msg);
      toast.error(t('Could not reopen RFQ'), msg);
    } finally {
      setBusy(false);
    }
  }

  const minLocal = toLocalDateTimeInput(new Date(Date.now() + 60000));

  return (
    <AdminModal open={open} size="md" onRequestClose={() => !busy && onClose()}>
      <ModalHeader onClose={() => !busy && onClose()} disabled={busy}>
        <h2>{t('Reopen RFQ')}</h2>
      </ModalHeader>
      <ModalBody>
        <div dir={arabic ? 'rtl' : 'ltr'} className="live-form">
          <State {...preview} retry={preview.reload} />
          {preview.data && (
            <form id="reopen-rfq-form" onSubmit={handleConfirm} className="live-form">
              <div className="panel" style={{ padding: '12px', marginBottom: '12px' }}>
                <p><strong>{t('RFQ reference')}:</strong> {preview.data.reference}</p>
                <p><strong>{t('Title')}:</strong> {preview.data.title}</p>
                <p><strong>{t('Current status')}:</strong> {t(preview.data.status.replaceAll('_', ' '))}</p>
                <p><strong>{t('Existing deadline')}:</strong> {new Date(preview.data.response_deadline).toLocaleString()}</p>
                <p>
                  <strong>{t('Existing quotations')}:</strong> {preview.data.quotations_count} ({preview.data.quotations_submitted} {t('submitted')}, {preview.data.quotations_draft} {t('draft')})
                </p>
                <p>
                  <strong>{t('Previous invitations')}:</strong> {preview.data.invitations_count} ({preview.data.invitations_active} {t('active')}, {preview.data.invitations_cancelled} {t('cancelled')}, {preview.data.invitations_declined} {t('declined')})
                </p>
              </div>

              {preview.data.status === 'cancelled' && (
                <p className="notice warn" role="alert">
                  {t('This RFQ was cancelled. Reopening will restore it to active procurement, preserve all historical quotations and invitations, and require an audit reason.')}
                </p>
              )}

              {!preview.data.can_reopen ? (
                <p className="notice" role="alert">{preview.data.block_reason || t('This RFQ cannot be reopened.')}</p>
              ) : (
                <>
                  <FormField label={t('New response deadline')}>
                    <input
                      type="datetime-local"
                      required
                      min={minLocal}
                      value={newDeadline}
                      disabled={busy}
                      onChange={(e) => setNewDeadline(e.target.value)}
                    />
                  </FormField>

                  <FormField
                    label={preview.data.reason_required ? t('Reason for reopening (required)') : t('Reason for reopening (optional)')}
                  >
                    <textarea
                      rows={3}
                      required={preview.data.reason_required}
                      minLength={preview.data.reason_required ? 3 : undefined}
                      maxLength={1000}
                      value={reason}
                      disabled={busy}
                      placeholder={t('Explain why this RFQ is being reopened...')}
                      onChange={(e) => setReason(e.target.value)}
                    />
                  </FormField>

                  <label style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                    <input
                      type="checkbox"
                      checked={rerunMatching}
                      disabled={busy}
                      onChange={(e) => setRerunMatching(e.target.checked)}
                    />
                    <span>{t('Run supplier matching after reopening (adds newly eligible suppliers without duplicating invitations)')}</span>
                  </label>

                  <label style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                    <input
                      type="checkbox"
                      checked={notifySuppliers}
                      disabled={busy}
                      onChange={(e) => setNotifySuppliers(e.target.checked)}
                    />
                    <span>{t('Notify existing invited suppliers about the new deadline')}</span>
                  </label>

                  {isAdmin && (
                    <label style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                      <input
                        type="checkbox"
                        checked={publicVisible}
                        disabled={busy}
                        onChange={(e) => setPublicVisible(e.target.checked)}
                      />
                      <span>{t('Visible on public Open RFQs page')}</span>
                    </label>
                  )}
                </>
              )}

              {error && <p className="notice" role="alert">{error}</p>}
            </form>
          )}
        </div>
      </ModalBody>
      <ModalFooter>
        <Button type="button" variant="outline" disabled={busy} onClick={onClose}>
          {t('Cancel')}
        </Button>
        {preview.data?.can_reopen && (
          <Button type="submit" form="reopen-rfq-form" disabled={busy}>
            {busy ? t('Reopening...') : t('Confirm Reopen')}
          </Button>
        )}
      </ModalFooter>
    </AdminModal>
  );
}

export function RFQAuditHistory({ id }: { id: string }) {
  const { t, arabic } = useLocale();
  const q = useApi<Schemas['RFQHistoryEventOut'][]>(`rfqs/${id}/history`);
  if (!q.loading && !q.error && !q.data?.length) return null;
  return (
    <section id="history" className="panel" dir={arabic ? 'rtl' : 'ltr'}>
      <h2>{t('RFQ Audit History')}</h2>
      <State {...q} retry={q.reload} />
      {q.data && q.data.length > 0 && (
        <div style={{ display: 'grid', gap: '10px' }}>
          {q.data.map((ev) => (
            <article key={ev.id} style={{ borderBottom: '1px solid var(--border, #e5e7eb)', paddingBottom: '8px' }}>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', justifyContent: 'space-between' }}>
                <strong>{t(ev.action_label)}</strong>
                <small>{new Date(ev.timestamp).toLocaleString()}</small>
              </div>
              <div style={{ fontSize: '0.9em', opacity: 0.85 }}>
                <span>{t('By')}: {ev.actor_name || t('System')}{ev.actor_is_admin ? ` (${t('Admin')})` : ''}</span>
                {ev.reason && <span> · {t('Reason')}: {ev.reason}</span>}
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
