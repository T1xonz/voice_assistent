import type { EventRecord, EventType, TaskStatus } from "./types";
import type { EventPatch } from "./eventEditing";
import { fetchJson, UnauthorizedError } from "./http";

export { UnauthorizedError } from "./http";
const API_BASE = "/api";

declare global {
  interface Window {
    Telegram?: { WebApp: {
      initData: string;
      colorScheme?: "dark" | "light";
      ready(): void;
      expand(): void;
    } };
  }
}

function authHeaders(): Record<string, string> {
  const initData = window.Telegram?.WebApp.initData;
  if (!initData) throw new UnauthorizedError("Откройте приложение из Telegram");
  return { "X-Telegram-Init-Data": initData };
}

export async function fetchSession(signal?: AbortSignal): Promise<{ timezone: string }> {
  const body = await fetchJson(`${API_BASE}/session`, { headers: authHeaders(), signal }, "Не удалось открыть сессию");
  if (typeof body.timezone !== "string") throw new Error("Сервер не передал часовой пояс");
  new Intl.DateTimeFormat("ru-RU", { timeZone: body.timezone }).format(new Date());
  return { timezone: body.timezone };
}
export interface EventPage { events: EventRecord[]; truncated: boolean; }
function page(body: Record<string, unknown>): EventPage {
  if (!Array.isArray(body.events)) throw new Error("Сервер не подтвердил список записей");
  return { events: body.events as EventRecord[], truncated: body.truncated === true };
}
export async function fetchEvents(start: string, end: string, type: EventType, timezone: string, signal?: AbortSignal): Promise<EventPage> {
  const params = new URLSearchParams({ start_time: start, end_time: end, timezone, event_types: type });
  return page(await fetchJson(`${API_BASE}/events?${params}`, { headers: authHeaders(), signal }, "Не удалось загрузить записи"));
}
export async function searchEvents(query: string, type: EventType, timezone: string, signal?: AbortSignal): Promise<EventPage> {
  const params = new URLSearchParams({ query, timezone, event_types: type, limit: "50" });
  return page(await fetchJson(`${API_BASE}/events/search?${params}`, { headers: authHeaders(), signal }, "Не удалось найти записи"));
}
function recordResult(body: Record<string, unknown>, field: string, id: string): EventRecord {
  const record = body[field];
  if (!record || typeof record !== "object" || !("id" in record) || record.id !== id) throw new Error("Сервер не подтвердил изменение записи");
  return record as EventRecord;
}
export async function updateTaskStatus(id: string, status: TaskStatus): Promise<EventRecord> {
  const result = await fetchJson(`${API_BASE}/tasks/${encodeURIComponent(id)}/status`, {
    method: "PATCH", headers: { ...authHeaders(), "Content-Type": "application/json" }, body: JSON.stringify({ status }),
  }, "Не удалось изменить статус");
  return recordResult(result, "event", id);
}
export async function deleteEvent(id: string, operationId: string): Promise<EventRecord> {
  const result = await fetchJson(`${API_BASE}/events/${encodeURIComponent(id)}`, {
    method: "DELETE", headers: { ...authHeaders(), "X-Action-Id": operationId },
  }, "Не удалось удалить запись");
  return recordResult(result, "deleted", id);
}
export async function updateEvent(id: string, changes: EventPatch, operationId: string, timezone: string): Promise<EventRecord> {
  const params = new URLSearchParams({ timezone });
  const result = await fetchJson(`${API_BASE}/events/${encodeURIComponent(id)}?${params}`, {
    method: "PATCH", headers: { ...authHeaders(), "Content-Type": "application/json", "X-Action-Id": operationId }, body: JSON.stringify(changes),
  }, "Не удалось сохранить изменения");
  return recordResult(result, "updated", id);
}
