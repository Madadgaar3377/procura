# Enterprise RFQ worker rollout (28 November 2026)

## Root causes and changes

- RFQ publication committed the `rfq.published` outbox job, then ran matching for up to `MATCHING_PUBLISH_TIME_BUDGET_SECONDS` inside the HTTP request. The response could wait for supplier pages and retries. Publication now commits and returns `matching_status=queued`; only the matching worker executes the job.
- Invitation notice preparation also attempted saved-rate quotation drafting. A slow or failing draft occupied the events worker. Matching now queues `quotation.auto_prepare` independently for invitations. The quotation worker prepares a valid saved-rate draft; the existing policy still requires supplier approval of the particular RFQ before submission.
- The existing outbox already had row leasing, `FOR UPDATE SKIP LOCKED`, revision/fingerprint checks, retry/backoff, status records, provider budgets, and email bounce suppression. These remain the queue implementation. No second queue, Redis dependency, or new database table was added.
- Added a `notifications` lane that claims only email, SMS, and miscellaneous event jobs. Matching, imports, quotation drafts, and notifications can run as separate bounded processes. Existing buyer tabs, oversight, contact assignments, and admin rematch use persisted records.

## Database and migration

No schema change is needed for this rollout. Actual ORM tables inspected: `rfqs`, `rfq_items`, `rfq_revisions`, `rfq_matches`, `rfq_invitations`, `outbox_events`, `quotation_lines`, `price_book_items`, `organization_contacts`, `supplier_contact_capabilities`, and `contact_supplier_trades`. Existing migrations `zp59f6a7b8c9` and `zq60a7b8c9d0` provide revision columns and queue/matching indexes. Check `alembic current` against `head`; apply outstanding migrations normally, without stamping or dropping data.

## Deploy on the existing VPS

Inspect installed units and the database revision before switching consumers. Stop the legacy `app.worker`, `app.notification_worker`, `material_import_worker --lane all`, and `procura-worker@*` units if present. Do not leave any of them running alongside the four named services; the old consumers can claim events from every lane. Preserve the outbox rows during the switch.

```bash
cd /var/www/procura/backend
sudo systemctl list-units --all --type=service 'procura*' --no-pager
sudo systemctl stop procura-backend.service procura-material-import-worker.service \
  'procura-worker@matching.service' 'procura-worker@email.service' \
  'procura-worker@sms.service' 'procura-worker@quotations.service' \
  'procura-worker@events.service'
/var/www/procura/venv/bin/python -m alembic current
/var/www/procura/venv/bin/python -m alembic upgrade head
sudo cp deploy/systemd/procura-{matching,material-import,quotation,notification}-worker.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now procura-matching-worker.service procura-material-import-worker.service \
  procura-quotation-worker.service procura-notification-worker.service
sudo systemctl start procura-backend.service
sudo systemctl status procura-matching-worker.service procura-material-import-worker.service \
  procura-quotation-worker.service procura-notification-worker.service --no-pager
```

Use the paths and `User=` from the actual backend unit if they differ from the checked-in examples. Size `DB_POOL_SIZE` and `DB_MAX_OVERFLOW` across **all** processes against PostgreSQL's connection limit. The configured matching and quotation worker defaults are two threads each; the import and notification processes use one poll loop. Provider rate limits and `OUTBOX_BATCH_SIZE` remain configurable. Do not start delivery workers on a database with real pending invitations until the intended recipients and provider configuration have been reviewed.

## Local verification and performance

`python -m scripts.benchmark_rfq_workflow --tiers 100 1000 --repeats 2 --batch-size 2500` used a disposable SQLite database, two RFQ lines, and 30 eligible suppliers at each scale. It did not send email or SMS. The publish number measures the synthetic RFQ/outbox transaction, not a network HTTP request. The result number calls the persisted results handler directly. Two samples are insufficient for a meaningful p95.

| Synthetic suppliers | Publish transaction | Matching job | Saved results handler |
| ---: | ---: | ---: | ---: |
| 100 | 22–27 ms | 139–1,337 ms | 85–260 ms |
| 1,000 | 33–47 ms | 157–289 ms | 67–72 ms |

The high first 100-supplier sample includes cold startup effects.

### Publish endpoint before and after (29 November 2026)

`python -P scripts/benchmark_publish_endpoint.py <backend_dir> <label> 100 1000 5000` calls the real `POST /rfqs/{id}/publish` and `GET /matching/rfqs/{id}/results` routes through the FastAPI test client (in-process, no network), on a disposable SQLite file, with 60 eligible suppliers and two RFQ lines; three samples per tier. "Before" is commit `2adb5bf` (inline matching inside publish); "after" is this rollout. All runs matched 60/60 suppliers and reached `completed`.

| Suppliers | Publish before (median) | Publish after (median) | Matching job after (median) | Saved results after (median) |
| ---: | ---: | ---: | ---: | ---: |
| 100 | 420 ms (`completed` inline) | 85 ms (`queued`) | 107 ms | 79 ms |
| 1,000 | 183 ms | 62 ms | 102 ms | 97 ms |
| 5,000 | 249 ms | 71 ms | 186 ms | 118 ms |

Before, publish latency grew with matching work and was bounded only by the 5 s `MATCHING_PUBLISH_TIME_BUDGET_SECONDS`; after, it is a constant-cost commit. These are SQLite, single-process numbers and are not evidence for PostgreSQL production targets.

### Oversight header

`GET /matching/admin/rfqs/{id}/diagnostics` now also returns `rfq_reference`, `buyer_org_id`, `buyer_org_name`, `matching_job_status`, `matching_job_attempts`, and `queue_wait_ms` (from the persisted job payload). The admin Matching Oversight panel shows them with matching execution time. Existing 28 November page-size comparisons in `RFQ_MATCHING_PERFORMANCE_ROLLOUT.md` measured matching only; they cannot serve as a before-and-after HTTP publish baseline. PostgreSQL, hundreds of eligible suppliers, concurrent buyers, Excel contention, and actual providers still need measurements on an isolated VPS-like environment. None of the proposed production acceptance targets is claimed as achieved.

Run the benchmark against an **empty disposable** PostgreSQL database named `procura_benchmark_*` through `BENCHMARK_DATABASE_URL` to capture relevant execution plans. Measure the real publish endpoint, matching queue age/runtime, and saved results endpoint under concurrent buyers before accepting the targets.
