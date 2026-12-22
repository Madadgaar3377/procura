"use client";

import { useEffect, useState } from 'react';
import { IconDownload, IconFileSpreadsheet } from '@tabler/icons-react';
import { AdminModal, FormField, ModalBody, ModalFooter, ModalHeader } from '@/features/shared/admin-modal';
import { Button } from '@/components/ui/button';
import { apiUrl } from '@/lib/api/client';
import { useToast } from '@/features/shared/toast';
import type { Translate } from './matching-panels';

export type ExportScope = 'product' | 'potential' | 'total' | 'invitations';

type ExportColumn = {
  key: string;
  label: string;
  group: 'supplier' | 'contact' | 'matching';
  required?: boolean;
};

export const EXPORT_COLUMNS: ExportColumn[] = [
  { key: 'supplier_name', label: 'Supplier / Company Name', group: 'supplier', required: true },
  { key: 'supplier_id', label: 'Supplier ID', group: 'supplier' },
  { key: 'verification_status', label: 'Verification Status', group: 'supplier' },
  { key: 'country', label: 'Country', group: 'supplier' },
  { key: 'city', label: 'City', group: 'supplier' },
  { key: 'address', label: 'Full Business Address', group: 'supplier' },
  { key: 'website', label: 'Website', group: 'supplier' },
  { key: 'business_types', label: 'Trade / Business Type', group: 'supplier' },
  { key: 'disciplines', label: 'Main Disciplines', group: 'supplier' },
  { key: 'main_categories', label: 'Main Categories', group: 'supplier' },
  { key: 'subcategories', label: 'Subcategories', group: 'supplier' },
  { key: 'products_supplied', label: 'Products / Materials Supplied', group: 'supplier' },
  { key: 'contact_name', label: 'Contact Person Name', group: 'contact' },
  { key: 'business_email', label: 'Business Email', group: 'contact' },
  { key: 'additional_emails', label: 'Additional Business Emails', group: 'contact' },
  { key: 'business_phone', label: 'Business Phone', group: 'contact' },
  { key: 'additional_phones', label: 'Additional Business Phones', group: 'contact' },
  { key: 'contact_designation', label: 'Contact Designation', group: 'contact' },
  { key: 'rfq_reference', label: 'RFQ Reference', group: 'matching' },
  { key: 'rfq_title', label: 'RFQ Title', group: 'matching' },
  { key: 'matched_product', label: 'Matched Product / Material', group: 'matching' },
  { key: 'requested_description', label: 'Requested Product Description', group: 'matching' },
  { key: 'supplier_product_description', label: 'Supplier Matching Product Description', group: 'matching' },
  { key: 'match_type', label: 'Match Type', group: 'matching' },
  { key: 'match_status', label: 'Match Status', group: 'matching' },
  { key: 'location_coverage', label: 'Location Coverage', group: 'matching' },
  { key: 'invitation_status', label: 'Invitation Status', group: 'matching' },
  { key: 'quotation_status', label: 'Quotation Status', group: 'matching' },
];

export const DEFAULT_EXPORT_COLUMNS = EXPORT_COLUMNS.map((c) => c.key);

const SCOPE_LABELS: Record<ExportScope, string> = {
  product: 'Product Matches',
  potential: 'Potential Suppliers',
  total: 'Total Results',
  invitations: 'Invitations',
};

const GROUP_LABELS: Record<'supplier' | 'contact' | 'matching', string> = {
  supplier: 'Supplier Information',
  contact: 'Contact Information',
  matching: 'Matching Information',
};

function defaultFilename(reference: string): string {
  const date = new Date().toISOString().slice(0, 10);
  const safeRef = (reference || 'RFQ').replace(/[^A-Za-z0-9._-]+/g, '_');
  return `Procumaterial_RFQ_Suppliers_${safeRef}_${date}.xlsx`;
}

