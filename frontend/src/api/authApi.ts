import { api, postJson } from "../api";

export interface AuthSession {
  authenticated: boolean;
  principal_id: string;
  display_name: string;
  email?: string | null;
  roles: string[];
  permissions: string[];
  /** The projects the caller may reach; `*` is every project. */
  project_ids?: string[];
  auth_mode: "local" | "oidc";
}

/** As the server's `_platform_administrator`: `administer` (or every permission) across every project. */
export const isPlatformAdministrator = (session: AuthSession | null | undefined) =>
  !!session && (session.permissions.includes("*") || session.permissions.includes("administer"))
    && (session.project_ids || []).includes("*");

export function getAuthSession(): Promise<AuthSession> {
  return api<AuthSession>("/auth/session");
}

/** `ended` is how many sessions the server deleted: none when the request carried no live one. */
export function logout(allSessions = false): Promise<{ authenticated: boolean; ended?: number }> {
  return postJson<{ authenticated: boolean; ended?: number }>("/auth/logout", { all_sessions: allSessions });
}
