import { formatTime, words } from "@/lib/format";
import type { Delivery, ExtractionDetail } from "@/lib/types";

const ERRORS: Record<string, string> = {
  timeout: "no answer within 10 seconds",
  connect_failed: "no connection",
  network_error: "the connection broke",
  worker_stopped: "the worker stopped during it, so it may have arrived",
};

/** Where the delivery stands. */
export function deliveryText(delivery: Delivery): string {
  switch (delivery.state) {
    case "pending":
      if (delivery.attempts === 0) {
        return "Waiting to be sent. It leaves only while a worker that pushes extractions is running.";
      }
      return `Not delivered yet. It is tried again${
        delivery.next_attempt_at ? ` after ${formatTime(delivery.next_attempt_at)}` : ""
      }.`;
    case "sending":
      return "Being sent now.";
    case "delivered":
      return "Delivered.";
    case "failed":
      return "Not delivered: every attempt failed, and it is not tried again by itself.";
    case "cancelled":
      return "Not sent: the extraction was changed first.";
  }
}

/** "Attempts: 2 · last 2027-01-02 10:00 UTC (HTTP 500)" */
export function attemptsText(delivery: Delivery): string {
  const { attempts, last_attempt_at: last, http_status: status, error_code: error } = delivery;
  const why = status !== null ? `HTTP ${status}` : error && (ERRORS[error] ?? words(error));
  return `Attempts: ${attempts}${last ? ` · last ${formatTime(last)}` : ""}${why ? ` (${why})` : ""}`;
}

/** Said when the receiver holds a version that is no longer the decision here. */
export function outdatedText(
  delivery: Delivery,
  extraction: Pick<ExtractionDetail, "version">,
): string | null {
  if (delivery.extraction_version === extraction.version || delivery.state !== "delivered") return null;
  return "The extraction was reopened after that. The receiver is not told until it is approved or corrected again.";
}
