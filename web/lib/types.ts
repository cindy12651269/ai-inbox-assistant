/** What the review API answers (api/app/api). Every string from mail, documents or the model is
 * shown as plain text only (ADR 0026). */

export type DraftRef = { id: string; status: string; urgency: string; guardrail_flags: string[] };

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
