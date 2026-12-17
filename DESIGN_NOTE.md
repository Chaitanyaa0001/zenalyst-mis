# Design note

SQLite keeps one row per source ID in each of `sap_invoices`,
`tally_vouchers`, and `bank_lines`. `raw_source_records` keeps the original
CSV fields as JSON by source and ID. The import upserts both layers within one
transaction, normalizes dates to ISO text and amounts to integer paise, and
validates the bank balance chain in statement order. When provided,
`opening_balances` stores the starting bank and book balances.

`parties` uses the SAP customer or vendor ID. Vouchers and bank lines can
reference a party after alias resolution. `party_aliases` and `tds_rates`
store mapping decisions and evidence. `match_links` records each distinct
SAP–Tally or Tally–bank pair with a group ID, reason and confidence. A voucher
and its links share a group ID, following the July key's convention for
multiple vouchers clearing through one bank line. The application supplies
the typed endpoints. `match_allocations` records the cash allocated per
invoice and voucher, supporting partial payments and MIS cutoffs.
`exceptions` allows one flag per source record.

Primary keys support lookups and idempotent import. Posting-date and
party/date indexes support monthly reporting and party-scoped searches.
Bank reference and statement-order indexes support transaction lookup and
statement traversal. Bank and Tally amount/date expression indexes support
SQL candidate lookups where used. The current matchers also build party
buckets in memory. Match group and endpoint indexes support reconciliation
traces and checking whether a source record has a link.

For 50 clients at 1 million transactions each per month, use PostgreSQL
with tenant IDs in keys and access policies. Partition high-volume tables by
period, add tenant-scoped indexes, and bulk-load into staging before upserts.
Run workers by tenant and date window, carrying forward open items and
cross-window candidates. Replace whole-history scans with indexed candidate
queries and bounded searches for combined payments. Publish reports only
after a reconciliation job completes, and track import versions, candidate
counts and review rates to diagnose slow jobs and changes in accuracy.
