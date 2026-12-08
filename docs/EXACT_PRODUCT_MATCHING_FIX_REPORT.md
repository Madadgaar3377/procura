# Exact product matching priority — "Tape Cartridge Casio" incident (2026-12-08)

Status: implemented and tested in this checkout. **Not deployed; no production record was changed.** All
live-database work below was read-only (`SET TRANSACTION READ ONLY`, rolled back).

## 1. Confirmed root cause

The exact-product supplier was not excluded by any eligibility rule. Its product evidence was **discarded as a
"category template"** before eligibility was even evaluated, by two popularity heuristics in
`backend/app/modules/matching/hierarchical.py`:

1. **Imported product lists** (`_imported_fragments`): any list repeated verbatim by more than
   `matching_shared_list_max_suppliers` (10) suppliers was treated as a Material Master copy and never used as
   product evidence. "Tape Cartridge Casio" is the *only* product in its list and that identical one-line list is held
   by **88** suppliers.
2. **Capability material links** (`_gather`, "blanket" rule): a material linked by ≥ 80 % of the imported holders of a
   category was skipped. Electrical › Accessories contains **exactly one** active material, "Tape Cartridge Casio", so
   all 88 imported holders link it and every link was skipped.

Both rules ignored list breadth. They were built for broad copies (the ABB case: 66–97 links per capability in a
110-material subcategory) but also removed single-product statements, which are not templates.

With every "cartridge" product hidden, the head-noun relaxation (for unconfirmable qualifiers) treated "cartridge" as a
word no supplier uses. It dropped the word and returned four suppliers of **"Support Material Casio Tape"** as fuzzy
matches. The buyer explanation also claimed, falsely, that *no supplier product data contains "cartridge"*.

Data-consistency aspect (requirement 6): the public product list (`/directory/suppliers/{id}/products`) shows every
Material Master product linked by an approved capability. Matching silently dropped the same links. Both now use the
same canonical relationship (approved `supplier_capabilities.material_ids`).

## 2. Database evidence (live PostgreSQL, read-only)

| Record | Evidence |
| --- | --- |
| Supplier | `b674d0c0-0c79-4d99-bdc6-bdef4e49c122` Aamal AL Faisaliyah Building Materials: active, supplier, `verified`, profile `incomplete` (not draft), Riyadh, Saudi Arabia |
| Capability | `bfd3a5a0-ac14-47d5-9890-053853c891ae`: category Electrical › Accessories `903d5ffc…`, `confirmed`, `enabled`, `accepts_rfqs`, city Riyadh, `admin_import`, `material_ids = ["da183c10-8c52-44d7-9acf-e912cb582310"]` |
| Material | `da183c10…` "Tape Cartridge Casio", active, Electrical / Accessories, discipline Electrical |
| Imported product row | `60fd1cd5-1718-4501-b623-6232d3625457`: `raw_trade = "Tape Cartridge Casio"`, `mapping_status = mapped`, type "Electrical / Accessories", file `Supplier_Matched.xlsx` |
| Category size | Electrical › Accessories: **1** active material |
| Sharing | identical list md5 `31d0760f…` held by **88** suppliers (1 product); 88 `admin_import` capabilities link `da183c10…`, each with exactly **1** link |
| Holders' cities | Riyadh 49, Jeddah 12, blank 11, Al Khobar 8, Dammam 4, Riyadh+Jeddah 3, Riyadh+Dhahran 1 |
| Related product | "Support Material Casio Tape" lists: 84 suppliers in one broad shared list (a genuine template) + 4 supplier-specific lists = the four reported "fuzzy" suppliers |
| Brand registry | 2 brands; Casio is not registered (so "Casio" cannot be recognised as a trailing brand) |

The reported RFQ itself is not in the configured database (latest RFQ 2026-12-07; no line contains "casio"). It was
reproduced with `scripts/whatif_rfq_matching.py`, which evaluates an unsaved line against live supplier data.

## 3. Matching changes

* **Template rule requires breadth** (`matching_template_min_products`, default 2). A shared list or capability link set
  is a category template only if it names ≥ 2 products *and* is held by more than `matching_shared_list_max_suppliers`
  suppliers. A one-product record is the supplier's explicit statement and stays product evidence. The provenance is
  recorded (`evidence_shared_by`); supplier-specific exact evidence ranks 3 points higher than shared exact evidence.
  Broad templates (the ABB case) are unchanged.
