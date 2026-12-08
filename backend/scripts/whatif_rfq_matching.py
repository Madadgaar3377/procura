"""Read-only what-if supplier matching for one hypothetical RFQ line against live data.

Nothing is written: the session runs in a READ ONLY transaction and is rolled back, and
the RFQ and line objects are never added to the session.

    python scripts/whatif_rfq_matching.py --description "Tape Cartridge Casio" --city Riyadh \
        --material-name "Tape Cartridge Casio" [--supplier "Aamal AL Faisaliyah"] [--json]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.config import get_settings, normalize_database_url
from app.models import RFQ, Material, Organization, RFQItem
from app.modules.matching import hierarchical


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--description', required=True)
    parser.add_argument('--city', default='Riyadh')
    parser.add_argument('--country', default='Saudi Arabia')
    parser.add_argument('--material-id')
    parser.add_argument('--material-name', help='Resolve the RFQ material by exact Material Master name.')
    parser.add_argument('--discipline', default='')
    parser.add_argument('--brand', default='')
    parser.add_argument('--instructions', default='', help='RFQ additional instructions (mandatory delivery clauses).')
    parser.add_argument('--supplier', action='append', default=[], help='Trace these suppliers (name substring or id).')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()

    engine = create_engine(normalize_database_url(get_settings().database_url), connect_args={'connect_timeout': 10},
                           hide_parameters=True)
    with Session(engine) as db:
        if db.bind.dialect.name == 'postgresql':
            db.execute(text('SET TRANSACTION READ ONLY'))
        material = None
        if args.material_id:
            material = db.get(Material, args.material_id)
        elif args.material_name:
            material = db.scalar(select(Material).where(Material.name_en == args.material_name, Material.active.is_(True)).limit(1))
        rfq = RFQ(id='whatif-rfq', reference='WHATIF', buyer_org_id='whatif-buyer', title='What-if', city=args.city,
                  delivery_country=args.country, status='published', revision=0, required_qualifications=[],
                  additional_instructions=args.instructions, response_deadline=datetime.now(UTC) + timedelta(days=7))
        item = RFQItem(id='whatif-line-1', rfq_id=rfq.id, line_number=1, description=args.description, specifications='',
                       unit='PCS', quantity=Decimal(1000), discipline=args.discipline, required_brand=args.brand,
                       material_id=material.id if material else None,
                       main_category_id=material.main_category_id if material else None,
                       subcategory_id=material.subcategory_id if material else None, is_active=True)
        trace_ids = set()
        for wanted in args.supplier:
            trace_ids |= set(db.scalars(select(Organization.id).where(
                (Organization.id == wanted) | Organization.name.ilike(f'%{wanted}%')).limit(20)))
        started = time.perf_counter()
        plan = hierarchical.evaluate(db, rfq, diagnostics=True, lines=[(item, material)],
                                     **({'trace_org_ids': trace_ids} if 'trace_org_ids' in hierarchical.evaluate.__code__.co_varnames else {}))
        elapsed = (time.perf_counter() - started) * 1000
        entry = plan.items[0]
        rows = sorted(entry.matches.items(), key=lambda kv: (-kv[1].rank, plan.orgs[kv[0]].name if kv[0] in plan.orgs else kv[0]))
        by_type: dict[str, int] = {}
        for _, ev in rows:
            by_type[ev.type] = by_type.get(ev.type, 0) + 1
        out = {
            'material': {'id': material.id, 'name': material.name_en} if material else None,
            'stage': entry.stage, 'explanation': entry.explanation, 'by_type': by_type, 'elapsed_ms': round(elapsed, 1),
            'evidence_query_ms': round(plan.query_ms, 1), 'phrases': [' '.join(p.words) for p in entry.phrases],
            'diagnostics': {k: v for k, v in entry.diagnostics.items() if k != 'trace'},
            'matches': [{'rank': n, 'supplier': plan.orgs[oid].name if oid in plan.orgs else oid, 'supplier_org_id': oid,
                         'type': ev.type, 'source': ev.source, 'evidence': ev.text, 'coverage': ev.coverage,
                         'rank_score': ev.rank, 'signals': {k: v for k, v in ev.signals.items() if k != 'keywords'}}
                        for n, (oid, ev) in enumerate(rows, 1)],
            'excluded': {oid: reason for oid, reason in entry.excluded.items()},
        }
        if trace_ids and hasattr(hierarchical, 'supplier_trace_records'):
            out['trace'] = hierarchical.supplier_trace_records(plan, trace_ids)
        elif trace_ids:
            out['trace'] = {oid: {'matched': oid in entry.matches, 'excluded': entry.excluded.get(oid)} for oid in trace_ids}
        db.rollback()
    if args.json:
        print(json.dumps(out, indent=2, default=str, ensure_ascii=False))
    else:
        print(f"material={out['material']} stage={out['stage']} by_type={out['by_type']} elapsed_ms={out['elapsed_ms']} "
              f"evidence_query_ms={out['evidence_query_ms']} phrases={out['phrases']}")
        print('explanation:', out['explanation'])
        for row in out['matches'][:25]:
            print(f"  #{row['rank']:>3} {row['type']:<18} rank={row['rank_score']:<4} {row['supplier'][:45]:<45} "
                  f"{row['source']:<20} {row['evidence'][:60]!r} loc={row['signals'].get('location')}")
        if len(out['matches']) > 25:
            print(f'  ... {len(out["matches"]) - 25} more')
        if 'trace' in out:
            print('trace:', json.dumps(out['trace'], indent=1, default=str, ensure_ascii=False)[:6000])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
