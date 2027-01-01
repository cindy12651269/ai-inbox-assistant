import { formatTime } from "@/lib/format";
import type { Automation, ContactState } from "@/lib/types";

/** The app stores no names: a colleague is the start of the user id that the audit log shows. */
function who(id: string | null, you: boolean): string {
  if (you) return "you";
  return id ? `member ${id.slice(0, 8)}` : "someone";
}

const since = (at: string | null) => (at ? ` since ${formatTime(at)}` : "");

/** For the banner and the control. Null while nothing is paused. */
export function orgPauseText(state: Automation): string | null {
  if (!state.paused) return null;
  const by = who(state.changed_by, state.changed_by_you);
  return `Sending is paused for the whole organization, by ${by},${since(state.changed_at)}.`;
}

export function contactPauseText(contact: ContactState): string | null {
  if (!contact.paused) return null;
  return `Paused by ${who(contact.paused_by, contact.paused_by_you)},${since(contact.paused_at)}.`;
}

export const CHANNELS: Record<string, string> = {
  email: "email",
  sms: "SMS",
  whatsapp: "WhatsApp",
  voice: "voice calls",
};

export const channels = (list: string[]) => list.map((c) => CHANNELS[c] ?? c).join(", ") || "none";
