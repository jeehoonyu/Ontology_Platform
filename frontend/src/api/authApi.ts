import { api, postJson } from "../api";

export interface AuthSession {
  authenticated: boolean;
  principal_id: string;
  display_name: string;
  email?: string | null;
  roles: string[];
  permissions: string[];
  auth_mode: "local" | "oidc";
}

export function getAuthSession(): Promise<AuthSession> {
  return api<AuthSession>("/auth/session");
}

/** `ended` is how many sessions the server deleted: none when the request carried no live one. */
export function logout(allSessions = false): Promise<{ authenticated: boolean; ended?: number }> {
  return postJson<{ authenticated: boolean; ended?: number }>("/auth/logout", { all_sessions: allSessions });
}
