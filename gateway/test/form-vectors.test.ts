// The API reads the same file (api/tests/test_intake.py): the two checks cannot drift apart.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { form } from "../src/verifiers/form.ts";

interface Vector {
  name: string;
  secret: string;
  timestamp: string;
  body: string;
  signature: string;
  now: number;
  valid: boolean;
}

const file = new URL("../../testdata/form-signature-vectors.json", import.meta.url);
const { cases } = JSON.parse(readFileSync(file, "utf8")) as { cases: Vector[] };

test("the shared form signature vectors", () => {
  assert.ok(cases.length > 10);
  for (const vector of cases) {
    const headers: Record<string, string> = {
      "x-form-timestamp": vector.timestamp,
      "x-form-signature": vector.signature,
    };
    const valid = form.verify({
      body: Buffer.from(vector.body),
      header: (name) => headers[name],
      secret: vector.secret,
      publicUrl: "",
      nowSeconds: vector.now,
    });
    assert.equal(valid, vector.valid, vector.name);
  }
});
