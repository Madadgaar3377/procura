/**
 * RFQ material columns shared by the Excel template preview, the import preview and
 * Paste Multiple Rows. Mirrors backend/app/modules/rfqs/material_columns.py so a row
 * copied from the downloaded template (or an RFQ export) keeps Description and
 * Specification as two independent values.
 */
export type ColumnKey = 'main_category' | 'subcategory' | 'description' | 'specifications' | 'unit' | 'quantity' | 'discipline' | 'required_brand' | 'model';

export const RFQ_MATERIAL_COLUMNS: { key: ColumnKey; en: string; ar: string; required: boolean }[] = [
  { key: 'main_category', en: 'Main Category', ar: 'الفئة الرئيسية', required: false },
  { key: 'subcategory', en: 'Subcategory', ar: 'الفئة الفرعية', required: false },
  { key: 'description', en: 'Description', ar: 'الوصف', required: true },
  { key: 'specifications', en: 'Specification', ar: 'المواصفات', required: false },
  { key: 'unit', en: 'Unit', ar: 'الوحدة', required: true },
  { key: 'quantity', en: 'Quantity', ar: 'الكمية', required: true },
  { key: 'discipline', en: 'Discipline', ar: 'التخصص', required: false },
  { key: 'required_brand', en: 'Required Brand', ar: 'العلامة التجارية المطلوبة', required: false },
];
export const STANDARD_COLUMNS = RFQ_MATERIAL_COLUMNS.slice(0, 6);
export const TEMPLATE_EXAMPLE = ['Plumbing', 'Pipes', 'Ductile Iron Pipe', 'DN600, PN16', 'MTR', '474'];

const norm = (value: string) => value.normalize('NFKC').toLocaleLowerCase().replace(/[^\p{L}\p{N}\s/-]/gu, '').replace(/\s+/g, ' ').trim();

const LEGACY_COMBINED = ['description / specification', 'description/specification', 'description / pacification', 'description/pacification', 'الوصف / المواصفات'];
const ALIASES: Record<ColumnKey, string[]> = {
  main_category: ['main category', 'category', 'main', 'level 1', 'division', 'الفئة الرئيسية', 'الفئة'],
  subcategory: ['subcategory', 'sub category', 'sub-category', 'level 2', 'group', 'الفئة الفرعية'],
  description: [...LEGACY_COMBINED, 'description', 'item description', 'material description', 'material name', 'name', 'item name', 'material', 'item', 'الوصف', 'وصف المادة'],
  specifications: ['specification', 'specifications', 'technical specification', 'technical specifications', 'technical description', 'specs', 'spec', 'technical requirements', 'المواصفات', 'المواصفات الفنية'],
  unit: ['unit', 'uom', 'unit of measure', 'unit of measurement', 'الوحدة', 'وحدة'],
  quantity: ['quantity', 'qty', 'الكمية', 'كمية'],
  discipline: ['discipline', 'trade', 'material discipline', 'التخصص'],
  required_brand: ['required brand', 'brand', 'preferred brand', 'brand requirement', 'make', 'العلامة التجارية', 'العلامة التجارية المطلوبة'],
  model: ['model', 'model no', 'model number', 'required model', 'الطراز'],
};
const DISCIPLINES: Record<string, string> = { civil: 'Civil', electrical: 'Electrical', mechanical: 'Mechanical', 'مدني': 'Civil', 'كهربائي': 'Electrical', 'ميكانيكي': 'Mechanical' };

/** Same approved equivalence groups as backend material_matching.UNIT_EQUIVALENTS. */
const UNIT_EQUIVALENTS: string[][] = [
  ['NO.', 'NR', 'NO', 'NOS', 'PCS', 'PC', 'EA', 'EACH', 'UNIT', 'PIECE', 'PIECES', 'عدد', 'قطعة'],
  ['M', 'MTR', 'LM', 'METRE', 'METER', 'م', 'متر'],
  ['M2', 'SQM', 'M²'],
  ['M3', 'CBM', 'CUM', 'M³'],
  ['KG', 'KGS'],
  ['SET'],
];
const unitCode = (value: string) => value.normalize('NFKC').trim().toUpperCase().replace(/\s+/g, '').replace('²', '2').replace('³', '3');

