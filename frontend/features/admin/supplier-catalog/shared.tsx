"use client";

import type {ReactNode} from 'react';
import {IconChevronLeft, IconChevronRight} from '@tabler/icons-react';
import {Button} from '@/components/ui/button';
import {apiUrl} from '@/lib/api/client';
import {useLocale} from '@/lib/locale';

/* ------------------------------------------------------------------ API shapes */

export type TreeSub = {id: string; name_en: string; name_ar: string; material_count: number};
export type TreeMain = {id: string; name_en: string; full_name: string; name_ar: string; subcategories: TreeSub[]; material_count: number};
export type TreeDiscipline = {name: string; main_categories: TreeMain[]; main_category_count: number; subcategory_count: number};
export type CategoryTree = {disciplines: TreeDiscipline[]};
export type Selection = {category_ids: string[]; statuses: Record<string, string>; product_counts: Record<string, number>};

export type ProductRow = {
  id: string; kind: 'product' | 'capability_link'; material_id: string; category_id: string;
  discipline: string | null; main_category_id: string | null; main_category: string | null; main_category_ar?: string | null;
  subcategory_id: string | null; subcategory: string | null; subcategory_ar?: string | null;
  description: string; description_ar?: string | null; brand_id: string | null; brand: string | null; model: string | null;
  unit: string | null; specification: string | null; keywords: string | null; status: string; source: string;
  contacts: {id: string; name: string}[];
};
export type ProductPage = {
  total: number; limit: number; offset: number; items: ProductRow[];
  facets: {disciplines: string[]; categories: {id: string; discipline: string | null; main_category: string | null; subcategory: string | null}[]; brands: {id: string; name: string}[]};
};
export type Candidate = {id: string; name: string; unit?: string; similarity?: number};
export type Classification = {
  status: 'existing' | 'new' | 'already_assigned' | 'possible_duplicate' | 'invalid'; message: string;
  category_id: string | null; main_category_id: string | null; subcategory_id: string | null; discipline: string | null;
  material_id: string | null; material_name: string | null; candidates: Candidate[];
  brand_id: string | null; brand_name: string | null; new_brand: boolean; brand_suggestions: string[];
};
export type Brand = {id: string; name: string; aliases?: string[]};
export type Partner = {
  id: string; brand_id: string; brand: string; aliases: string[]; relationship_type: string; authorization_status: 'unconfirmed' | 'confirmed';
  notes: string | null; source: string; category_ids: string[]; categories: string[]; product_count: number;
};

/** Leaf categories (subcategories, or main categories without subcategories) keyed by id. */
export type LeafOption = {id: string; discipline: string; main: string; mainId: string; sub: string | null; label: string};

export function leafOptions(tree: CategoryTree | undefined, only?: Set<string>): LeafOption[] {
  const seen = new Map<string, LeafOption>();
  for (const discipline of tree?.disciplines || []) {
    for (const main of discipline.main_categories) {
      const leaves = main.subcategories.length ? main.subcategories.map(sub => ({id: sub.id, sub: sub.name_en})) : [{id: main.id, sub: null}];
      for (const leaf of leaves) {
        if (only && !only.has(leaf.id) && !(leaf.sub && only.has(main.id))) continue;
        if (!seen.has(leaf.id)) seen.set(leaf.id, {id: leaf.id, discipline: discipline.name, main: main.name_en, mainId: main.id, sub: leaf.sub,
          label: leaf.sub ? `${main.name_en} / ${leaf.sub}` : main.name_en});
      }
    }
  }
  return [...seen.values()].sort((a, b) => a.label.localeCompare(b.label));
}

/* ------------------------------------------------------------------ small UI helpers */

export type Tone = 'neutral' | 'success' | 'warning' | 'danger' | 'info';
export function Badge({tone = 'neutral', children}: {tone?: Tone; children: ReactNode}) {
  return <span className={`sd-badge sd-badge-${tone}`}>{children}</span>;
}
export function Empty({title, hint}: {title: string; hint?: string}) {
  return <div className="sd-empty"><strong>{title}</strong>{hint && <p>{hint}</p>}</div>;
}
export function humanize(value: string) {
  return value.replaceAll('_', ' ').replace(/^./, c => c.toUpperCase());
}
export function errorText(error: unknown, fallback: string) {
  return error instanceof Error && error.message ? error.message : fallback;
}
export const CLASSIFICATION_TONE: Record<string, Tone> = {
  existing: 'info', new: 'success', already_assigned: 'neutral', possible_duplicate: 'warning', invalid: 'danger',
  linked: 'success', created: 'success', skipped: 'neutral', failed: 'danger', applied_already_assigned: 'neutral',
  active: 'success', inactive: 'neutral', material_archived: 'danger',
};
export const CLASSIFICATION_LABEL: Record<string, string> = {
  existing: 'Existing product', new: 'New product', already_assigned: 'Already exists', possible_duplicate: 'Possible duplicate',
  invalid: 'Needs review', linked: 'Linked', created: 'Created', skipped: 'Skipped', failed: 'Failed',
  applied_already_assigned: 'Already exists', active: 'Active', inactive: 'Inactive', material_archived: 'Archived in Material Master',
  pending: 'Pending',
};

export function Pager({total, offset, limit, onChange}: {total: number; offset: number; limit: number; onChange: (offset: number) => void}) {
  const {t, arabic} = useLocale();
  if (total <= limit) return null;
  const Prev = arabic ? IconChevronRight : IconChevronLeft, Next = arabic ? IconChevronLeft : IconChevronRight;
  return <div className="sd-pager">
    <span>{offset + 1}–{Math.min(offset + limit, total)} {t('of')} {total}</span>
    <Button type="button" variant="outline" size="sm" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))}><Prev size={15}/>{t('Previous')}</Button>
    <Button type="button" variant="outline" size="sm" disabled={offset + limit >= total} onClick={() => onChange(offset + limit)}>{t('Next')}<Next size={15}/></Button>
  </div>;
}

/** Authenticated file download (session cookie) without exposing a token in the URL. */
export async function downloadFile(path: string, filename: string) {
  const response = await fetch(apiUrl(path), {credentials: 'include', cache: 'no-store'});
  if (!response.ok) throw new Error('Download failed');
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement('a');
  link.href = url; link.download = filename; document.body.appendChild(link); link.click(); link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 2000);
}
