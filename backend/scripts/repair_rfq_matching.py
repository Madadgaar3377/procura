"""Preview and (only with explicit authorization) apply the three-stage matching to existing RFQs.

Dry run (default, read-only): for every selected RFQ, prints the previous saved result and
the result of the current matching rules, per RFQ line, and writes a JSON report. The
database session is read-only and rolled back; nothing is written.

Apply: one RFQ at a time, and only when --confirm repeats its exact reference. Matches are
recomputed and saved for the current revision. No invitation is created, cancelled or
notified unless --send-invitations is also given. Quotations, invitations and notification
records are never deleted; an audit event records the before/after counts.

Usage:
  python scripts/repair_rfq_matching.py --open                      # preview every open RFQ
  python scripts/repair_rfq_matching.py RFQ-3418D0E77110 RFQ-...    # preview selected RFQs
  python scripts/repair_rfq_matching.py RFQ-3418D0E77110 --apply --confirm RFQ-3418D0E77110
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select, text  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.models import RFQ  # noqa: E402
from app.modules.matching import hierarchical  # noqa: E402
from app.modules.matching.service import match_and_invite  # noqa: E402
from app.security import audit  # noqa: E402


def preview_all(refs: list[str], open_only: bool) -> dict:
    out = {}
    with SessionLocal() as db:
        if db.bind.dialect.name == 'postgresql':
            db.execute(text('SET TRANSACTION READ ONLY'))
        query = select(RFQ).order_by(RFQ.created_at)
        if refs:
            query = query.where(RFQ.reference.in_(refs))
        elif open_only:
            query = query.where(RFQ.status.in_(('published', 'collecting_quotes')))
        for rfq in db.scalars(query).all():
            out[rfq.reference] = hierarchical.preview(db, rfq)
        db.rollback()
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('references', nargs='*')
    parser.add_argument('--open', action='store_true', help='preview every published/collecting RFQ')
    parser.add_argument('--report', default='rfq_matching_repair_preview.json')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--confirm', default='', help='exact RFQ reference, required with --apply')
    parser.add_argument('--send-invitations', action='store_true',
                        help='also invite new product-match suppliers (off by default for repairs)')
    args = parser.parse_args()
    if not args.references and not args.open:
        parser.error('give RFQ references or --open')

    if args.apply:
        if len(args.references) != 1 or args.confirm != args.references[0]:
            parser.error('--apply needs exactly one RFQ reference and --confirm with the same reference')
        with SessionLocal() as db:
            rfq = db.scalar(select(RFQ).where(RFQ.reference == args.confirm).with_for_update())
            if not rfq or rfq.status not in {'published', 'collecting_quotes'}:
                print('RFQ not found or not open for matching; nothing changed.')
                return 2
            before = hierarchical.preview(db, rfq)
            summary = match_and_invite(db, rfq, invite=args.send_invitations)
            audit(db, None, 'rfq.match_repair_applied', rfq.buyer_org_id, rfq.id, source='repair_rfq_matching.py',
                  send_invitations=args.send_invitations, previous=before['previous'],
                  proposed={k: v for k, v in before['proposed'].items() if isinstance(v, (int, float, str, dict))},
                  new_invitations=summary.get('new_invitations', 0))
            db.commit()
            print(json.dumps({'applied': rfq.reference, 'previous': before['previous'], 'saved': {
                k: summary.get(k) for k in ('product_match_suppliers', 'potential_suppliers', 'excluded_suppliers',
                                            'new_invitations', 'stale_candidates_removed')}}, indent=1))
        return 0

    report = preview_all(args.references, args.open)
    Path(args.report).write_text(json.dumps(report, indent=1, ensure_ascii=False, default=str), encoding='utf-8')
    print(f'{"RFQ":20} {"prev matched":>12} {"prev cat.":>9} {"product":>8} {"potential":>9} {"removed":>8} {"new":>5} '
          f'{"down":>5} {"up":>4} {"would invite":>12}  lines by stage')
    for ref, p in report.items():
        print(f'{ref:20} {p["previous"]["matched_suppliers"]:>12} {p["previous"]["category_fallback_matches"]:>9} '
              f'{p["proposed"]["product_match_suppliers"]:>8} {p["proposed"]["potential_suppliers"]:>9} '
              f'{p["irrelevant_previous_matches"]:>8} {p["newly_identified_product_suppliers"]:>5} '
              f'{len(p.get("downgraded", [])):>5} {len(p.get("upgraded", [])):>4} {p.get("invitations_that_would_be_created", 0):>12}  '
              f'{p["proposed"]["items_by_stage"]}')
        counts = p.get('match_type_counts', {})
        if counts:
            print(f'{"":20} line matches before {counts.get("previous", {})} -> after {counts.get("proposed", {})}')
    print(f'Report written to {args.report}. Nothing was changed.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
