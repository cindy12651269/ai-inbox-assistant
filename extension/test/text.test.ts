import assert from "node:assert/strict";
import { test } from "node:test";

import { visible as inMcp } from "../../mcp/src/text.ts";
import { oneLine, visible } from "../src/text.ts";

test("hidden and reordering characters are shown, as in mcp/", () => {
  assert.equal(visible("pay\u200b \u202eevil\u{e0041}\r\nok\tok"), "pay\\u{200b} \\u{202e}evil\\u{e0041}\nok\tok");
  assert.equal(oneLine("Re: a\n\nTo: b"), "Re: a To: b");
  for (let code = 0; code <= 0x10ffff; code++) {
    const text = `a${String.fromCodePoint(code)}b`;
    if (visible(text) !== inMcp(text)) assert.fail(`U+${code.toString(16)} differs from mcp/src/text.ts`);
  }
});
