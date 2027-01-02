"use client";
import { useState } from 'react';
import Link from 'next/link';
import { Button } from '@/components/ui/button';
import { AdminModal, ModalBody, ModalFooter, ModalHeader } from '@/features/shared/admin-modal';
import { DataTable, Heading, State } from '@/features/shared/ui';
import { useApi } from '@/lib/api/use-api';
import { useServerList } from '@/features/shared/server-list';
import { useLocale } from '@/lib/locale';
import type { Schemas } from '@/lib/api/generated/schema';

function StatusBadge({ status, t }: { status?: string | null; t: (k: string) => string }) {
  const s = (status || 'unknown').toLowerCase();
  const label = s === 'success' ? 'Success' : s === 'failed' ? 'Failed' : s === 'pending' ? 'Pending' : 'Unknown';
  const cls = s === 'success' ? 'approved' : s === 'failed' ? 'rejected' : s === 'pending' ? 'pending' : '';
  return <span className={`dashboard-badge ${cls}`}>{t(label)}</span>;
}

function JsonBlock({ value }: { value: unknown }) {
  if (value === undefined || value === null) return null;
  return (
    <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontSize: '0.82rem', background: 'var(--surface-2, #f8fafc)', padding: '10px', borderRadius: '6px', margin: 0 }}>
      {typeof value === 'string' ? value : JSON.stringify(value, null, 2)}
    </pre>
  );
}

