"use client";

import {forwardRef, useEffect, useImperativeHandle, useMemo, useState} from 'react';
import {IconSearch} from '@tabler/icons-react';
import {Button} from '@/components/ui/button';
import {adminConfirm} from '@/features/shared/admin-confirm';
import {useToast} from '@/features/shared/toast';
import {State} from '@/features/shared/ui';
import {api, json} from '@/lib/api/client';
import {useApi} from '@/lib/api/use-api';
import {useLocale} from '@/lib/locale';
import {Badge, type CategoryTree, errorText, type Selection, type TreeMain} from './shared';

export type CategoryPickerHandle = {save: () => Promise<boolean>; dirty: boolean};

/**
 * Hierarchical multi-select of Material Master categories for one supplier.
 * Selecting a main category selects all its subcategories; a discipline selects all its mains.
 * Previously saved capabilities are restored; saving is one request for all changes.
 */
export const CategoryPicker = forwardRef<CategoryPickerHandle, {supplierId: string; onSaved?: () => void; hideSaveButton?: boolean}>(
  function CategoryPicker({supplierId, onSaved, hideSaveButton}, ref) {
    const {t, arabic} = useLocale();
    const toast = useToast();
    const tree = useApi<CategoryTree>('organizations/admin/supplier-catalog/category-tree', {staleTimeMs: 300000});
    const saved = useApi<Selection>(`organizations/admin/suppliers/${supplierId}/capability-selection`);
    const [selected, setSelected] = useState<Set<string>>(new Set());
    const [initial, setInitial] = useState<Set<string>>(new Set());
    const [query, setQuery] = useState('');
    const [open, setOpen] = useState<Set<string>>(new Set());
    const [onlySelected, setOnlySelected] = useState(false);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');

    useEffect(() => {
      if (!saved.data) return;
      const ids = new Set(saved.data.category_ids);
      setSelected(ids); setInitial(new Set(ids));
    }, [saved.data]);

    const needle = query.trim().toLocaleLowerCase();
    const label = (en: string, ar?: string) => (arabic && ar ? ar : en);
    const subIds = (main: TreeMain) => main.subcategories.length ? main.subcategories.map(s => s.id) : [main.id];
    const dirty = useMemo(() => selected.size !== initial.size || [...selected].some(id => !initial.has(id)), [selected, initial]);
    const removed = useMemo(() => [...initial].filter(id => !selected.has(id)), [selected, initial]);

    const disciplines = useMemo(() => (tree.data?.disciplines || []).map(discipline => {
      const mains = discipline.main_categories.map(main => {
        const mainHit = !needle || [main.name_en, main.full_name, main.name_ar].some(v => v.toLocaleLowerCase().includes(needle))
          || discipline.name.toLocaleLowerCase().includes(needle);
        const subs = main.subcategories.filter(sub => (mainHit || [sub.name_en, sub.name_ar].some(v => v.toLocaleLowerCase().includes(needle)))
          && (!onlySelected || selected.has(sub.id)));
        const showMain = mainHit || subs.length > 0;
        const ownSelected = selected.has(main.id);
        if (onlySelected && !subs.length && !ownSelected) return null;
        return showMain ? {...main, visibleSubs: subs} : null;
      }).filter((m): m is TreeMain & {visibleSubs: TreeMain['subcategories']} => Boolean(m));
      return {...discipline, mains};
    }).filter(d => d.mains.length), [tree.data, needle, onlySelected, selected]);

    const counts = useMemo(() => {
      const mains = new Set<string>(), names = new Set<string>();
      for (const discipline of tree.data?.disciplines || []) for (const main of discipline.main_categories) {
        if (selected.has(main.id) || main.subcategories.some(s => selected.has(s.id))) { mains.add(main.id); names.add(discipline.name); }
      }
      return {categories: selected.size, mains: mains.size, disciplines: names.size};
    }, [tree.data, selected]);

    function toggle(ids: string[], on: boolean) {
      setSelected(current => {
        const next = new Set(current);
        for (const id of ids) { if (on) next.add(id); else next.delete(id); }
        return next;
      });
    }
    function toggleOpen(key: string) {
      setOpen(current => { const next = new Set(current); if (next.has(key)) next.delete(key); else next.add(key); return next; });
    }

    async function save(): Promise<boolean> {
      if (!dirty) return true;
      if (removed.length && !(await adminConfirm(`${removed.length} ${t('categories will be removed from this supplier. Categories that already have products are kept.')}`))) return false;
      setBusy(true); setError('');
      try {
        const result = await api<{added: number; removed: number; kept_with_products: string[]} & Selection>(
          `organizations/admin/suppliers/${supplierId}/capability-selection`,
          {method: 'PUT', body: json({category_ids: [...selected], remove_unselected: removed.length > 0})});
        const ids = new Set(result.category_ids);
        setSelected(ids); setInitial(new Set(ids));
        toast.success(t('Capabilities saved'), `${result.added} ${t('added')} · ${result.removed} ${t('removed')}${result.kept_with_products.length ? ` · ${result.kept_with_products.length} ${t('kept because they have products')}` : ''}`);
        saved.reload(); onSaved?.();
        window.dispatchEvent(new Event('procura:data-changed'));
        return true;
      } catch (e) { setError(errorText(e, t('Could not save capabilities'))); return false; }
      finally { setBusy(false); }
    }
    useImperativeHandle(ref, () => ({save, dirty}));

    function check(ids: string[], labelText: string, count?: number) {
      const on = ids.filter(id => selected.has(id)).length;
      return <input type="checkbox" aria-label={labelText} checked={on > 0 && on === ids.length}
        ref={el => { if (el) el.indeterminate = on > 0 && on < ids.length; }}
        onChange={async e => {
          const checked = e.currentTarget.checked;
          if (checked && (count ?? ids.length) > 60 && !(await adminConfirm(`${t('Select')} ${count ?? ids.length} ${t('categories?')}`))) return;
          toggle(ids, checked);
        }}/>;
    }

    return <div className="sc-picker">
      <div className="sd-toolbar">
        <label className="sd-search"><IconSearch size={16} aria-hidden/><input value={query} onChange={e => setQuery(e.target.value)} placeholder={t('Search disciplines, main categories or subcategories')} aria-label={t('Search categories')}/></label>
        <label className="sc-inline-check"><input type="checkbox" checked={onlySelected} onChange={e => setOnlySelected(e.target.checked)}/>{t('Show selected only')}</label>
      </div>
      <p className="sc-counts" aria-live="polite">
        <Badge tone="info">{counts.disciplines} {t('disciplines')}</Badge>
        <Badge tone="info">{counts.mains} {t('main categories')}</Badge>
        <Badge tone="info">{counts.categories} {t('subcategories selected')}</Badge>
        {dirty && <Badge tone="warning">{t('Unsaved changes')}</Badge>}
      </p>
      <State loading={(tree.loading && !tree.data) || (saved.loading && !saved.data)} error={tree.error || saved.error} retry={() => { tree.reload(); saved.reload(); }}/>
      <div className="sc-tree" role="tree" aria-label={t('Material Master categories')}>
        {disciplines.map(discipline => {
          const ids = discipline.mains.flatMap(subIds);
          const dKey = `d:${discipline.name}`;
          const expanded = Boolean(needle) || open.has(dKey);
          const chosen = ids.filter(id => selected.has(id)).length;
          return <div className="sc-node sc-discipline" key={discipline.name} role="treeitem" aria-expanded={expanded}>
            <div className="sc-row">
              <button type="button" className="sc-toggle" aria-label={expanded ? t('Collapse') : t('Expand')} onClick={() => toggleOpen(dKey)} data-open={expanded}/>
              {check(ids, `${t('Select all in')} ${t(discipline.name)}`, ids.length)}
              <button type="button" className="sc-name" onClick={() => toggleOpen(dKey)}>{t(discipline.name)}</button>
              <small>{discipline.mains.length} {t('main categories')}{chosen ? ` · ${chosen} ${t('selected')}` : ''}</small>
            </div>
            {expanded && <div role="group">{discipline.mains.map(main => {
              const mKey = `m:${discipline.name}:${main.id}`;
              const mainOpen = Boolean(needle) || open.has(mKey);
              const leafIds = subIds(main);
              const picked = leafIds.filter(id => selected.has(id)).length;
              const products = saved.data?.product_counts || {};
              return <div className="sc-node sc-main" key={main.id} role="treeitem" aria-expanded={main.subcategories.length ? mainOpen : undefined}>
                <div className="sc-row">
                  {main.subcategories.length ? <button type="button" className="sc-toggle" aria-label={mainOpen ? t('Collapse') : t('Expand')} onClick={() => toggleOpen(mKey)} data-open={mainOpen}/> : <span className="sc-toggle-spacer"/>}
                  {check(leafIds, main.subcategories.length ? `${t('Select all subcategories in')} ${main.name_en}` : main.name_en)}
                  <button type="button" className="sc-name" onClick={() => main.subcategories.length ? toggleOpen(mKey) : toggle([main.id], !selected.has(main.id))}>{label(main.name_en, main.name_ar)}</button>
                  <small>{main.subcategories.length ? `${picked}/${main.subcategories.length} ${t('subcategories')}` : `${main.material_count} ${t('products')}`}</small>
                </div>
                {mainOpen && <div role="group" className="sc-subs">
                  {main.subcategories.length > 0 && selected.has(main.id) && <label className="sc-leaf sc-legacy">
                    <input type="checkbox" checked onChange={() => toggle([main.id], false)}/>
                    <span>{t('Whole main category (existing capability)')}</span>
                  </label>}
                  {main.visibleSubs.map(sub => <label className="sc-leaf" key={sub.id} role="treeitem" aria-selected={selected.has(sub.id)}>
                    <input type="checkbox" checked={selected.has(sub.id)} onChange={e => toggle([sub.id], e.target.checked)}/>
                    <span>{label(sub.name_en, sub.name_ar)}</span>
                    <small>{sub.material_count} {t('products')}{products[sub.id] ? ` · ${products[sub.id]} ${t('supplied')}` : ''}</small>
                  </label>)}
                </div>}
              </div>;
            })}</div>}
          </div>;
        })}
        {tree.data && !disciplines.length && <p className="sd-muted">{t('No categories match this search')}</p>}
      </div>
      {error && <p className="notice warn" role="alert">{error}</p>}
      {!hideSaveButton && <div className="sc-actions">
        <Button type="button" variant="outline" disabled={busy || !dirty} onClick={() => setSelected(new Set(initial))}>{t('Reset')}</Button>
        <Button type="button" disabled={busy || !dirty} onClick={() => void save()}>{busy ? t('Saving...') : t('Save capabilities')}</Button>
      </div>}
    </div>;
  });
