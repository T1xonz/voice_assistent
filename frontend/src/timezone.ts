// All product dates use the IANA zone returned by /api/session, not the device zone.
export const deviceTimezone = () => Intl.DateTimeFormat().resolvedOptions().timeZone;
const pad = (value: number) => String(value).padStart(2, "0");

export function zonedParts(value: Date, timezone: string) {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  }).formatToParts(value);
  const part = (name: Intl.DateTimeFormatPartTypes) => Number(parts.find(p => p.type === name)?.value);
  return { year: part("year"), month: part("month"), day: part("day"),
    hour: part("hour"), minute: part("minute"), second: part("second") };
}

export function dateInZone(value: Date, timezone: string): string {
  const p = zonedParts(value, timezone);
  return `${String(p.year).padStart(4, "0")}-${pad(p.month)}-${pad(p.day)}`;
}

export function timeInZone(value: Date, timezone: string): string {
  const p = zonedParts(value, timezone);
  return `${pad(p.hour)}:${pad(p.minute)}`;
}

export function addCalendarDays(day: string, days: number): string {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) throw new Error("Укажите дату.");
  const d = new Date(`${day}T12:00:00Z`);
  if (!Number.isFinite(d.getTime()) || d.toISOString().slice(0, 10) !== day) throw new Error("Проверьте дату.");
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

function wallTimestamp(year: number, month: number, day: number, hour: number, minute: number, second = 0) {
  const d = new Date(0);
  d.setUTCFullYear(year, month - 1, day);
  d.setUTCHours(hour, minute, second, 0);
  return d.getTime();
}

export function instantInZone(day: string, time: string, timezone: string): string {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day) || !/^\d{2}:\d{2}$/.test(time)) throw new Error("Укажите дату и время.");
  const [year, month, date] = day.split("-").map(Number);
  const [hour, minute] = time.split(":").map(Number);
  if (year < 1 || month < 1 || month > 12 || date < 1 || date > 31 || hour > 23 || minute > 59) throw new Error("Проверьте дату и время.");
  const base = wallTimestamp(year, month, date, hour, minute);
  // Inspect offsets around the requested day and verify both sides of a DST transition.
  const offsets = new Set<number>();
  for (let hours = -36; hours <= 36; hours += 6) {
    const sample = base + hours * 3600000;
    const p = zonedParts(new Date(sample), timezone);
    offsets.add(wallTimestamp(p.year, p.month, p.day, p.hour, p.minute, p.second) - sample);
  }
  const candidates = [...offsets].map(offset => new Date(base - offset)).filter(d => {
    const p = zonedParts(d, timezone);
    return p.year === year && p.month === month && p.day === date && p.hour === hour && p.minute === minute && p.second === 0;
  });
  if (candidates.length === 0) throw new Error("Такой даты или местного времени нет. Проверьте перевод часов.");
  if (candidates.length > 1) throw new Error("Это время встречается дважды из-за перевода часов. Выберите другое время.");
  return candidates[0].toISOString();
}
