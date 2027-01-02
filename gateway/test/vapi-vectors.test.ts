// The API reads the same file (api/tests/test_voice.py): the two checks cannot drift apart.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { vapi } from "../src/verifiers/vapi.ts";

interface Vector {
  name: string;
  secret: string;
  timestamp: string;
  body: string;
  signature: string;
  now: number;
  valid: boolean;
}

const file = new URL("../../testdata/vapi-signature-vectors.json", import.meta.url);
const { cases } = JSON.parse(readFileSync(file, "utf8")) as { cases: Vector[] };

test("the shared Vapi signature vectors", () => {
  assert.ok(cases.length > 10);
  for (const vector of cases) {
    const headers: Record<string, string> = {
      "x-timestamp": vector.timestamp,
      "x-signature": vector.signature,
    };
    const valid = vapi.verify({
      body: Buffer.from(vector.body),
      header: (name) => headers[name],
      secret: vector.secret,
      publicUrl: "",
      nowSeconds: vector.now,
    });
    assert.equal(valid, vector.valid, vector.name);
  }
});
