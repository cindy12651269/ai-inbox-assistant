// One POST to the API: the same bytes, a short list of headers, no redirect and no retry.

export interface Answer {
  status: number;
  contentType: string | null;
  body: Buffer;
}

export async function forward(
  target: URL,
  body: Buffer,
  headers: Record<string, string>,
  timeoutMs: number,
): Promise<Answer> {
  try {
    const response = await fetch(target, {
      method: "POST",
      headers,
      body: new Uint8Array(body),
      redirect: "manual",
      signal: AbortSignal.timeout(timeoutMs),
    });
    // A redirect is a wrong setting, not an answer: the provider is told to try again.
    if (response.status >= 300 && response.status < 400) {
      await response.body?.cancel();
      return failed(502);
    }
    return {
      status: response.status,
      contentType: response.headers.get("content-type"),
      body: Buffer.from(await response.arrayBuffer()),
    };
  } catch (error) {
    return failed(error instanceof Error && error.name === "TimeoutError" ? 504 : 502);
  }
}

function failed(status: 502 | 504): Answer {
  const message = status === 504 ? "the API did not answer in time" : "the API could not be reached";
  return { status, contentType: "application/json", body: Buffer.from(JSON.stringify({ error: message })) };
}
