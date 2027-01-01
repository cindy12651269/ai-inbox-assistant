// `login`: asks for the email and a hidden password, once, in a terminal. Neither is kept.
import { signIn } from "./auth.ts";
import type { Config } from "./config.ts";

/** What a terminal gives: process.stdin, and process.stderr to write to. */
export interface Terminal {
  input: NodeJS.ReadStream;
  output: NodeJS.WritableStream;
}

export class Cancelled extends Error {}

/** Reads lines key by key, so that a password is never echoed, not even by the terminal itself. */
async function readLines(
  { input, output }: Terminal,
  questions: readonly { prompt: string; hidden: boolean }[],
): Promise<string[]> {
  const answers: string[] = [];
  let typed = "";
  input.setRawMode(true);
  input.setEncoding("utf8");
  output.write(questions[0]?.prompt ?? "");
  try {
    for await (const chunk of input) {
      for (const key of chunk as string) {
        const question = questions[answers.length];
        if (key === "\u0003" || key === "\u0004") throw new Cancelled();
        if (key === "\r" || key === "\n") {
          output.write("\r\n");
          answers.push(typed);
          typed = "";
          if (answers.length === questions.length) return answers;
          output.write(questions[answers.length]?.prompt ?? "");
        } else if (key === "\u007f" || key === "\b") {
          if (typed && !question?.hidden) output.write("\b \b");
          typed = Array.from(typed).slice(0, -1).join("");
        } else if (key >= " ") {
          typed += key;
          if (!question?.hidden) output.write(key);
        }
      }
    }
    throw new Cancelled();
  } finally {
    input.setRawMode(false);
    input.pause();
  }
}

export async function login(config: Config, terminal: Terminal): Promise<void> {
  const [email = "", password = ""] = await readLines(terminal, [
    { prompt: "Email: ", hidden: false },
    { prompt: "Password (not shown): ", hidden: true },
  ]);
  await signIn(config, email.trim(), password);
  terminal.output.write("Signed in. Only a refresh token was saved, readable by you alone.\n");
}
