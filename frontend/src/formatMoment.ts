import type { EventRecord } from "./types";
import { dateInZone, deviceTimezone } from "./timezone.ts";

export function formatMoment(event: EventRecord, timezone = deviceTimezone()): string {
  const dayFormat = new Intl.DateTimeFormat("ru-RU", { timeZone: timezone, day: "numeric", month: "long", year: "numeric" });
  const timeFormat = new Intl.DateTimeFormat("ru-RU", { timeZone: timezone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  if (event.datetime) {
    const start = new Date(event.datetime);
    if (Number.isNaN(start.getTime())) return "Время не указано";
    const beginning = `${dayFormat.format(start)}, ${timeFormat.format(start)}`;
    if (event.end_time && event.event_type !== "reminder") {
      const end = new Date(event.end_time);
      if (!Number.isNaN(end.getTime())) return dateInZone(start, timezone) === dateInZone(end, timezone)
        ? `${beginning}–${timeFormat.format(end)}`
        : `${beginning} — ${dayFormat.format(end)}, ${timeFormat.format(end)}`;
    }
    return beginning;
  }
  if (event.date) {
    // DATE stays a calendar value, independently of the chosen product or device zone.
    const date = new Date(`${event.date}T12:00:00Z`);
    const dateFormat = new Intl.DateTimeFormat("ru-RU", { timeZone: "UTC", day: "numeric", month: "long", year: "numeric" });
    return Number.isNaN(date.getTime()) ? "Дата не указана" : `${dateFormat.format(date)}, без времени`;
  }
  return "Без срока";
}