/** Map a pasted unit to exactly one approved code; never guesses between several. */
export function resolveUnit(raw: string, approved: string[]): { code: string; issue?: string } {
  const text = raw.trim();
  if (!text) return { code: '', issue: 'Unit is required' };
  const codes = new Map(approved.map(code => [unitCode(code), code]));
  const literal = codes.get(unitCode(text));
  if (literal) return { code: literal };
  const group = UNIT_EQUIVALENTS.find(members => members.some(member => unitCode(member) === unitCode(text)));
  const options = [...new Set((group || []).map(member => codes.get(unitCode(member))).filter((code): code is string => !!code))];
  if (options.length === 1) return { code: options[0] };
  if (options.length > 1) return { code: text, issue: `Unit "${text}" matches more than one approved unit (${options.join(', ')}); choose one` };
  return { code: text, issue: `Unknown unit "${text}"; choose an approved measurement unit` };
}

/** A positive quantity with at most 3 decimals, as a plain string; Arabic digits and 1,234.5 accepted. */
export function parseQuantity(raw: string): string | null {
  let text = raw.trim().replace(/[٠-٩]/g, d => String(d.charCodeAt(0) - 0x660)).replace(/[۰-۹]/g, d => String(d.charCodeAt(0) - 0x6f0)).replace('٫', '.').replace(/[٬\s]/g, '');
  if (text.includes(',')) text = text.includes('.') ? text.replace(/,/g, '') : text.replace(',', '.');
  if (!/^\d+(\.\d+)?$/.test(text)) return null;
  const [whole, fraction = ''] = text.split('.');
  const trimmed = fraction.replace(/0+$/, '');
  if (trimmed.length > 3) return null;
  const value = `${whole.replace(/^0+(?=\d)/, '')}${trimmed ? '.' + trimmed : ''}`;
  return Number(value) > 0 ? value : null;
}

/** Tab-separated clipboard text from Excel or Google Sheets, honouring quoted multiline cells. */
export function splitClipboard(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [], cell = '', quoted = false, start = true;
  const source = text.replace(/\r\n?/g, '\n');
  for (let i = 0; i < source.length; i++) {
    const char = source[i];
    if (quoted) {
      if (char === '"' && source[i + 1] === '"') { cell += '"'; i++; }
      else if (char === '"' && (source[i + 1] === '\t' || source[i + 1] === '\n' || i + 1 === source.length)) quoted = false;
      else cell += char;
      continue;
    }
    if (char === '"' && start) { quoted = true; start = false; continue; }
    if (char === '\t') { row.push(cell); cell = ''; start = true; continue; }
    if (char === '\n') { row.push(cell); rows.push(row); row = []; cell = ''; start = true; continue; }
    cell += char; start = false;
  }
  if (cell || row.length) { row.push(cell); rows.push(row); }
  return rows.map(cells => cells.map(value => value.trim()));
}

function headerKey(value: string): ColumnKey | null {
  const key = norm(value);
  for (const [field, aliases] of Object.entries(ALIASES) as [ColumnKey, string[]][]) if (aliases.some(alias => norm(alias) === key)) return field;
  return null;
}

/** Column positions from a header row, or from the template's column order by width. */
export function detectColumns(first: string[]): { map: Partial<Record<ColumnKey, number>>; header: boolean; legacy: boolean } {
  const map: Partial<Record<ColumnKey, number>> = {};
  first.forEach((value, index) => { const key = headerKey(value); if (key && map[key] === undefined) map[key] = index; });
  if (map.description !== undefined && (map.unit !== undefined || map.quantity !== undefined)) {
    return { map, header: true, legacy: map.specifications === undefined && LEGACY_COMBINED.map(norm).includes(norm(first[map.description])) };
  }
  const width = first.length;
  const order: ColumnKey[] = width >= 6 ? ['main_category', 'subcategory', 'description', 'specifications', 'unit', 'quantity', 'discipline', 'required_brand']
    : width === 5 ? ['main_category', 'subcategory', 'description', 'unit', 'quantity'] // previous 5-column template
      : width === 4 ? ['description', 'specifications', 'unit', 'quantity']
        : ['description', 'unit', 'quantity'];
  order.forEach((key, index) => { map[key] = index; });
  return { map: Object.fromEntries(Object.entries(map).filter(([, index]) => (index as number) < Math.max(width, 3))), header: false, legacy: width === 5 };
}

export type CategoryRef = { id: string; parent_id?: string | null; name_en: string; name_ar?: string | null };
export type PastedRow = {
  line: number; main_category: string; subcategory: string; description: string; specifications: string;
  unit: string; unit_original: string; quantity: string; discipline: string; required_brand: string;
  main_category_id: string | null; subcategory_id: string | null; issues: string[]; warnings: string[];
};

