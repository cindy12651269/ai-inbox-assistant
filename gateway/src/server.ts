import { createServer } from "node:http";

import { createApp } from "./app.ts";
import { ConfigError, loadConfig } from "./config.ts";
import { HEADERS_TIMEOUT_MS, REQUEST_TIMEOUT_MS, UPSTREAM_TIMEOUT_MS } from "./limits.ts";

function start(): void {
  const config = loadConfig(process.env);
  const server = createServer(
    { headersTimeout: HEADERS_TIMEOUT_MS, requestTimeout: REQUEST_TIMEOUT_MS, connectionsCheckingInterval: 1000 },
    createApp(config),
  );
  server.listen(config.port, () => {
    const on = config.providers.map(({ provider }) => provider.name);
    const address = server.address();
    const port = typeof address === "object" && address !== null ? address.port : config.port;
    console.log(JSON.stringify({ event: "listening", port, providers: on }));
  });

  // Requests in progress are finished; one cannot outlast the upstream timeout by much.
  const stop = () => {
    server.close(() => process.exit(0));
    // A kept-alive connection turns idle only after its answer: close it then, not at its timeout.
    setInterval(() => {
      server.closeIdleConnections();
    }, 100).unref();
    setTimeout(() => process.exit(1), UPSTREAM_TIMEOUT_MS + 5000).unref();
  };
  process.once("SIGTERM", stop);
  process.once("SIGINT", stop);
}

try {
  start();
} catch (error) {
  if (!(error instanceof ConfigError)) throw error;
  console.error(`gateway not started: ${error.message}`);
  process.exit(1);
}
