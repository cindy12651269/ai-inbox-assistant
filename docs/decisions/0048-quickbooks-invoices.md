# ADR 0048: A person confirms an invoice, and a worker creates it in a QuickBooks sandbox company

Date: 2027-01-02 · Status: accepted (task 2.14, #29)

- **Builds on:** [ADR 0008](0008-document-storage-and-ocr.md), [ADR 0009](0009-extraction-review.md) and [ADR 0013](0013-reopen-and-download.md) (which extractions are checked), [ADR 0029](0029-background-worker.md) (the worker), [ADR 0042](0042-extraction-webhook.md) (the outbox), [ADR 0034](0034-outlook-provider.md) (the token file)
- **Limits:** [ADR 0039](0039-automation-controls.md) (a pause does not stop this)

## Context

A checked invoice still has to be typed into the accounting program. A wrong or a second invoice there costs more than a missing one, and the program's answer can get lost. Intuit's documentation was read on 2027-01-02; what we rely on is at the top of `app/accounting/quickbooks.py`.

## Decisions

### A person decides

- **Only an extraction of type invoice that is `validated`, `approved` or `corrected`,** with a total and a currency. Amounts are decimals, exact to the cent; a finer one is refused.
- **Nothing is created by itself.** `validated` means that no rule found a doubt, not that a person looked, so here a person always does. Any member may press the button; they see customer, number, dates, total and currency, and the version they saw is checked.
- **Only the customer's name can be changed.** It starts as the document's "vendor", who issued the document and is often not the one who owes it. The dialog says so.

### One row per extraction

- `invoices` holds the confirmed values, because it is the record of what was sent, and the program's ids. Row level security and grants are as on the other tables, without DELETE.
- After a cancelled one, or a failed one of an older version, a person may confirm again. That uses the same row and the same id, so an earlier try is still found.

### Outbox and worker

- **`worker --sync-invoices`,** off by default, one invoice per step: claim, commit, call with no transaction open. Customer id, the start of the create, and the result are each stored before going on.
- **The extraction is read again right before the invoice is sent.** If it changed, the row ends as `cancelled`, unless an earlier try turns out to have made the invoice: then it is `synced`, because it exists.
- **Retries** after 1 min, 5 min, 30 min, 2 h, 6 h and 15 h; the 7th failure makes it `failed`. A clear refusal fails at once. An owner can try again, and may correct the name while no invoice can exist yet.
- A claim left by a crash is taken over after 5 minutes: one job makes several calls of at most 10 seconds.

### No doubles

1. Each create has a **request id** made of our row's id. QuickBooks answers a repeat with the first result.
2. From the first create on, every later try **first looks for an earlier result:** the customer's invoices since then, with our id in the private note. Intuit does not say how long it remembers a request id, so the id alone is not enough.
3. The request id changes only after a clear refusal, so that an old refusal is not answered again.
4. Once a create has begun, the customer is fixed, because that is where the lookup looks.

### Customers

- Matched by exact name. QuickBooks ignores upper and lower case, so we compare again. **An existing customer is never changed.** A new one gets a name, and a currency if the company uses several: no address, no contact data.
- Several matches, a name that differs only in case, or a name that a vendor, an employee or an inactive customer has: the job stops with a code for a person.

### The invoice

- One line with the total, on the item "Services", with tax code `NON`. The document's tax is inside the total and is **not recorded as tax**. If QuickBooks shows another total, the page and the audit log say so.
- **US companies only.** Elsewhere a line needs the company's own tax codes.
- Another currency than the home currency needs multicurrency in the company. We never convert.
- The document's number is sent only if the company uses custom transaction numbers, as Intuit asks. Else QuickBooks numbers it, and the page shows that number. Ours is in the private note.
- Payment by card and bank transfer are off. Only with them can QuickBooks email an invoice by itself.

### The connection

- **Sandbox only.** The production address is not in the code, and a test proves it.
- **`python -m app.cli.quickbooks_auth`,** run by hand, with a checked `state`, `http://localhost:8765/callback` and the scope `com.intuit.quickbooks.accounting`. No page and no route can connect, or read a token.
- **Tokens are in `api/.secrets/quickbooks_token.json`,** for the owner only, replaced atomically. Intuit changes the refresh token, and a second refresh with an old one can end the connection. So a refresh holds a file lock, reads the file again, and stores a late answer too.
- **An ended connection pauses the step** and uses up no attempt. The worker says so once, the page shows it, and it goes on by itself after a new sign-in. `403` is treated the same way.
- Settings for one org, all four or none. The public demo ignores them, has no route, and the worker refuses the flag there.

### Audit

`invoice.confirmed` and `invoice.requeued` (the person), `invoice.attempt`, and the end: `invoice.synced`, `invoice.failed` or `invoice.cancelled`; `invoice.paused` for the connection. Codes, counts and our own ids only.

## Limits

- **A second invoice is still possible** if the answer got lost **and** the lookup does not show the invoice (someone changed its private note or its customer, or deleted it) **and** Intuit has forgotten the request id. Or if someone also types it in by hand, or after a downgrade below `0023`, which drops the record.
- After the 7th lost answer an invoice may exist although the page says "Not created". The page says that too, and trying again looks first.
- The extraction can change in the moment between the last look and the create.
- If a validated extraction is reopened after its invoice was created, QuickBooks is not told. The page says so.
- If the customer's create is lost and the name then corrected, the first customer may stay in QuickBooks without invoices.
- If the computer stops exactly while Intuit sends a new refresh token, the connection can end. Then sign in again.
- The lock works between processes of one computer. Run one connection on one computer.
- 1,000 invoices of one customer since the first try are looked through; with more, the job stops with a code.
- Not tried with a real sandbox company yet. The steps are in [deploy.md](../deploy.md#create-invoices-in-quickbooks-sandbox).
