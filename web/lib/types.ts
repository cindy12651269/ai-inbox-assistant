/** What the review API answers (api/app/api). Every string from mail, documents or the model is
 * shown as plain text only (ADR 0026). */

export type DraftRef = { id: string; status: string; urgency: string; guardrail_flags: string[] };

export type Me = { org: { id: string; name: string }; role: string; mail_provider: string };

/** Whether an org has stopped all sending (GET /automation). Version 0: never paused. */
export type Automation = {
  paused: boolean;
  /** A user id: the app stores no names. */
  changed_by: string | null;
  changed_by_you: boolean;
  changed_at: string | null;
  version: number;
  may_resume: boolean;
};

/** The sender of a message, as a contact (GET /messages/{id}/contact). */
export type ContactState = {
  email: string;
  known: boolean;
  consents: string[];
  /** Taken back. "Never asked" is in neither list. */
  revoked: string[];
  opted_out: boolean;
  paused: boolean;
  paused_by: string | null;
  paused_by_you: boolean;
  paused_at: string | null;
};

/** A to-do of the org (GET /tasks). The title is stored masked. */
export type Task = {
  id: string;
  kind: string;
  status: string;
  title: string;
  urgency: string;
  created_at: string;
};

export type KbDocument = { id: string; name: string; created_at: string; chunks: number };

export type KbDocumentPage = { items: KbDocument[]; next_cursor: string | null };

export type KbUpload = {
  id: string;
  name: string;
  outcome: "created" | "replaced" | "unchanged";
  chunks: number;
};

export type AuditRow = {
  id: string;
  created_at: string;
  actor: string;
  action: string;
  entity: string;
  model: string | null;
  tokens: number | null;
  cost_usd: number | null;
  latency_ms: number | null;
  /** Only what the API's allow-list lets through (api/app/domain/audit_view.py). */
  details: Record<string, string | number | boolean | string[]>;
};

export type AuditPage = { items: AuditRow[]; next_cursor: string | null };

export type MessageSummary = {
  id: string;
  sender: string;
  subject: string;
  received_at: string;
  triage_status: string;
  draft: DraftRef | null;
  has_attachments: boolean;
};

export type MessagePage = { items: MessageSummary[]; next_cursor: string | null };

export type MessageDetail = {
  id: string;
  sender: string;
  subject: string;
  body: string;
  received_at: string;
  triage_status: string;
  draft_id: string | null;
  attachments: { filename: string; extraction_id: string | null }[];
};

export type Field = { name: string; value: string | null; confidence: number; page: number | null };

export type Issue = { field: string; problem: string; blocking: boolean };

export type ExtractionSummary = {
  id: string;
  status: string;
  version: number;
  doc_type: string;
  issues: Issue[];
  created_at: string;
};

export type ExtractionPage = { items: ExtractionSummary[]; next_cursor: string | null };

export type ExtractionDetail = ExtractionSummary & {
  fields: Field[];
  original_fields: Field[];
  ocr_engine: string;
  reviewed_by: string | null;
  reviewed_at: string | null;
  rejection_reason: string | null;
  sources: { message_id: string; filename: string }[];
  /** The newest version queued for the customer's webhook; null: none was. */
  delivery: Delivery | null;
  /** null: no accounting program is set up, and there is no invoice. */
  invoicing: {
    /** Whether the program is set up now. */
    here: boolean;
    /** What a person may confirm now; null: nothing. */
    offer: InvoiceValues | null;
    /** The customer can no longer be changed. */
    name_fixed: boolean;
    invoice: Invoice | null;
  } | null;
};

export type InvoiceValues = {
  customer_name: string;
  number: string | null;
  issue_date: string | null;
  due_date: string | null;
  /** Exact, so not a number. */
  total: string;
  currency: string;
};

export type Invoice = {
  id: string;
  /** Of the invoice, not of the extraction. */
  version: number;
  extraction_version: number;
  state: "pending" | "sending" | "synced" | "failed" | "cancelled";
  /** As a person confirmed them. */
  values: InvoiceValues;
  /** Since it was confirmed or tried again. */
  attempts: number;
  last_attempt_at: string | null;
  next_attempt_at: string | null;
  http_status: number | null;
  error_code: string | null;
  /** Its create was begun and had no clear end. */
  may_exist: boolean;
  external_number: string | null;
  /** Only if it is not the confirmed total. */
  external_total: string | null;
  may_try_again: boolean;
};

export type Delivery = {
  id: string;
  /** Of the delivery, not of the extraction. */
  version: number;
  extraction_version: number;
  state: "pending" | "sending" | "delivered" | "failed" | "cancelled";
  /** Since it was queued or sent again. */
  attempts: number;
  last_attempt_at: string | null;
  next_attempt_at: string | null;
  http_status: number | null;
  error_code: string | null;
  /** Never more of the address; null: no webhook is set up now. */
  host: string | null;
  may_send_again: boolean;
};

