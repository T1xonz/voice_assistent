import type { EventRecord } from "./types";
import { dateInZone, deviceTimezone, instantInZone, timeInZone } from "./timezone.ts";

export type ScheduleMode = "none" | "date" | "time";
export interface EventDraft {
  name: string;
  mode: ScheduleMode;
  date: string;
  time: string;
  range: boolean;
  endDate: string;
  endTime: string;
}
export interface EventPatch {
  name?: string;
  date?: string;
  datetime?: string;
  end_time?: string;
  clear_schedule?: boolean;
  clear_end_time?: boolean;
}

export function eventDraft(event: EventRecord, timezone = deviceTimezone()): EventDraft {
  const start = event.datetime ? new Date(event.datetime) : null;
  const end = event.end_time ? new Date(event.end_time) : null;
  const date = event.date ?? dateInZone(start ?? new Date(), timezone);
  return {
    name: event.name,
    mode: start || event.event_type !== "task" ? "time" : event.date ? "date" : "none",
    date, time: start ? timeInZone(start, timezone) : "", range: !!end,
    endDate: end ? dateInZone(end, timezone) : date, endTime: end ? timeInZone(end, timezone) : "",
  };
}

export function localInstant(day: string, time: string, timezone = deviceTimezone()): string {
  return instantInZone(day, time, timezone);
}

export function buildEventPatch(event: EventRecord, draft: EventDraft, timezone = deviceTimezone()): EventPatch {
  const name = draft.name.trim();
  if (!name || name.length > 180) throw new Error("Название должно содержать от 1 до 180 символов.");
  const original = eventDraft(event, timezone);
  const patch: EventPatch = {};
  if (name !== event.name) patch.name = name;
  if (event.event_type !== "task" && draft.mode !== "time") throw new Error("Укажите дату и время записи.");
  if (draft.mode === "none") {
    if (original.mode !== "none") patch.clear_schedule = true;
    return patch;
  }
  if (draft.mode === "date") {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(draft.date)) throw new Error("Укажите дату.");
    const parsed = new Date(`${draft.date}T12:00:00Z`);
    if (!Number.isFinite(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== draft.date) {
      throw new Error("Проверьте дату.");
    }
    if (original.mode !== "date" || draft.date !== original.date) patch.date = draft.date;
    return patch;
  }
  const sameStart = original.mode === "time" && draft.date === original.date && draft.time === original.time;
  const start = sameStart && event.datetime ? event.datetime : localInstant(draft.date, draft.time, timezone);
  if (!sameStart) patch.datetime = start;
  if (draft.range && event.event_type !== "reminder") {
    const sameEnd = original.range && draft.endDate === original.endDate && draft.endTime === original.endTime;
    const end = sameEnd && event.end_time ? event.end_time : localInstant(draft.endDate, draft.endTime, timezone);
    if (new Date(end) <= new Date(start)) throw new Error("Окончание должно быть позже начала.");
    // Passing the displayed end explicitly avoids an implicit duration shift when editing the start.
    if (!sameStart || !sameEnd) patch.end_time = end;
  } else if (event.end_time) patch.clear_end_time = true;
  return patch;
}
