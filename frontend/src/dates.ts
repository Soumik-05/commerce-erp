/** Dates as the screens show them (dd-mm-yyyy) and as the API keeps them (ISO, yyyy-mm-dd), and the calendar's
 *  arithmetic. Days, months and years are whole numbers made with toId (ids.ts); everything is in UTC, so the machine's
 *  time zone never moves a date, and nothing here reads the machine's clock: "today" is the company's (GET /periods). */
import { toId } from "./ids";

export interface Ymd { y: number; m: number; d: number }   // m: 1-12

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
  "November", "December"];
export const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const whole = (s: string) => toId(s.replace(/^0+(?=\d)/, ""));     // "05" -> 5; "0" -> NaN
const two = (n: number) => `${n}`.padStart(2, "0");

const utc = ({ y, m, d }: Ymd) => new Date(Date.UTC(y, m - 1, d));
const fromUtc = (t: Date): Ymd => ({ y: t.getUTCFullYear(), m: t.getUTCMonth() + 1, d: t.getUTCDate() });
export const daysIn = (y: number, m: number) => new Date(Date.UTC(y, m, 0)).getUTCDate();

const valid = (y: number, m: number, d: number): Ymd | null =>
  y >= 1 && m >= 1 && m <= 12 && d >= 1 && d <= daysIn(y, m) ? { y, m, d } : null;

/** "2026-12-14" -> {y: 2026, m: 12, d: 14}; null if it is not a real date. */
export function fromIso(iso: string | null | undefined): Ymd | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso ?? "");
  return m ? valid(whole(m[1]), whole(m[2]), whole(m[3])) : null;
}
export const toIso = ({ y, m, d }: Ymd) => `${`${y}`.padStart(4, "0")}-${two(m)}-${two(d)}`;

/** An ISO date as dd-mm-yyyy: "2026-12-14" -> "14-12-2026"; empty for none; other text as it is. */
export function day(iso: string | null | undefined): string {
  if (!iso) return "";
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  return m ? `${m[3]}-${m[2]}-${m[1]}` : iso;
}

/** A date typed day first ("14-12-2026", "5/1/2027", "05.01.2027") as ISO; null if it is not a real date. */
export function parseTyped(text: string): string | null {
  const m = /^\s*(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})\s*$/.exec(text);
  const ymd = m && valid(whole(m[3]), whole(m[2]), whole(m[1]));
  return ymd ? toIso(ymd) : null;
}
/** Why a typed date is refused, in words; null if it is a date. */
export function typedProblem(text: string): string | null {
  if (parseTyped(text)) return null;
  return /^\s*\d{1,2}[-/.]\d{1,2}[-/.]\d{4}\s*$/.test(text)
    ? `There is no ${text.trim()}: check the day and the month.`
    : "Enter the date as dd-mm-yyyy, for example 14-12-2026.";
}

/** 0 for Monday ... 6 for Sunday. */
export const weekday = (x: Ymd) => (utc(x).getUTCDay() + 6) % 7;
export const addDays = (x: Ymd, n: number): Ymd => { const t = utc(x); t.setUTCDate(t.getUTCDate() + n); return fromUtc(t); };
/** The same day n months on, or that month's last day if it is shorter. */
export function addMonths(x: Ymd, n: number): Ymd {
  const months = x.y * 12 + (x.m - 1) + n, y = (months - (months % 12)) / 12, m = (months % 12) + 1;
  return { y, m, d: x.d > daysIn(y, m) ? daysIn(y, m) : x.d };
}
export const compareYmd = (a: Ymd, b: Ymd) => (a.y - b.y) || (a.m - b.m) || (a.d - b.d);

export const monthName = (x: { y: number; m: number }) => `${MONTHS[x.m - 1]} ${x.y}`;
/** "2026-11" -> "November 2026". */
export function monthLabel(ym: string): string {
  const m = /^(\d{4})-(\d{2})$/.exec(ym);
  const y = m ? whole(m[1]) : NaN, mo = m ? whole(m[2]) : NaN;
  return mo >= 1 && mo <= 12 ? monthName({ y, m: mo }) : ym;
}
/** "Monday 14 December 2026": a calendar day's name for screen readers. */
export const dayLabel = (x: Ymd) => `${WEEKDAYS[weekday(x)]} ${x.d} ${monthName(x)}`;
