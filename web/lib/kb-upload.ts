import { MAX_KB_FILE_BYTES } from "@/lib/limits";

/** Why a file cannot be sent at all, or null. Everything else is the API's to decide. Checked in the
 * browser too: a Server Action refuses a body over 1 MB before any of our code runs. */
export function uploadProblem(file: { name: string; size: number }): string | null {
  // The name travels in a header, which holds ASCII only and drops spaces at either end.
  if (!/^[\x20-\x7e]*$/.test(file.name) || file.name !== file.name.trim()) {
    return "This file name cannot be sent. Rename the file using A–Z, digits, spaces, dots, dashes and underscores, with no space at either end.";
  }
  if (file.size > MAX_KB_FILE_BYTES) {
    return `The file is larger than ${MAX_KB_FILE_BYTES.toLocaleString("en-US")} bytes.`;
  }
  return null;
}