* **Exact matching** = approved link to the requested Material Master product, identical description, normalised
  description (case, whitespace, punctuation, plurals, word order), or an **approved product alias** (previously alias
  equality was forced to fuzzy). A requested size/rating/code missing from the supplier text still downgrades to fuzzy.
  Category differences never exclude; they set `category = different_category` plus a classification warning.
* **Potential Product Match** (`potential_product`, new tier): related products sharing ≥ 2 identity words and ≥ 50 %
  of the line's product words, whose own head noun is a request word. Also used for relaxed results that name a
  different product the request only mentions as a qualifier. Shown separately, **never invited or quoted
  automatically**; buyers can invite explicitly (existing potential-invitation flow, availability confirmation required).
* **Priority per line**: exact and fuzzy first (all evaluated, set-based, no candidate cap), deduplicated per supplier
  keeping the strongest evidence; potential product matches are kept separately. Subcategory, then main category
  fallback run only when no confirmed product match exists.
* **Mandatory delivery**: an explicit statement in the RFQ instructions ("delivery to Riyadh only", "mandatory
  delivery", "local suppliers only", …) excludes suppliers whose approved service area is elsewhere
  (`location_mismatch`). Unknown coverage never excludes. A delivery city that repeats a product description is never
  used.
* **Candidate prefilter** widened so potential-product candidates are fetched; pg_trgm word similarity is used for
  Material Master names. It was deliberately **not** applied to imported lists after measurement (§7).

## 4. Diagnostics (admin only, computed live, nothing stored)

* `GET /api/v1/matching/admin/rfqs/{rfq_id}/supplier-trace?supplier_org_id=…`: why one supplier was or was not
  matched, per line.
* `GET /api/v1/matching/admin/rfqs/{rfq_id}/evaluation?limit_per_line=50`: strongest evaluation records per line
  (bounded: 1–500 per line; at most 1,000 records kept per line during evaluation).

Each record contains: supplier ID, RFQ item ID, supplier product ID, original and normalised product description,
match method (`exact_material_link`, `exact_description`, `normalized_description`, `approved_alias`,
`fuzzy_description`, `relaxed_description`, `potential_description`, `subcategory`, `main_category`,
`technical_conflict`, `category_template`, `below_threshold`, `no_evidence`), similarity (word coverage, pg_trgm
trigram similarity, word similarity), matched and missing keywords, category/location/brand compatibility, eligibility
status, exclusion reason, final ranking and rank score. Buyers never receive these endpoints (403 for non-admins).
Persisted per-line signals add only the match method, keywords, trigram similarity and sharing count.

## 5. Files

Backend: `app/modules/matching/hierarchical.py`, `app/modules/matching/router.py`, `app/modules/matching/service.py`,
`app/config.py`, `app/response_contracts.py`, `scripts/repair_rfq_matching.py`; new
`scripts/whatif_rfq_matching.py`, `scripts/explain_exact_product_matching.py`,
`tests/test_exact_product_priority_matching.py` (ignored by `backend/.gitignore`'s `tests/*`, like the existing tests;
add with `git add -f`). Docs: `docs/openapi.json`, this report.
Frontend: `features/rfqs/matching-model.ts`, `matching-supplier-drawer.tsx`, `matching-supplier-table.tsx`,
`matching-copy.ts` (Arabic), `matched-suppliers.module.css`, regenerated `lib/api/generated/*`.

**No migration.** `rfq_item_matches.match_type` is `varchar(20)`; `potential_product` fits. Existing indexes are used:
`ix_imported_trades_raw_trade_trgm`, `ix_imported_supplier_trades_raw_products_trgm`, `ix_materials_name_en_trgm`,
`ix_capability_material_links` (GIN on `material_ids::jsonb`).

## 6. Before / after for the reported line (live data, what-if, Riyadh, 1,000 PCS)

| | Before | After |
| --- | --- | --- |
| Result | 4 × Fuzzy ("Support Material Casio Tape") | **88 × Exact Product Match** |
| Aamal AL Faisaliyah | not matched, not excluded (evidence discarded) | Exact, `exact_material_link`, eligible, location covered, rank score 112 |
| ADCOPIPES, Gamma Line International, MASCO (Mohammed Ali Al Swailem Group), Rabie Al Takyeef Factory | Fuzzy on "Support Material Casio Tape" | Evaluated independently: each holds the same approved Accessories link to `da183c10…`, so each is an **Exact** match on that stronger evidence (not on "Support Material Casio Tape") |
| Location among the 88 | — | 53 covered (rank 112), 11 unknown (107), 24 other cities (97); all eligible, since the RFQ has no mandatory delivery clause |
| Buyer explanation | "No supplier product data contains 'cartridge'" (false) | "88 supplier(s) list this product. Category fallback was not used for this line." |

On publication 88 suppliers would be invited under the existing rule (confirmed product matches are invited). That
is what the approved imported data states. If the business considers the `Supplier_Matched.xlsx` single-product rows
unreliable, the data, not the matcher, should be corrected.

## 7. Performance (live PostgreSQL, EXPLAIN ANALYZE, read-only)

* Imported list evidence query: **35.7 ms** execution with stem prefilter (bitmap OR on the trigram GIN indexes).
  With pg_trgm `%>` word-similarity terms added, the same query took **≈ 5.9 s** (5,870 lossy candidates rechecked on
  long lists), so those terms were not adopted for lists.
* Whole evaluation from this workstation: ~31–41 s wall time, but the 8 slowest statements total **≈ 181 ms** of
  server execution. The rest is network transfer (267 ms round trip from this machine). Python work ≈ 1.6 s.
  Baseline engine from the same machine: ≈ 29 s (same network-bound profile). Co-located workers are not measured here.

## 8. Tests

* New `tests/test_exact_product_priority_matching.py`: 17 tests covering all 15 requested scenarios, plus potential
  product review flow, admin trace and pg_trgm similarity parity.
* Full backend suite (SQLite, `--basetemp` in a writable folder): **575 passed, 32 skipped, 0 failed**. Matching
  suites re-run on the final code: 165 passed, 17 skipped. The previously failing
  `test_multi_item_rfq_matches_each_line_independently_and_deduplicates` now passes (approved alias = exact).
  Without `--basetemp` this Windows machine produces 144 setup errors (`PermissionError` on the default pytest temp
  folder); these are environmental.
* Frontend: `tsc` passed; `tests/matched-suppliers.test.cjs` 20/20. Full unit run 127/134: the 5 directory/sitemap
  failures are pre-existing and documented (alias resolution; no server on :3000).

## 9. Deployment

```bash
cd backend
python -m alembic current                 # confirm deployed revision; this change has no migration
python -m pytest -q --basetemp=./.pytest-tmp tests/test_exact_product_priority_matching.py
sudo systemctl list-units --all --type=service 'procura*' --no-pager
# restart the API and every worker that imports matching (matching, quotations, notifications/events):
sudo systemctl restart procura-backend.service
sudo systemctl restart procura-worker@matching.service procura-worker@quotations.service procura-worker@events.service
#   (or procura-matching-worker.service, depending on the installed layout)
cd ../frontend && npm ci && npm run build && sudo systemctl restart <frontend unit>
```

Repair existing RFQs (dry run first, read-only):

```bash
python scripts/repair_rfq_matching.py --open --report rematch_preview.json     # nothing is changed
python scripts/repair_rfq_matching.py RFQ-XXXX --apply --confirm RFQ-XXXX      # saves results, sends nothing
python scripts/repair_rfq_matching.py RFQ-XXXX --apply --confirm RFQ-XXXX --send-invitations   # only if approved
```

or the admin endpoints `GET …/rematch-preview` and `POST …/rematch-apply` (`confirm_reference`, `send_invitations`
default false). The preview now lists newly discovered, removed, downgraded and upgraded suppliers, before/after
counts per match type, exclusion reasons, and the number of invitations an apply would create. Existing invitations
and quotations are never deleted or re-sent; buyer page refreshes never rematch.

Verify a line without writing: `python scripts/whatif_rfq_matching.py --description "…" --material-name "…" --supplier "<name>"`.

## 10. Remaining limitations

* A trailing brand ("… Casio") is not recognised unless registered in `brands`; only 2 brands exist. Head-noun
  heuristics therefore remain approximate for brand-last wording.
* The potential-product and different-kind rules are lexical. They do not understand that a cartridge and a tape are
  different products beyond word positions.
* Mandatory delivery is recognised only from explicit phrases in the RFQ instructions; there is no structured field.
* Not verified: deployed API/worker, real browser rendering of the drawer, provider delivery, and co-located worker
  timing.