export function AuditLogPanel() {
  const { t, arabic } = useLocale();
  const q = useServerList<Schemas['AuditOut']>('admin/audit', 'Search audit log');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const detail = useApi<Schemas['AuditDetailOut']>(selectedId ? `admin/audit/${selectedId}` : null);
  const d = detail.data;

  const formatDate = (iso?: string | null) => {
    if (!iso) return '—';
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    return new Intl.DateTimeFormat(arabic ? 'ar-SA-u-ca-gregory' : 'en-GB', { dateStyle: 'medium', timeStyle: 'short' }).format(dt);
  };

  return (
    <>
      <Heading title={t('Audit log')} description={t('Review platform activity, execution outcomes, and linked records.')} />
      {q.controls}
      <State {...q} empty={!q.loading && !q.rows.length} retry={q.reload} />
      {q.rows.length > 0 && (
        <DataTable
          paginate={false}
          rows={q.rows as unknown as Record<string, unknown>[]}
          columns={['created_at', 'action_label', 'actor_name', 'org_name', 'entity_display_name', 'execution_status']}
          labels={{
            created_at: 'Date & time',
            action_label: 'Activity',
            actor_name: 'Performed by',
            org_name: 'Organization',
            entity_display_name: 'Affected entity',
            execution_status: 'Status',
          }}
          render={{
            action_label: (row) => {
              const r = row as unknown as Schemas['AuditOut'];
              return (
                <div>
                  <button type="button" className="page-link" style={{ background: 'none', border: 0, padding: 0, cursor: 'pointer', textAlign: 'start' }} onClick={() => setSelectedId(r.id)}>
                    <strong>{t(r.action_label || r.action)}</strong>
                  </button>
                  <div style={{ fontSize: '0.78rem', opacity: 0.7 }}>{r.action}</div>
                </div>
              );
            },
            actor_name: (row) => {
              const r = row as unknown as Schemas['AuditOut'];
              return <span>{r.actor_name || (r.actor_user_id ? `${r.actor_user_id.slice(0, 8)}…` : t('System'))}</span>;
            },
            org_name: (row) => {
              const r = row as unknown as Schemas['AuditOut'];
              return <span>{r.org_name || (r.org_id ? `${r.org_id.slice(0, 8)}…` : '—')}</span>;
            },
            entity_display_name: (row) => {
              const r = row as unknown as Schemas['AuditOut'];
              if (!r.entity_id) return <span>—</span>;
              if (r.entity_available && r.entity_route) {
                return (
                  <Link className="page-link" href={r.entity_route}>
                    {r.entity_display_name || r.entity_id}
                  </Link>
                );
              }
              return (
                <span title={r.entity_id}>
                  {r.entity_display_name || t('Unavailable / legacy record')}
                </span>
              );
            },
            execution_status: (row) => {
              const r = row as unknown as Schemas['AuditOut'];
              return <StatusBadge status={r.execution_status} t={t} />;
            },
          }}
          action={(row) => {
            const r = row as unknown as Schemas['AuditOut'];
            return (
              <Button type="button" variant="outline" size="sm" onClick={() => setSelectedId(r.id)}>
                {t('View Details')}
              </Button>
            );
          }}
        />
      )}

      {selectedId && (
        <AdminModal open size="lg" onRequestClose={() => setSelectedId(null)}>
          <ModalHeader onClose={() => setSelectedId(null)}>
            <h2>{d ? t(d.action_label || d.action) : t('Activity details')}</h2>
          </ModalHeader>
          <ModalBody>
            <div dir={arabic ? 'rtl' : 'ltr'} className="live-form" style={{ display: 'grid', gap: '16px' }}>
              <State loading={detail.loading} error={detail.error} retry={detail.reload} />
              {d && (
                <>
                  <section className="panel" style={{ padding: '14px' }}>
                    <h3 style={{ marginTop: 0 }}>{t('Overview')}</h3>
                    <dl style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '10px', margin: 0 }}>
                      <div><dt><strong>{t('Activity ID')}</strong></dt><dd style={{ margin: 0, wordBreak: 'break-all' }}>{d.id}</dd></div>
                      <div><dt><strong>{t('Action type')}</strong></dt><dd style={{ margin: 0 }}>{d.action}</dd></div>
                      <div><dt><strong>{t('Date & time')}</strong></dt><dd style={{ margin: 0 }}>{formatDate(d.created_at)}</dd></div>
                      <div><dt><strong>{t('Execution status')}</strong></dt><dd style={{ margin: 0 }}><StatusBadge status={d.execution_status} t={t} /></dd></div>
                      <div><dt><strong>{t('Performed by')}</strong></dt><dd style={{ margin: 0 }}>{d.actor_name || d.actor_user_id || t('System')}</dd></div>
                      <div><dt><strong>{t('Organization')}</strong></dt><dd style={{ margin: 0 }}>{d.org_name || d.org_id || '—'}</dd></div>
                      <div><dt><strong>{t('Entity type')}</strong></dt><dd style={{ margin: 0 }}>{d.entity_type || '—'}</dd></div>
                      <div>
                        <dt><strong>{t('Affected entity')}</strong></dt>
                        <dd style={{ margin: 0 }}>
                          {d.entity_available && d.entity_route ? (
                            <Link className="page-link" href={d.entity_route} onClick={() => setSelectedId(null)}>
                              {d.entity_display_name || d.entity_id}
                            </Link>
                          ) : (
                            <span>{d.entity_display_name || (d.entity_id ? `${t('Unavailable / legacy record')} (${d.entity_id})` : '—')}</span>
                          )}
                        </dd>
                      </div>
                    </dl>
                  </section>

                  {d.error_details?.has_error && (
                    <section className="panel" style={{ padding: '14px', borderColor: 'var(--danger, #dc2626)' }}>
                      <h3 style={{ marginTop: 0 }}>{t('Error details')}</h3>
                      {d.error_details.error_type && <p><strong>{t('Error type')}:</strong> {d.error_details.error_type}</p>}
                      {d.error_details.error_message && <p><strong>{t('Error message')}:</strong> {d.error_details.error_message}</p>}
                      {d.error_details.failure_reason && <p><strong>{t('Failure reason')}:</strong> {d.error_details.failure_reason}</p>}
                      {d.error_details.validation_errors != null && <JsonBlock value={d.error_details.validation_errors} />}
                      {d.error_details.service_errors != null && <JsonBlock value={d.error_details.service_errors} />}
                    </section>
                  )}

                  <section className="panel" style={{ padding: '14px' }}>
                    <h3 style={{ marginTop: 0 }}>{t('Request details')}</h3>
                    {!d.request_details?.recorded ? (
                      <p className="sd-muted">{t('Request details were not recorded for this activity.')}</p>
                    ) : (
                      <div style={{ display: 'grid', gap: '8px' }}>
                        {d.request_details.http_method && <p style={{ margin: 0 }}><strong>{t('HTTP method')}:</strong> {d.request_details.http_method}</p>}
                        {d.request_details.request_path && <p style={{ margin: 0 }}><strong>{t('Endpoint')}:</strong> {d.request_details.request_path}</p>}
                        {d.request_details.request_id && <p style={{ margin: 0 }}><strong>{t('Request ID')}:</strong> {d.request_details.request_id}</p>}
                        {d.request_details.request_params != null && <JsonBlock value={d.request_details.request_params} />}
                        {d.request_details.request_body != null && <JsonBlock value={d.request_details.request_body} />}
                      </div>
                    )}
                    {d.request_details?.related_record_ids && Object.keys(d.request_details.related_record_ids).length > 0 && (
                      <div style={{ marginTop: '8px' }}>
                        <strong>{t('Related record IDs')}:</strong>
                        <JsonBlock value={d.request_details.related_record_ids} />
                      </div>
                    )}
                  </section>

                  <section className="panel" style={{ padding: '14px' }}>
                    <h3 style={{ marginTop: 0 }}>{t('Response details')}</h3>
                    {!d.response_details?.recorded ? (
                      <p className="sd-muted">{t('Response details were not recorded for this activity.')}</p>
                    ) : (
                      <div style={{ display: 'grid', gap: '8px' }}>
                        <p style={{ margin: 0 }}><strong>{t('Execution status')}:</strong> <StatusBadge status={d.response_details.execution_status} t={t} /></p>
                        {d.response_details.http_status != null && <p style={{ margin: 0 }}><strong>{t('HTTP status')}:</strong> {d.response_details.http_status}</p>}
                        {d.response_details.duration_ms != null && <p style={{ margin: 0 }}><strong>{t('Duration')}:</strong> {d.response_details.duration_ms} ms</p>}
                        {d.response_details.response_message && <p style={{ margin: 0 }}><strong>{t('Response message')}:</strong> {d.response_details.response_message}</p>}
                        {d.response_details.response_body != null && <JsonBlock value={d.response_details.response_body} />}
                      </div>
                    )}
                  </section>

                  {(d.changes?.previous_values != null ||
                    d.changes?.updated_values != null ||
                    d.changes?.merge_info != null ||
                    d.changes?.legacy_group_info != null ||
                    (d.changes?.related_entities?.length ?? 0) > 0) && (
                    <section className="panel" style={{ padding: '14px' }}>
                      <h3 style={{ marginTop: 0 }}>{t('Changes & related records')}</h3>
                      {d.changes?.related_entities && d.changes.related_entities.length > 0 && (
                        <ul style={{ marginTop: 0 }}>
                          {d.changes.related_entities.map((ent) => (
                            <li key={`${ent.type}:${ent.id}`}>
                              {ent.route ? (
                                <Link className="page-link" href={ent.route} onClick={() => setSelectedId(null)}>
                                  {ent.name}
                                </Link>
                              ) : (
                                <span>{ent.name}</span>
                              )}
                            </li>
                          ))}
                        </ul>
                      )}
                      {d.changes?.legacy_group_info != null && (
                        <div style={{ marginBottom: '10px' }}>
                          <p className="notice">{t('Legacy group-save events store the leaf category ID and created/reused counts rather than a dedicated group ID.')}</p>
                          <JsonBlock value={d.changes.legacy_group_info} />
                        </div>
                      )}
                      {d.changes?.merge_info != null && (
                        <div style={{ marginBottom: '10px' }}>
                          <strong>{t('Merge details')}:</strong>
                          <JsonBlock value={d.changes.merge_info} />
                        </div>
                      )}
                      {d.changes?.previous_values != null && (
                        <div style={{ marginBottom: '10px' }}>
                          <strong>{t('Previous values')}:</strong>
                          <JsonBlock value={d.changes.previous_values} />
                        </div>
                      )}
                      {d.changes?.updated_values != null && (
                        <div>
                          <strong>{t('Updated values')}:</strong>
                          <JsonBlock value={d.changes.updated_values} />
                        </div>
                      )}
                    </section>
                  )}

                  <details className="panel" style={{ padding: '12px' }}>
                    <summary style={{ cursor: 'pointer', fontWeight: 600 }}>{t('Technical metadata (JSON)')}</summary>
                    <div style={{ marginTop: '8px' }}>
                      <JsonBlock value={d.metadata_json} />
                    </div>
                  </details>
                </>
              )}
            </div>
          </ModalBody>
          <ModalFooter>
            <Button type="button" variant="outline" onClick={() => setSelectedId(null)}>
              {t('Close')}
            </Button>
          </ModalFooter>
        </AdminModal>
      )}
    </>
  );
}
