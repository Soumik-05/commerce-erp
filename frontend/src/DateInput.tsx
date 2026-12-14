import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import {
  addDays, addMonths, compareYmd, day, dayLabel, daysIn, fromIso, monthName, parseTyped, toIso, typedProblem, weekday,
  WEEKDAYS, type Ymd,
} from "./dates";

interface Props {
  label: string;
  /** ISO date, "" when empty, or null while the typed text is not a date (as onChange last gave it). */
  value: string | null;
  onChange: (iso: string | null) => void;
  required?: boolean;
  /** Earliest and latest days the calendar offers (ISO, inclusive). Typed dates are the form's to check. */
  min?: string;
  max?: string;
  /** The company's today (GET /periods): where the calendar opens when the field is empty. */
  today?: string;
}

/** A date field shown and typed as dd-mm-yyyy whatever the browser's language (0.2.8b), handing the form ISO dates.
 *  Its calendar is a dialog (the WAI-ARIA date picker pattern): arrows move a day or a week, Home and End to the
 *  week's ends, Page Up and Page Down a month (with Shift a year), Enter picks, Escape closes; the focus stays inside
 *  while it is open and goes back to the calendar button after. */
export function DateInput({ label, value, onChange, required, min, max, today }: Props) {
  const id = useId(), hintId = `${id}-hint`, errorId = `${id}-error`, dialogId = `${id}-calendar`;
  const [text, setText] = useState(value ? day(value) : "");
  const [touched, setTouched] = useState(false);
  const [focus, setFocus] = useState<Ymd | null>(null);          // the calendar's focused day; null: closed
  const moveFocus = useRef(false);                                 // put the keyboard focus on that day after rendering
  const opener = useRef<HTMLButtonElement>(null), box = useRef<HTMLDivElement>(null), dialog = useRef<HTMLDivElement>(null);
  const lo = fromIso(min), hi = fromIso(max), todayYmd = fromIso(today);

  // A value set from outside (a default, a reset) shows in the field; a date being typed is left alone.
  useEffect(() => {
    if (value !== null && (parseTyped(text) ?? "") !== value && !(value === "" && text.trim() === "")) setText(value ? day(value) : "");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  useEffect(() => {
    if (focus && moveFocus.current) {
      moveFocus.current = false;
      dialog.current?.querySelector<HTMLButtonElement>('button[data-focus="true"]')?.focus();
    }
  }, [focus]);

  useEffect(() => {
    if (!focus) return;
    const outside = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setFocus(null); };
    document.addEventListener("mousedown", outside);
    return () => document.removeEventListener("mousedown", outside);
  }, [focus]);

  const problem = text.trim() ? typedProblem(text) : null, showError = touched && !!problem;
  const outOfRange = (x: Ymd) => (lo && compareYmd(x, lo) < 0) || (hi && compareYmd(x, hi) > 0);
  const clamp = (x: Ymd) => (lo && compareYmd(x, lo) < 0 ? lo : hi && compareYmd(x, hi) > 0 ? hi : x);
  const start = fromIso(value) ?? fromIso(parseTyped(text)) ?? todayYmd ?? hi ?? lo;
  const close = () => { setFocus(null); opener.current?.focus(); };
  const pick = (x: Ymd) => {
    if (outOfRange(x)) return;
    setText(day(toIso(x)));
    setTouched(false);
    onChange(toIso(x));
    close();
  };
  const onGridKey = (e: KeyboardEvent) => {
    if (!focus) return;
    const step: Record<string, () => Ymd> = {
      ArrowRight: () => addDays(focus, 1), ArrowLeft: () => addDays(focus, -1),
      ArrowDown: () => addDays(focus, 7), ArrowUp: () => addDays(focus, -7),
      Home: () => addDays(focus, -weekday(focus)), End: () => addDays(focus, 6 - weekday(focus)),
      PageDown: () => addMonths(focus, e.shiftKey ? 12 : 1), PageUp: () => addMonths(focus, e.shiftKey ? -12 : -1),
    };
    if (!step[e.key]) return;
    e.preventDefault();
    moveFocus.current = true;
    setFocus(clamp(step[e.key]()));
  };
  const onDialogKey = (e: KeyboardEvent) => {
    if (e.key === "Escape") { e.preventDefault(); close(); return; }
    if (e.key !== "Tab" || !dialog.current) return;
    const stops = [...dialog.current.querySelectorAll<HTMLButtonElement>('button:not([tabindex="-1"])')];
    const first = stops[0], last = stops[stops.length - 1];
    if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    else if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
  };

  const weeks: (Ymd | null)[][] = [];
  if (focus) {
    const first = { y: focus.y, m: focus.m, d: 1 };
    const cells: (Ymd | null)[] = [...Array<null>(weekday(first)).fill(null)];
    for (let d = 1; d <= daysIn(focus.y, focus.m); d++) cells.push({ y: focus.y, m: focus.m, d });
    while (cells.length % 7) cells.push(null);
    for (let i = 0; i < cells.length; i += 7) weeks.push(cells.slice(i, i + 7));
  }
  const chosen = fromIso(value), same = (a: Ymd | null, b: Ymd | null) => !!a && !!b && compareYmd(a, b) === 0;
  const name = label.charAt(0).toLowerCase() + label.slice(1);

  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <div className="date-input" ref={box}>
        <input id={id} type="text" inputMode="numeric" autoComplete="off" placeholder="dd-mm-yyyy" value={text}
          required={required} aria-invalid={showError || undefined}
          aria-describedby={showError ? `${hintId} ${errorId}` : hintId}
          onChange={(e) => { setText(e.target.value); setTouched(false); onChange(e.target.value.trim() ? parseTyped(e.target.value) : ""); }}
          onBlur={() => setTouched(true)} />
        <button ref={opener} type="button" className="calendar-button" aria-label={`Choose ${name} from a calendar`}
          aria-haspopup="dialog" aria-expanded={!!focus} aria-controls={focus ? dialogId : undefined} disabled={!start}
          onClick={() => { if (start) { moveFocus.current = true; setFocus(clamp(start)); } }}>
          <span aria-hidden="true">📅</span>
        </button>
        {focus && (
          <div id={dialogId} ref={dialog} className="calendar" role="dialog" aria-modal="true" aria-label={`${label}: choose a date`}
            onKeyDown={onDialogKey}>
            <div className="calendar-head">
              <button type="button" aria-label="Previous month" onClick={() => setFocus(addMonths(focus, -1))}>‹</button>
              <h2 aria-live="polite">{monthName(focus)}</h2>
              <button type="button" aria-label="Next month" onClick={() => setFocus(addMonths(focus, 1))}>›</button>
            </div>
            <table role="grid" aria-label={monthName(focus)} onKeyDown={onGridKey}>
              <thead><tr>{WEEKDAYS.map((w) => <th key={w} scope="col" abbr={w}>{w.slice(0, 2)}</th>)}</tr></thead>
              <tbody>{weeks.map((week, i) => (
                <tr key={i}>{week.map((x, j) => x ? (
                  <td key={j} role="gridcell" aria-selected={same(x, chosen)}>
                    <button type="button" tabIndex={same(x, focus) ? 0 : -1} data-focus={same(x, focus) || undefined}
                      aria-label={dayLabel(x)} aria-current={same(x, todayYmd) ? "date" : undefined}
                      aria-disabled={outOfRange(x) || undefined} onClick={() => pick(x)}>{x.d}</button>
                  </td>
                ) : <td key={j} />)}</tr>
              ))}</tbody>
            </table>
            <button type="button" onClick={close}>Cancel</button>
          </div>
        )}
      </div>
      <span id={hintId} className="hint">dd-mm-yyyy</span>
      {showError && <span id={errorId} className="field-error">{problem}</span>}
    </div>
  );
}
