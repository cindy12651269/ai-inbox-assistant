import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

// Email, draft, citation and extracted text are shown as plain text only (ADR 0026).
const NO_RAW_HTML = "Raw HTML is not allowed: render text as text.";

export default defineConfig([
  ...nextVitals,
  ...nextTs,
  {
    rules: {
      "no-restricted-syntax": [
        "error",
        { selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']", message: NO_RAW_HTML },
        { selector: "Property[key.name='dangerouslySetInnerHTML']", message: NO_RAW_HTML },
        { selector: "Property[key.value='dangerouslySetInnerHTML']", message: NO_RAW_HTML },
      ],
    },
  },
  globalIgnores([".next/**", "next-env.d.ts"]),
]);
