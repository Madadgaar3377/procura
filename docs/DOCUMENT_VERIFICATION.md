# Public document authenticity verification

External recipients can confirm that an RFQ or quotation was issued through Procumaterial
at `/verify` (manual code entry) or `/verify/{code}` (QR code and PDF link). No account is
needed and no commercial information is ever shown.

## What is issued

| Document | Issued when | Never issued |
|---|---|---|
| RFQ | Published (any later status, including closed) | Drafts |
| Quotation | Submitted, shortlisted, awarded or rejected (automatic and manual) | Drafts |

Issuance happens inside the four existing authorized PDF endpoints, after their own access
checks, so tenant isolation is unchanged:

- `GET /api/v1/rfqs/{id}/export.pdf`
- `GET /api/v1/procurement/rfqs/{id}/document.pdf`
- `GET /api/v1/quotations/{id}/export.pdf`
- `GET /api/v1/procurement/quotations/{id}/document.pdf`

The public document builder (`/public/document-builder/*`) never embeds a verification code.
Draft PDFs carry the footer notice "Draft - not an officially issued document and not verifiable".

Every issued PDF contains a final "Document verification" panel (vector QR code, clickable
link, grouped code, revision and issue date, and what verification means) plus a clickable
verification line on every page beside the existing "Powered by: Procumaterial" footer.

## Revisions, fingerprints and revocation

- `document_verifications`: one row per issued revision with a random 160-bit code
  (`secrets`, base32, never a database ID), a canonical content digest, status
  `valid | superseded | revoked`, issue date and lookup counters. A partial unique index
  allows at most one `valid` revision per document.
- A revision changes only when the document's commercial content changes (items,
  quantities, prices, terms, deadline, revision counter). The previous revision is marked
  `superseded`; nothing is overwritten. Closing an RFQ or an expired quotation does not
  revoke anything: authenticity and commercial validity are separate.
- `document_fingerprints`: append-only SHA-256 of each exact final PDF (per language and
  template). Issued PDFs render deterministically (fixed document ID, creation date = issue
  date), so repeated downloads produce the same bytes and fingerprint.
- `document_verification_events`: issued, backfilled, fingerprint registered, superseded, revoked.
- Revocation: admin only (`POST /api/v1/admin/document-verifications/{id}/revoke`, reason
  required), recorded in the record, its events and `audit_events`. Re-downloading an
  unchanged revoked document keeps the revoked code; it is never silently reissued.

## Public API

- `GET /api/v1/public/documents/verify/{code}` returns only: status, document type, public
  reference, code, issue date, revision, issuing platform, revoked/superseded date, and
  whether an integrity check is possible. Unknown and malformed codes return the same 404.
- `POST /api/v1/public/documents/verify/{code}/integrity` with `{"sha256": "<hex>"}` returns
  `match | no_match | unavailable`. The browser hashes the PDF locally with Web Crypto; the
  file is never uploaded.
- Rate limits per client IP: 30 lookups and 20 integrity checks per minute. Responses are
  `no-store` and `noindex`; `/verify/*` result pages are `noindex` and excluded in robots.txt.

A valid code proves the reference was issued through Procumaterial. Only an integrity
`match` proves the exact PDF is unaltered; the page states this distinction explicitly.

## Deployment

1. `python -m alembic upgrade head` (revision `zu64e1f2a3b4`, additive: three new tables only).
2. Register historical documents (idempotent, read-only for commercial data):
   `python -m app.cli backfill-document-verifications`
   Backfilled records have no fingerprint because the original PDF bytes were never stored;
   their integrity check reports `unavailable` until the next authorized download issues a
   verifiable PDF under the same code.
3. Ensure `FRONTEND_URL` is the public site origin; it is used in printed links and QR codes.

Administrators manage records at `/app/admin/document-verification`.
