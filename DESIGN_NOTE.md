# Design note

## SQLite schema

`sap_invoices`, `tally_vouchers`, and `bank_lines` are keyed by SAP document
number, Tally voucher number, and bank transaction ID. `raw_source_records`
keeps the original CSV fields as JSON, keyed by source and ID. A single
import transaction upserts both layers, keeping repeated imports from
creating duplicate rows. Dates use ISO text and amounts use integer paise.
The importer checks the running bank balance in statement order and uses
the opening balance from `opening_balances` when supplied.

`parties` stores canonical SAP customer and vendor IDs. Invoices reference a
party, while vouchers and bank rows can have a nullable party ID.
`party_aliases` stores name-resolution decisions and `tds_rates` stores
party-specific rates and evidence.

`match_links` holds a unique row per SAP–Tally or Tally–bank pair, with a
voucher-based group ID, match type, confidence and reason. Follow the
voucher ID across both types of link to trace an invoice to the bank.
`match_allocations` uses invoice and voucher foreign keys and stores applied
cash per pair for partial payments and month-end cutoffs. `exceptions`
uses a composite key of source and record ID to allow one flag per record.

## Indexes and their purpose

- Primary keys support source-ID lookups and idempotent upserts.
- SAP, Tally and bank date indexes support period queries. SAP and Tally
  party/date indexes support party-scoped date lookups.
- Bank reference and statement-order indexes support reference lookup and
  ordered balance checks. Tally and bank amount/date expression indexes
  support SQL candidate lookups. The current matchers group candidates in
  Python.
- Match group and endpoint indexes support tracing links and finding records
  with no counterpart.

## Scaling to 50 clients

At 10 lakh transactions per client per month (50 million total), move to
PostgreSQL. Include a tenant ID in source keys, foreign keys and lookup indexes,
and enforce tenant isolation with row-level security. Partition high-volume
tables by accounting month and bulk-load into staging before upserting.
Process tenant and period jobs independently, carrying open invoices and
nearby payment candidates across period boundaries. Use indexed searches by
tenant, party, direction, amount and date, and cap combination searches.
Version each import and publish reports after a successful run so retries
preserve a consistent report. Track candidate counts, runtime and review
rates to identify bottlenecks and changes in match quality.