export type DraftDetail = {
  id: string;
  status: string;
  version: number;
  body: string;
  original_body: string;
  category: string;
  urgency: string;
  model: string;
  guardrail_flags: string[];
  guardrail_reasons: string[];
  cited_passages: { id: string | null; source: string | null; text: string | null }[];
  rejection_reason: string | null;
  reply_subject: string;
  send_error: string | null;
  sent_at: string | null;
  /** A send that waits for the worker. */
  queued_send: {
    request_id: string;
    due_at: string;
    expires_at: string;
    state: "queued" | "overdue" | "expired";
  } | null;
  /** Why it could not leave now, even if Send were pressed; null: nothing known is in the way. */
  send_hold: string | null;
  /** Whether a worker that sends queued replies was seen in the last minutes; null: not asked. */
  send_worker: { running: boolean; seen_at: string | null } | null;
  message: {
    id: string;
    sender: string;
    subject: string;
    body: string;
    received_at: string;
    /** "email", or "form": the address was typed into a web form and cannot be answered here. */
    source: string;
  };
  /** What the customer's CRM was told of the approval; null: nothing was queued. */
  crm: CrmSync | null;
};

export type CrmSync = {
  /** Of the sync, not of the draft. */
  version: number;
  state: "pending" | "syncing" | "synced" | "failed" | "skipped";
  /** Since it was queued or tried again. */
  attempts: number;
  last_attempt_at: string | null;
  next_attempt_at: string | null;
  http_status: number | null;
  /** Of the last attempt, or why it was skipped. */
  error_code: string | null;
  /** False: no CRM is set up now. */
  set_up: boolean;
  may_try_again: boolean;
};

export type Billing = {
  plan: "free" | "pro";
  status: string | null;
  used: number;
  cap: number;
  /** The UTC month, as "2026-12". */
  period: string;
  /** At the cap, the messages that wait for room. */
  waiting: number;
  configured: boolean;
  can_upgrade: boolean;
  can_manage: boolean;
};

export type UsageTotals = {
  calls: number;
  /** An error, or output that could not be used. */
  failed: number;
  /** null: unknown for every one of the calls. */
  tokens: number | null;
  unknown_token_calls: number;
  /** null: unknown for every one of the calls. */
  cost_usd: number | null;
  unknown_cost_calls: number;
  /** A local or baseline model: no call of it has a cost above 0. */
  free: boolean;
};

export type EvalNumber = {
  suite: "classification" | "retrieval" | "citation" | "documents";
  measure: string;
  model: string;
  run_date: string;
  correct: number;
  total: number;
};

export type Usage = {
  /** The UTC month, as "2026-12". */
  month: string;
  current_month: string;
  messages: number;
  cap: number;
  totals: UsageTotals;
  by_model: (UsageTotals & { model: string; kind: "llm" | "embedding" })[];
  by_day: (UsageTotals & { day: string })[];
  evals: EvalNumber[];
};

/** What a contact file says about itself (POST /contacts/import/columns). */
export type ImportColumns = {
  columns: string[];
  /** Field to column position: a suggestion, by name. */
  mapping: Record<string, number>;
  rows: number;
  empty_rows: number;
  timezones: string[];
};

export type ImportCounts = {
  new: number;
  updated: number;
  unchanged: number;
  invalid: number;
  /** Rows with errors that hold a "no" or an opt-out. */
  invalid_asking_to_stop: number;
  gain_consent: number;
  gain_consent_existing: number;
  lose_consent: number;
  lose_consent_new_phone: number;
  newly_opted_out: number;
  kept_opted_out: number;
  yes_ignored: number;
  /** Rows that say yes for a channel the contact took back before. */
  yes_revoked: number;
};

export type ImportRow = {
  row: number;
  outcome: "new" | "updated" | "unchanged";
  email: string;
  name: string | null;
  phone: string | null;
  last_interaction_on: string | null;
  timezone: string;
  consents: string[];
  opted_out: boolean;
  gained: string[];
  lost: string[];
  revoked: string[];
};

export type ImportRowError = {
  row: number;
  /** null: the whole row. */
  column: number | null;
  reason: string;
  asks_to_stop: boolean;
  suggestion: string | null;
};

export type ImportPreview = {
  digest: string;
  counts: ImportCounts;
  empty_rows: number;
  ignored_columns: number[];
  /** The first valid rows, as they would be stored. */
  rows: ImportRow[];
  errors: ImportRowError[];
};

/** The signed-in member's own notices by email. */
export type Notices = {
  configured: boolean;
  invoice: boolean;
  digest: boolean;
  may_have_invoice: boolean;
  /** Where they go: the member's own address. Null while all are off. */
  address: string | null;
  /** The address of this sign-in: where a notice turned on now would go. */
  sign_in_address: string | null;
  digest_hour: number | null;
};
