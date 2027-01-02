// Text that somebody else wrote. The same rule as mcp/src/text.ts (test/text.test.ts compares them).

/** Characters that show nothing or reorder what is shown. Left alone, they let a text look like
 * another one. Line breaks and tabs stay. */
const HIDDEN = /(?![\n\t])[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\u034f\u115f\u1160\u3164\uffa0\u{e0000}-\u{e0fff}]/gu;

export function visible(text: string): string {
  return text
    .replaceAll("\r\n", "\n")
    .replace(HIDDEN, (c) => `\\u{${(c.codePointAt(0) ?? 0).toString(16)}}`);
}

/** For a name or a subject: one line, so that it cannot pretend to be the text around it. */
export const oneLine = (text: string): string => visible(text.replace(/\s+/g, " ").trim());

/** As a text box gives it back: without this, an untouched text would count as edited. */
export const boxText = (text: string): string => text.replace(/\r\n?/g, "\n");

/** "send_failed" as "send failed". */
export const words = (value: string): string => value.replaceAll("_", " ");
