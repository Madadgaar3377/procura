"""Read-only performance evidence for product-first matching on the configured PostgreSQL.

1. Profiles one what-if evaluation: every SQL statement, its duration and row count.
2. EXPLAIN (ANALYZE, BUFFERS) of the imported product list evidence query.

Everything runs inside a READ ONLY transaction that is rolled back; EXPLAIN ANALYZE only
executes SELECT statements here.

    python scripts/explain_exact_product_matching.py --description "Tape Cartridge Casio" \
        --material-name "Tape Cartridge Casio"
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session

from app.config import get_settings, normalize_database_url
from app.models import RFQ, ImportedSupplierTrade, Material, RFQItem
from app.modules.matching import hierarchical as h


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--description', required=True)
    parser.add_argument('--material-name')
    parser.add_argument('--city', default='Riyadh')
    parser.add_argument('--with-trgm', action='store_true', help='Also add the pg_trgm %%> word terms to the list query.')
    parser.add_argument('--skip-profile', action='store_true')
    args = parser.parse_args()
    engine = create_engine(normalize_database_url(get_settings().database_url), connect_args={'connect_timeout': 10},
                           hide_parameters=True)
    statements: list[tuple[float, int, str]] = []
    raw: list[tuple[float, str, object]] = []

    @event.listens_for(engine, 'before_cursor_execute')
    def _before(conn, cursor, statement, parameters, context, executemany):
        conn.info['t0'] = time.perf_counter()

    @event.listens_for(engine, 'after_cursor_execute')
    def _after(conn, cursor, statement, parameters, context, executemany):
        ms = (time.perf_counter() - conn.info.pop('t0')) * 1000
        statements.append((ms, cursor.rowcount, ' '.join(statement.split())[:110]))
        raw.append((ms, statement, parameters))

    with Session(engine) as db:
        db.execute(text('SET TRANSACTION READ ONLY'))
        started = time.perf_counter()
        db.execute(text('SELECT 1'))
        rtt = (time.perf_counter() - started) * 1000
        material = db.scalar(select(Material).where(Material.name_en == args.material_name, Material.active.is_(True)).limit(1)) \
            if args.material_name else None
        rfq = RFQ(id='explain', reference='EXPLAIN', buyer_org_id='-', title='-', city=args.city, delivery_country='Saudi Arabia',
                  status='published', revision=0, required_qualifications=[], additional_instructions='',
                  response_deadline=datetime.now(UTC) + timedelta(days=1))
        item = RFQItem(id='explain-1', rfq_id='explain', line_number=1, description=args.description, specifications='',
                       unit='PCS', quantity=Decimal(1), discipline='', required_brand='', is_active=True,
                       material_id=material.id if material else None,
                       main_category_id=material.main_category_id if material else None,
                       subcategory_id=material.subcategory_id if material else None)
        print(f'network round trip (SELECT 1): {rtt:.1f} ms')
        if not args.skip_profile:
            statements.clear()
            started = time.perf_counter()
            plan = h.evaluate(db, rfq, lines=[(item, material)])
            total = (time.perf_counter() - started) * 1000
            sql_ms = sum(ms for ms, _, _ in statements)
            print(f'evaluate: {total:.0f} ms total, {len(statements)} SQL statements, {sql_ms:.0f} ms in SQL '
                  f'(incl. ~{rtt * len(statements):.0f} ms of round trips), {total - sql_ms:.0f} ms Python; '
                  f'results={len(plan.items[0].matches)}')
            for ms, rows, sql in sorted(statements, reverse=True)[:12]:
                print(f'  {ms:8.1f} ms  rows={rows:<6} {sql}')
            # Server-side execution time of the slowest statements (client time includes transfer).
            print('server-side Execution Time of the slowest statements:')
            server_total = 0.0
            for ms, statement, parameters in sorted(raw, key=lambda r: -r[0])[:8]:
                if not statement.lstrip().upper().startswith(('SELECT', 'WITH')):
                    continue
                with engine.connect() as conn:
                    conn.exec_driver_sql('SET TRANSACTION READ ONLY')
                    lines = [r[0] for r in conn.exec_driver_sql('EXPLAIN (ANALYZE, BUFFERS) ' + statement, parameters).all()]
                    conn.rollback()
                server = next((float(l.split(':')[1].split()[0]) for l in lines if l.startswith('Execution Time')), 0.0)
                server_total += server
                print(f'  client {ms:8.1f} ms | server {server:7.1f} ms | {" ".join(statement.split())[:90]}')

        # EXPLAIN ANALYZE of the imported product list query exactly as matching builds it.
        settings = get_settings()
        phrase = h.request_phrases(args.description)[0]
        coverage = h.prefilter_coverage(phrase, settings.matching_fuzzy_min_coverage, settings.matching_potential_min_coverage)
        stems = h.search_stems(phrase, coverage)
        words = h._similar_words(stems, h.search_words(phrase, coverage)) if args.with_trgm else []
        condition = h._ilike_any([ImportedSupplierTrade.raw_trade, ImportedSupplierTrade.raw_products], stems)
        trgm = h._trgm_condition(db, [ImportedSupplierTrade.raw_trade, ImportedSupplierTrade.raw_products], words)
        if trgm is not None:
            from sqlalchemy import or_
            condition = or_(condition, trgm)
        compiled = str(condition.compile(dialect=db.bind.dialect, compile_kwargs={'literal_binds': True})).replace('%%', '%')
        fragment_filter = ('f.fragment ILIKE ANY(:patterns) OR EXISTS (SELECT 1 FROM unnest(CAST(:words AS text[])) w '
                           'WHERE word_similarity(w, f.fragment) >= :word_threshold)') if words else 'f.fragment ILIKE ANY(:patterns)'
        sql = h._PG_IMPORTED_SQL.text.replace('{filter}', compiled.replace(':', '\\:')).replace('{fragment_filter}', fragment_filter)
        h._set_trgm_threshold(db)
        print(f'\nstems={sorted(stems)} similarity words={words}')
        plan_rows = db.execute(text('EXPLAIN (ANALYZE, BUFFERS) ' + sql), {
            'shared_max': settings.matching_shared_list_max_suppliers, 'patterns': h._patterns(stems),
            'min_products': settings.matching_template_min_products, 'words': words,
            'word_threshold': settings.matching_trgm_word_threshold}).scalars().all()
        print('\n'.join(plan_rows))
        db.rollback()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
