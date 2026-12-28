/**
 * What the server said when it refused or failed a request, for an error line a person reads.
 * `request()` in api.ts throws "409 Conflict: {body}"; a FastAPI body is `{"detail": ...}`, where the
 * detail is a sentence or, for the model gateway, `{message, error?, policy_decision?: {reasons}}`.
 * Anything else (a body cut short, a network failure) comes back as it was thrown.
 */
export function serverMessage(problem: unknown): string {
  const message = problem instanceof Error ? problem.message : String(problem);
  const answered = /^(\d{3}) [^:]*:\s*([\s\S]*)$/.exec(message);
  if (!answered) return message || "The request failed";
  const status = answered[1];
  let detail: unknown;
  try {
    detail = (JSON.parse(answered[2]) as { detail?: unknown }).detail;
  } catch {
    return message;
  }
  if (typeof detail === "string" && detail) return `${detail} (${status})`;
  if (Array.isArray(detail)) {
    // A validation error: each item names its field and what is wrong with it.
    const parts = detail.map((item) => {
      const entry = item as { loc?: unknown[]; msg?: string };
      const field = Array.isArray(entry.loc) ? entry.loc.filter((part) => part !== "body").join(".") : "";
      return [field, entry.msg].filter(Boolean).join(": ");
    }).filter(Boolean);
    if (parts.length) return `${parts.join("; ")} (${status})`;
  }
  if (detail && typeof detail === "object") {
    const entry = detail as { message?: unknown; error?: unknown; policy_decision?: { reasons?: unknown } };
    const reasons = Array.isArray(entry.policy_decision?.reasons) ? entry.policy_decision.reasons.map(String) : [];
    const parts = [entry.message, entry.error, ...reasons].filter((part): part is string => typeof part === "string" && !!part);
    if (parts.length) return `${parts.join(": ")} (${status})`;
  }
  return message;
}
