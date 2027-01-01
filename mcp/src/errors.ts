// What a person or a model is told. Fixed texts: nothing from an answer, a token or an address.
const SESSION = {
  login: 'Not signed in, or the sign-in has expired. Run "login" again in a terminal (mcp/README.md).',
  unsafe: 'The saved sign-in can be read by other users of this computer. Run "login" again in a terminal.',
  busy: "Another process is renewing the sign-in. Try again.",
  unavailable: "The sign-in service cannot be reached. Try again later.",
  refused: "The email or the password is wrong, or this account cannot sign in with a password.",
} as const;

export class SessionError extends Error {
  readonly reason: keyof typeof SESSION;

  constructor(reason: keyof typeof SESSION) {
    super(SESSION[reason]);
    this.reason = reason;
  }
}

export class ApiError extends Error {
  /** 0: no answer. */
  readonly status: number;

  constructor(status: number) {
    super(ApiError.#text(status));
    this.status = status;
  }

  static #text(status: number): string {
    if (status === 403) return "This account belongs to no organization, or may not do this.";
    if (status === 404) return "Not found in your organization.";
    if (status === 409) return "Refused: it changed meanwhile, or its current state does not allow this.";
    if (status === 422) return "The API refused the input.";
    if (status === 0) return "The API cannot be reached. Is it running?";
    return "The API could not answer. Try again later.";
  }
}
