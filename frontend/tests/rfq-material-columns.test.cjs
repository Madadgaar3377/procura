const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');

function load() {
  const source = fs.readFileSync(path.join(__dirname, '..', 'features', 'rfqs', 'material-columns.ts'), 'utf8');
  const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
  const mod = { exports: {} };
  new Function('exports', 'module', 'require', compiled)(mod.exports, mod, () => ({}));
  return mod.exports;
}
const { parsePastedRows, splitClipboard, resolveUnit, parseQuantity, possibleDuplicates, RFQ_MATERIAL_COLUMNS } = load();
const categories = [
  { id: 'plumb', parent_id: null, name_en: 'Plumbing' }, { id: 'pipes', parent_id: 'plumb', name_en: 'Pipes' },
  { id: 'elec', parent_id: null, name_en: 'Electrical' }, { id: 'cables', parent_id: 'elec', name_en: 'Cables' },
];
const units = ['MTR', 'NO.', 'KG'];

test('template column order keeps Description and Specification separate', () => {
  assert.deepEqual(RFQ_MATERIAL_COLUMNS.slice(0, 6).map(c => c.en), ['Main Category', 'Subcategory', 'Description', 'Specification', 'Unit', 'Quantity']);
});

test('Excel clipboard with header, multiline quoted specification and decimal quantity', () => {
  const text = 'Main Category\tSubcategory\tDescription\tSpecification\tUnit\tQuantity\n'
    + 'Plumbing\tPipes\tDuctile Iron Pipe\tDN600, PN16\tm\t474\n'
    + 'Plumbing\tPipes\tDuctile Iron Pipe\t"DN900\nCement ""mortar"" lined"\tMTR\t4117.125\n'
    + 'Electrical\tCables\tCopper Cable\t4C × 16mm²\tm\t150.5\r\n';
  const { rows, header, legacy } = parsePastedRows(text, { categories, units });
  assert.equal(header, true); assert.equal(legacy, false);
  assert.deepEqual(rows.map(r => [r.main_category_id, r.subcategory_id, r.description, r.specifications, r.unit, r.quantity, r.issues.length]), [
    ['plumb', 'pipes', 'Ductile Iron Pipe', 'DN600, PN16', 'MTR', '474', 0],
    ['plumb', 'pipes', 'Ductile Iron Pipe', 'DN900\nCement "mortar" lined', 'MTR', '4117.125', 0],
    ['elec', 'cables', 'Copper Cable', '4C × 16mm²', 'MTR', '150.5', 0],
  ]);
});

test('headerless template-order rows never shift specification into unit or quantity', () => {
  const { rows } = parsePastedRows('Plumbing\tPipes\tFire Fighting Steel Pipe\tDN100\tMTR\t50', { categories, units });
  assert.equal(rows[0].specifications, 'DN100'); assert.equal(rows[0].unit, 'MTR'); assert.equal(rows[0].quantity, '50');
  const four = parsePastedRows('Ductile Iron Pipe\tDN600\tMTR\t474', { categories, units, defaultMain: 'plumb', defaultSub: 'pipes' }).rows[0];
  assert.deepEqual([four.description, four.specifications, four.unit, four.quantity, four.main_category_id, four.issues], ['Ductile Iron Pipe', 'DN600', 'MTR', '474', 'plumb', []]);
});

test('row-level validation keeps data and names each problem', () => {
  const { rows } = parsePastedRows('Description\tSpecification\tUnit\tQuantity\n\tDN50\tMTR\t2\nPipe A\tDN50\tfurlong\t2\nPipe B\tDN65\tMTR\t1.2345', { categories, units, defaultMain: 'plumb', defaultSub: 'pipes' });
  assert.match(rows[0].issues.join(), /Description is required/); assert.equal(rows[0].specifications, 'DN50');
  assert.match(rows[1].issues.join(), /Unknown unit "furlong"/);
  assert.match(rows[2].issues.join(), /up to 3 decimal places/);
  assert.deepEqual(rows.map(r => r.line), [2, 3, 4]);
});

test('legacy combined column is preserved and flagged, not split', () => {
  const { rows, legacy } = parsePastedRows('Description / Specification\tUnit\tQty\nDuctile Iron Pipe DN600 PN16\tMTR\t474', { categories, units, defaultMain: 'plumb', defaultSub: 'pipes' });
  assert.equal(legacy, true); assert.equal(rows[0].description, 'Ductile Iron Pipe DN600 PN16'); assert.equal(rows[0].specifications, '');
  assert.equal(rows[0].warnings.length, 1);
});

test('unit aliases resolve only when unambiguous', () => {
  assert.deepEqual(resolveUnit('m', ['MTR']), { code: 'MTR' });
  assert.deepEqual(resolveUnit('nr', ['PCS', 'KG']), { code: 'PCS' });
  assert.match(resolveUnit('nr', ['PCS', 'EA']).issue, /more than one/);
  assert.match(resolveUnit('MT', ['MTR']).issue, /Unknown unit/);
});

test('quantities keep decimal precision and accept Arabic digits', () => {
  assert.equal(parseQuantity('128.380'), '128.38'); assert.equal(parseQuantity('١٢٨٫٥'), '128.5');
  assert.equal(parseQuantity('1,234.5'), '1234.5'); assert.equal(parseQuantity('0'), null); assert.equal(parseQuantity('1.2345'), null);
});

test('clipboard splitting and duplicate warnings', () => {
  assert.deepEqual(splitClipboard('a\t"b\tc"\n"x\ny"\tz'), [['a', 'b\tc'], ['x\ny', 'z']]);
  assert.deepEqual(possibleDuplicates([
    { description: 'Ductile Iron Pipe', specifications: 'DN600', unit: 'MTR', quantity: '474' },
    { description: 'Ductile Iron Pipe', specifications: 'DN900', unit: 'MTR', quantity: '474' },
    { description: 'ductile iron pipe', specifications: 'DN600', unit: 'MTR', quantity: '474' },
  ]), [2]);
});
