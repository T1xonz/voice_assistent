import assert from "node:assert/strict";
import { test } from "node:test";
import { addCalendarDays, dateInZone, instantInZone } from "../src/timezone.ts";
import { formatMoment } from "../src/formatMoment.ts";

test("calendar dates and display follow product timezone rather than the device", () => {
  const instant = new Date("2026-12-31T22:30:00Z");
  assert.equal(dateInZone(instant,"Europe/Moscow"),"2027-01-01");
  assert.equal(dateInZone(instant,"America/Los_Angeles"),"2026-12-31");
  assert.equal(addCalendarDays("2026-12-31",1),"2027-01-01");
  const record={datetime:instant.toISOString(),event_type:"meeting",end_time:null,date:null};
  assert.match(formatMoment(record,"Europe/Moscow"),/1 января 2027.*01:30/);
});
test("period boundaries include the full local DST day", () => {
  const start = instantInZone("2026-03-08","00:00","America/New_York");
  const end = instantInZone("2026-03-09","00:00","America/New_York");
  assert.equal(new Date(end)-new Date(start),23*3600000);
  const autumn = instantInZone("2026-11-01","00:00","America/New_York");
  const next = instantInZone("2026-11-02","00:00","America/New_York");
  assert.equal(new Date(next)-new Date(autumn),25*3600000);
});
test("explicit timezone rejects nonexistent or ambiguous times regardless of device", () => {
  assert.throws(()=>instantInZone("2026-03-08","02:30","America/New_York"),/времени нет/);
  assert.throws(()=>instantInZone("2026-11-01","01:30","America/New_York"),/дважды/);
  assert.throws(()=>instantInZone("2026-11-02","12:00","not-a-zone"),RangeError);
  assert.throws(()=>addCalendarDays("2026-02-30",1));
});
