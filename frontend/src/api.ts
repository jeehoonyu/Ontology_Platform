import { noteNetworkFailure, noteResponse } from "./lib/backendReach";

export type JsonMap = Record<string, unknown>;

async function request(path: string, init: RequestInit = {}): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      credentials: "same-origin",
      headers: {
        ...(init.body && !(init.body instanceof FormData) ? { "content-type": "application/json" } : {}),
        ...(init.headers || {})
      }
    });
  } catch (error) {
    // Every request says whether the backend answered (GOAL_HOME H9): the offline banner reads it.
    noteNetworkFailure(error);
    throw error;
  }
  noteResponse(response.status);
  if (!response.ok) {
    const text = await response.text();
    if (response.status === 401) window.dispatchEvent(new CustomEvent("ontology:authentication-required"));
    throw new Error(`${response.status} ${response.statusText}: ${text.slice(0, 400)}`);
  }
  return response;
}

/** A 403 or 404 from request() ("404 Not Found: …"): the id names nothing this person can open. Takes useAsyncState's message string too. */
export const isNotFound = (error: unknown) =>
  /^(403|404) /.test(typeof error === "string" ? error : error instanceof Error ? error.message : "");

export async function api<T = JsonMap>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await request(path, init);
  const contentType = response.headers.get("content-type") || "";
  if (!contentType.includes("application/json")) {
    return (await response.text()) as T;
  }
  return (await response.json()) as T;
}

/** A JSON body and the `X-Total-Count` the server sent with it, for lists that return a window. */
export async function apiWithTotal<T = JsonMap>(path: string): Promise<{ body: T; total: number | null }> {
  const response = await request(path);
  const header = response.headers.get("x-total-count");
  return { body: (await response.json()) as T, total: header === null || !/^\d+$/.test(header) ? null : Number(header) };
}

export function postJson<T = JsonMap>(path: string, body: unknown): Promise<T> {
  return api<T>(path, { method: "POST", body: JSON.stringify(body) });
}
