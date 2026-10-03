import { api, postJson } from "../api";

/**
 * The operational inbox (GOAL_HOME H8a): its own module, so the shell's Notifications row (H8) does
 * not pull Operations' API into the entry. The server counts every match before it cuts, and says,
 * per row, the screen its subject opens on and whether this person may acknowledge it.
 */
export interface InboxNotification {
  id: string;
  project_id: string;
  severity: string;
  title: string;
  message?: string | null;
  source: string;
  subject_type?: string | null;
  subject_id?: string | null;
  status: string;
  created_at: number;
  acknowledged_at?: number | null;
  app_url: string | null;
  can_acknowledge: boolean;
}

export interface InboxPage {
  count: number;
  limit: number;
  total: number;
  unacknowledged: number;
  notifications: InboxNotification[];
}

// The most Operations' inbox lists: the server's ceiling. It says how many there are past it.
export const INBOX_LISTED = 500;
export const listInbox = () => api<InboxPage>(`/ops/inbox?limit=${INBOX_LISTED}`);
export const acknowledgeNotification = (id: string) => postJson<InboxNotification>(`/ops/inbox/${encodeURIComponent(id)}/ack`, {});
