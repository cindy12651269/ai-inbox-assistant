// No argument: the MCP server on stdin and stdout. `login`: sign in. Only protocol messages may go
// to stdout, so everything for a person goes to stderr.
import { serveStdio } from "@modelcontextprotocol/server/stdio";

import { Api } from "./api.ts";
import { Session } from "./auth.ts";
import { ConfigError, loadConfig } from "./config.ts";
import { SessionError } from "./errors.ts";
import { Cancelled, login } from "./login.ts";
import { createServer } from "./server.ts";

function stop(message: string): never {
  console.error(message);
  process.exit(1);
}

async function main(args: string[]): Promise<void> {
  if (args.length > 1 || (args.length === 1 && args[0] !== "login")) {
    stop("usage: main.js [login]   (an email or a password is never taken as an argument)");
  }
  const config = loadConfig(process.env);
  if (args[0] === "login") {
    if (!process.stdin.isTTY) stop("login needs a terminal to ask for the password");
    await login(config, { input: process.stdin, output: process.stderr });
    return;
  }
  const api = new Api(config.apiUrl, new Session(config));
  const log = (line: object) => {
    console.error(JSON.stringify(line));
  };
  serveStdio(() => createServer({ api, webUrl: config.webUrl, log }), {
    onerror: (error) => {
      log({ event: "protocol error", name: error.name }); // the message could quote a request
    },
  });
}

try {
  await main(process.argv.slice(2));
} catch (error) {
  if (error instanceof Cancelled) stop("Cancelled. Nothing was saved.");
  if (error instanceof ConfigError || error instanceof SessionError) stop(error.message);
  stop("Unexpected error.");
}
