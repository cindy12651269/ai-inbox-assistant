import { formatTime, words } from "@/lib/format";
import type { CrmSync } from "@/lib/types";

const REASONS: Record<string, string> = {
  timeout: "no answer within 10 seconds",
  connect_failed: "no connection",
  network_error: "the connection broke",
  bad_answer: "an answer that could not be read",
  worker_stopped: "the worker stopped during it",
};

const SKIPPED: Record<string, string> = {
  automated_address: "the sender is an automatic address, not a person",
  no_address: "the sender has no usable email address",
  not_approved: "the draft is not approved",
};

/** What the CRM was told of this approval. */
export function crmText(crm: CrmSync): string {
  switch (crm.state) {
    case "pending":
      if (crm.attempts === 0) {
        return "Waiting to be synced. It happens only while a worker that syncs the CRM is running.";
      }
      return `Not synced yet. It is tried again${
        crm.next_attempt_at ? ` after ${formatTime(crm.next_attempt_at)}` : ""
      }.`;
    case "syncing":
      return "Being synced now.";
    case "synced":
      return "Synced: the contact, the approval and the tasks that were open.";
    case "failed":
      return "Not synced: every attempt failed, and it is not tried again by itself.";
    case "skipped":
      return `Not synced: ${SKIPPED[crm.error_code ?? ""] ?? "there is nobody to sync"}.`;
  }
}

/** "Attempts: 2 · last 2027-01-02 10:00 UTC (HTTP 500)" */
export function crmAttempts(crm: CrmSync): string {
  const { attempts, last_attempt_at: last, http_status: status, error_code: error } = crm;
  const reason = crm.state === "skipped" ? null : error && (REASONS[error] ?? words(error));
  const why = status !== null ? `HTTP ${status}` : reason;
  return `Attempts: ${attempts}${last ? ` · last ${formatTime(last)}` : ""}${why ? ` (${why})` : ""}`;
}