export function MatchingExportModal({
  open,
  rfqId,
  rfqReference,
  scope,
  supplierIds,
  onClose,
  tr,
  arabic,
}: {
  open: boolean;
  rfqId: string;
  rfqReference: string;
  scope: ExportScope;
  supplierIds: string[];
  onClose: () => void;
  tr: Translate;
  arabic: boolean;
}) {
  const toast = useToast();
  const [selectedCols, setSelectedCols] = useState<string[]>(DEFAULT_EXPORT_COLUMNS);
  const [filename, setFilename] = useState(() => defaultFilename(rfqReference));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (open) {
      setFilename(defaultFilename(rfqReference));
      setError('');
    }
  }, [open, rfqReference]);

  function toggleCol(key: string) {
    if (key === 'supplier_name') return;
    setSelectedCols((prev) => (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]));
  }

  async function handleExport(event: React.FormEvent) {
    event.preventDefault();
    if (busy || !supplierIds.length) return;
    setBusy(true);
    setError('');
    try {
      const response = await fetch(apiUrl(`matching/rfqs/${encodeURIComponent(rfqId)}/export-suppliers.xlsx`), {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          supplier_ids: supplierIds,
          scope,
          columns: selectedCols,
          filename: filename.trim() || undefined,
        }),
      });
      if (!response.ok) {
        let message = tr('Could not export selected suppliers.');
        try {
          const payload = await response.json();
          if (payload?.detail) message = typeof payload.detail === 'string' ? payload.detail : JSON.stringify(payload.detail);
        } catch {}
        throw new Error(message);
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      const outName = filename.trim().endsWith('.xlsx') ? filename.trim() : `${filename.trim() || defaultFilename(rfqReference)}.xlsx`;
      anchor.download = outName;
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);

      const exported = response.headers.get('X-Exported-Count') || String(supplierIds.length);
      const skipped = Number(response.headers.get('X-Skipped-Count') || '0');
      toast.success(
        tr('Excel export ready'),
        skipped > 0
          ? `${exported} ${tr('suppliers exported')} (${skipped} ${tr('unavailable skipped')})`
          : `${exported} ${tr('suppliers exported')}`,
      );
      onClose();
    } catch (cause) {
      const msg = cause instanceof Error ? cause.message : tr('Export failed');
      setError(msg);
      toast.error(tr('Export failed'), msg);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AdminModal open={open} size="lg" busy={busy} onRequestClose={() => !busy && onClose()}>
      <ModalHeader onClose={() => !busy && onClose()} disabled={busy}>
        <h2 style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
          <IconFileSpreadsheet size={20} aria-hidden="true" />
          {tr('Export Selected Suppliers to Excel')}
        </h2>
      </ModalHeader>
      <ModalBody>
        <form id="export-suppliers-form" onSubmit={handleExport} dir={arabic ? 'rtl' : 'ltr'} style={{ display: 'grid', gap: '16px' }}>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '12px', justifyContent: 'space-between', padding: '10px 12px', borderRadius: '8px', background: '#f8fafc', border: '1px solid #e2e8f0' }}>
            <span><strong>{tr('Export scope')}:</strong> {tr(SCOPE_LABELS[scope])}</span>
            <span><strong>{tr('Selected suppliers')}:</strong> {supplierIds.length}</span>
          </div>

          <FormField label={tr('Export filename')}>
            <input
              type="text"
              required
              maxLength={160}
              disabled={busy}
              value={filename}
              onChange={(e) => setFilename(e.target.value)}
            />
          </FormField>

          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center' }}>
            <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => setSelectedCols(DEFAULT_EXPORT_COLUMNS)}>
              {tr('Select all')}
            </Button>
            <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => setSelectedCols(['supplier_name'])}>
              {tr('Deselect all')}
            </Button>
            <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => setSelectedCols(DEFAULT_EXPORT_COLUMNS)}>
              {tr('Default recommended')}
            </Button>
            <small style={{ marginInlineStart: 'auto', color: '#64748b' }}>
              {selectedCols.length} / {EXPORT_COLUMNS.length} {tr('columns selected')}
            </small>
          </div>

          <div style={{ display: 'grid', gap: '14px', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))' }}>
            {(['supplier', 'contact', 'matching'] as const).map((group) => (
              <fieldset key={group} style={{ border: '1px solid #e2e8f0', borderRadius: '10px', padding: '12px', margin: 0 }}>
                <legend style={{ fontWeight: 700, fontSize: '13px', paddingInline: '6px' }}>{tr(GROUP_LABELS[group])}</legend>
                <div style={{ display: 'grid', gap: '6px' }}>
                  {EXPORT_COLUMNS.filter((c) => c.group === group).map((col) => (
                    <label key={col.key} style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '13px', cursor: col.required ? 'default' : 'pointer' }}>
                      <input
                        type="checkbox"
                        checked={selectedCols.includes(col.key)}
                        disabled={busy || col.required}
                        onChange={() => toggleCol(col.key)}
                      />
                      <span>{tr(col.label)}{col.required ? ` (${tr('Required')})` : ''}</span>
                    </label>
                  ))}
                </div>
              </fieldset>
            ))}
          </div>

          {!supplierIds.length && (
            <p className="notice warn" role="alert">{tr('Select at least one supplier before exporting.')}</p>
          )}
          {error && <p className="notice warn" role="alert">{error}</p>}
        </form>
      </ModalBody>
      <ModalFooter>
        <Button type="button" variant="outline" disabled={busy} onClick={onClose}>
          {tr('Cancel')}
        </Button>
        <Button type="submit" form="export-suppliers-form" disabled={busy || !supplierIds.length}>
          <IconDownload size={16} aria-hidden="true" />
          {busy ? tr('Generating Excel…') : tr('Export Excel (.xlsx)')}
        </Button>
      </ModalFooter>
    </AdminModal>
  );
}
