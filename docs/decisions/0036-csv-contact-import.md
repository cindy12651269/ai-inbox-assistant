# ADR 0036: A CSV import never clears an opt-out, and does only what its preview showed

Date: 2026-12-31 · Status: accepted (plan approved by Cindy's reviewer; task 2.8, #23)

- **Builds on:** [ADR 0035](0035-consent-and-send-rules.md) (the send layer reads what is written here), [ADR 0025](0025-tenant-isolation.md) (row level security)

## Context

An owner uploads a list of contacts with their consent. A mistake here lets the send layer write to someone who said no, for hundreds of people at once.

## Decisions

### Consent

- **An import never clears an opt-out.** An opt-out column can only set one.
- **One column per channel.** `yes y true 1` grants, `no n false 0` revokes, an empty cell or an unmapped column says nothing: no change for a known contact, no consent for a new one. Anything else is a row error.
- **A "yes" for someone who is opted out,** in the same row or before, is not stored. Kept, it would come alive if the opt-out were ever lifted. A "no" is stored.
- **A different phone number drops the SMS, WhatsApp and voice consent** given for the old one, unless the same row grants it again. A "yes" for these channels without any number is a row error.
- **Nothing is dropped silently.** The preview counts contacts that gain consent, lose it, and are newly opted out. Rows with errors that hold a "no" or an opt-out are marked, because that request is not imported either.
- **The owner confirms first,** and only an owner may import: *"The people in this file whose consent says yes agreed to be contacted on that channel."* The audit row names the user and the statement's version, `import-v1`. New words need a new version.

### The file

- **UTF-8 only,** with or without a byte order mark. Another encoding is refused, not guessed: a wrong guess turns names into other names. Comma, semicolon or tab, whichever splits the header into the most columns.
- **500,000 bytes, 2,000 rows, 50 columns, 1,000 characters a cell.** The size is checked while the body arrives.
- **A row with more or fewer cells than the header is an error,** even if the extra ones are empty. An unquoted comma in a name can otherwise move an opt-out's "yes" under a consent.
- **Columns are mapped by exact names;** two that could be the same field are left to the person.
- **Phone numbers start with `+`,** and dates with the year: `03/04/2026` is two dates, and accepting `25/04/2026` would import half a file.
- **An address that is in the file twice is an error on every one of its rows.** Their consents may differ and nothing says which is right.
- **Time zones are exact IANA names** from `available_timezones()`. `ZoneInfo("asia/taipei")` opens a file, so it works on a Mac and then blocks every send on Linux. The owner chooses a zone for new contacts without one; nothing is preselected, because a silent UTC makes quiet hours wrong.
- **Cells that start with `=`, `+`, `-` or `@` are stored as they are** and shown as text. A future CSV export must escape them.

### Preview, then the same thing

- **The server keeps no file.** The import sends it again with the choices and the preview's digest: SHA-256 over the file, the choices, and each contact before and after. If anything differs, nothing is written (409) and the page previews again. So a second click writes nothing.
- **The digest is a header, not a query parameter:** query strings are in access logs, and it is derived from personal data. The file's name is not sent at all.
- **One transaction:** a lock per org, then the contacts in address order (`FOR UPDATE`), then everything is worked out again. Parsing and validation come before any lock.
- **Sends to these contacts wait meanwhile.** Writes go in batches: 2,000 rows hold the locks for about 0.3 s on a local Postgres, and a test fails above 3 s. `lock_timeout` (5 s, for each lock) and `statement_timeout` (10 s) are local to the transaction and cover the org's lock too.
- **An opt-out committed before the locks** makes the result differ: 409. One that comes later waits, then applies. A revocation by an import is seen by the second consent check of ADR 0035.

### What may leave the parser

- The preview goes to the owner who sent the file. Beyond it, only a reason code and the size are recorded.
- **Database errors are replaced,** not passed on. `hide_parameters` does not remove the values Postgres writes into the DETAIL of a violation. Postgres omits them for a role under row level security, as `inbox_app` is, but other roles get them.

### Schema and audit

- Migration `0017` adds `name`, `phone` and `last_interaction_on` to `contacts`, all nullable. Grants and policies cover whole rows and do not change. The code before it runs on the new schema. The downgrade refuses while any of the three holds a value.
- One `contact.import` row with counts, and one `contact.create` or `contact.update` per changed contact with its id, consents and the names of changed fields. A refused import is `contact.import_refused`. The columns and preview calls write nothing.

## Limits

- **Consent taken back before migration `0018` is not known.** Since then a "no" in a file is stored as a revocation, and a later "yes" in a file does not grant that channel again ([ADR 0039](0039-automation-controls.md)). Older revocations look like "never asked", so an old file can still grant them again; the preview counts known contacts that gain consent and says this.
- **Deleting a contact is not built.** Personal data is in `email`, `name`, `phone` and `last_interaction_on`, and in the contact's memories (ADR 0020); audit rows hold ids only. Whoever builds it must keep the address and the opt-out of an opted-out contact, or a later import adds them again with consent.
- `last_interaction_on` is information only. It does not count towards the frequency limit.
- A phone number is not checked to exist, and two contacts may share one.
- A row with the wrong number of cells is searched for a "no" from both ends, which can mark one too many and can still miss one.