export function parsePastedRows(text: string, context: { categories: CategoryRef[]; units: string[]; defaultMain?: string | null; defaultSub?: string | null }) {
  const table = splitClipboard(text).filter(cells => cells.some(Boolean));
  if (!table.length) return { rows: [] as PastedRow[], header: false, legacy: false };
  const detected = detectColumns(table[0]);
  const { map } = detected;
  const roots = context.categories.filter(c => !c.parent_id);
  const named = (list: CategoryRef[], value: string) => list.filter(c => norm(c.name_en) === norm(value) || (!!c.name_ar && norm(c.name_ar) === norm(value)));
  const rows: PastedRow[] = [];
  let mainLabel = '', subLabel = '';
  table.slice(detected.header ? 1 : 0).forEach((cells, index) => {
    const get = (key: ColumnKey) => (map[key] === undefined ? '' : cells[map[key]!] || '').trim();
    const line = index + (detected.header ? 2 : 1);
    const description = get('description'), unitText = get('unit'), quantityText = get('quantity');
    let specifications = get('specifications');
    if (headerKey(description) === 'description' && (headerKey(unitText) === 'unit' || headerKey(quantityText) === 'quantity')) return; // repeated header
    const main = get('main_category'), sub = get('subcategory');
    if (!unitText && !quantityText && !specifications && (description || main || sub) && cells.filter(Boolean).length === 1) {
      // Section heading: keep it as the label for following rows.
      if (main) { mainLabel = main; subLabel = sub; } else subLabel = sub || description;
      return;
    }
    if (main && norm(main) !== norm(mainLabel)) { mainLabel = main; subLabel = ''; }
    if (sub) subLabel = sub;
    const issues: string[] = [], warnings: string[] = [];
    const model = get('model');
    if (model) specifications = [specifications, `Model: ${model}`].filter(Boolean).join('\n');
    let mainId: string | null = null, subId: string | null = null;
    if (mainLabel) {
      const found = named(roots, mainLabel);
      if (found.length === 1) mainId = found[0].id; else issues.push(`Unknown main category "${mainLabel}"`);
    }
    if (subLabel) {
      const found = named(context.categories.filter(c => c.parent_id && (!mainId || c.parent_id === mainId)), subLabel);
      if (found.length === 1) { subId = found[0].id; mainId = mainId || found[0].parent_id || null; } else issues.push(`Unknown subcategory "${subLabel}"`);
    }
    if (!mainLabel && !subLabel) { mainId = context.defaultMain || null; subId = context.defaultSub || null; }
    if (!mainId && !issues.length) issues.push('Choose a main category (paste a Main Category column or select a category first)');
    if (mainId && !subId && context.categories.some(c => c.parent_id === mainId) && !issues.length) issues.push('Choose a subcategory');
    if (!description) issues.push('Description is required');
    else if (description.length < 3) issues.push('Description must contain at least 3 characters');
    else if (description.length > 4000) issues.push('Description is longer than 4000 characters');
    if (specifications.length > 10000) issues.push('Specification is longer than 10000 characters');
    const unit = resolveUnit(unitText, context.units);
    if (unit.issue) issues.push(unit.issue);
    const quantity = parseQuantity(quantityText);
    if (quantity === null) issues.push(quantityText ? 'Quantity must be a positive number with up to 3 decimal places' : 'Quantity is required');
    const disciplineText = get('discipline');
    const discipline = disciplineText ? DISCIPLINES[norm(disciplineText)] || '' : '';
    if (disciplineText && !discipline) issues.push('Discipline must be Civil, Electrical or Mechanical');
    const brand = get('required_brand');
    if (brand.length > 150) issues.push('Required Brand is longer than 150 characters');
    if (detected.legacy && description) warnings.push('Older combined Description / Specification column: move technical requirements into Specification if needed.');
    rows.push({ line, main_category: mainLabel, subcategory: subLabel, description, specifications, unit: unit.code, unit_original: unitText,
      quantity: quantity ?? quantityText, discipline, required_brand: brand.slice(0, 150), main_category_id: mainId, subcategory_id: subId, issues, warnings });
  });
  return { rows, header: detected.header, legacy: detected.legacy };
}

/** Exact repeats are allowed; this only powers a non-blocking warning. */
export function possibleDuplicates(lines: { description: string; specifications?: string | null; unit: string; quantity?: string | number | null }[]): number[] {
  const seen = new Map<string, number>(), repeated: number[] = [];
  lines.forEach((line, index) => {
    const key = [norm(line.description), norm(line.specifications || ''), line.unit, String(line.quantity ?? '')].join('|');
    if (seen.has(key)) repeated.push(index); else seen.set(key, index);
  });
  return repeated;
}
