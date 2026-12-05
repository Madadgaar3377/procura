"""One definition of the RFQ material columns.

The buyer Excel template, the RFQ material import and the RFQ Excel export all use
these headers, so a downloaded template, an exported RFQ and a re-imported workbook
keep Description and Specification as two independent values.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class MaterialColumn:
    key: str          # import field (FIELD_ALIASES key) and RFQ line attribute
    header: str       # English header written to every workbook
    header_ar: str
    required: bool
    width: int
    note: str


COLUMNS: tuple[MaterialColumn, ...] = (
    MaterialColumn('main_category', 'Main Category', 'الفئة الرئيسية', False, 24,
                   'Optional. Use an approved main category name; you can correct it in the preview.'),
    MaterialColumn('subcategory', 'Subcategory', 'الفئة الفرعية', False, 24,
                   'Optional. Must belong to the main category.'),
    MaterialColumn('material_name', 'Description', 'الوصف', True, 40,
                   'Required. The material or product name only, e.g. Ductile Iron Pipe.'),
    MaterialColumn('specifications', 'Specification', 'المواصفات', False, 48,
                   'Optional. Your technical requirements for this line, e.g. DN600, PN16. '
                   'Multiple lines are allowed (Alt+Enter in Excel).'),
    MaterialColumn('unit', 'Unit', 'الوحدة', True, 10,
                   'Required. An approved measurement unit code (see the Unit Reference sheet).'),
    MaterialColumn('quantity', 'Quantity', 'الكمية', True, 12,
                   'Required. A positive number with up to 3 decimal places.'),
    MaterialColumn('discipline', 'Discipline', 'التخصص', False, 14,
                   'Optional. Civil, Electrical or Mechanical.'),
    MaterialColumn('required_brand', 'Required Brand', 'العلامة التجارية المطلوبة', False, 22,
                   'Optional. Leave blank when any compliant brand is acceptable.'),
)

HEADERS: list[str] = [column.header for column in COLUMNS]
STANDARD_HEADERS: list[str] = HEADERS[:6]
REQUIRED_HEADERS: list[str] = [column.header for column in COLUMNS if column.required]

# Older buyer templates used one combined column. It is still read, never split by guess.
LEGACY_COMBINED_HEADERS = frozenset({
    'description / specification', 'description/specification', 'description / pacification',
    'description/pacification', 'الوصف / المواصفات',
})

EXAMPLES: list[list] = [
    ['Plumbing', 'Pipes', 'Ductile Iron Pipe', 'DN600, PN16', 'MTR', 474, 'Mechanical', ''],
    ['Plumbing', 'Pipes', 'Ductile Iron Pipe', 'DN900, PN16', 'MTR', 4117, 'Mechanical', ''],
    ['Electrical', 'Cables', 'Copper Cable', '4C x 16mm²\nXLPE/SWA/PVC, 0.6/1 kV', 'MTR', 150.5, 'Electrical', ''],
    ['Fire Fighting', 'Pipes', 'Fire Fighting Steel Pipe', 'DN100\nASTM A53 Gr. B, Schedule 40', 'MTR', 50, 'Mechanical', ''],
]
