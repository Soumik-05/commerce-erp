/** Money and quantities as the screens show them (0.2.8b): Indian digit grouping (en-IN), rupees with 2 decimals,
 *  quantities without trailing zeros. Strings in, strings out, exactly: no number ever holds an amount, and the API keeps
 *  full precision. Text that is not a number comes back as it was. */
const NUM = /^(-)?(\d+)(?:\.(\d+))?$/;

/** "1234567" -> "12,34,567": the last three digits, then pairs. */
function group(int: string): string {
  const s = int.replace(/^0+(?=\d)/, "");
  if (s.length <= 3) return s;
  return `${s.slice(0, -3).replace(/\B(?=(\d{2})+$)/g, ",")},${s.slice(-3)}`;
}
const parse = (v: string) => {
  const m = NUM.exec(`${v ?? ""}`.trim());
  if (!m) return null;
  const int = m[2], frac = (m[3] ?? "").replace(/0+$/, "");
  return { negative: !!m[1] && !(/^0+$/.test(int) && frac === ""), int, frac };
};
/** At least 2 decimals; more only when the value has them, so nothing is rounded away. */
const amount = (int: string, frac: string) => `${group(int)}.${frac.padEnd(2, "0")}`;

/** "1700" -> "₹ 1,700.00", "120000" -> "₹ 1,20,000.00", "0" -> "₹ 0.00", "-500" -> "(₹ 500.00)". */
export function inr(v: string): string {
  const p = parse(v);
  if (!p) return v;
  const body = `₹ ${amount(p.int, p.frac)}`;
  return p.negative ? `(${body})` : body;
}

/** An account balance (debits less credits): "500" -> "₹ 500.00 Dr", "-500" -> "₹ 500.00 Cr", zero without either. */
export function drcr(v: string): string {
  const p = parse(v);
  if (!p) return v;
  const zero = /^0+$/.test(p.int) && p.frac === "";
  return `₹ ${amount(p.int, p.frac)}${zero ? "" : p.negative ? " Cr" : " Dr"}`;
}

/** Below zero ("-0.00" is not). */
export const isNegative = (v: string) => parse(v)?.negative ?? false;

/** "10.0000" -> "10", "2.5000" -> "2.5", "125000" -> "1,25,000". */
export function qty(v: string): string {
  const p = parse(v);
  if (!p) return v;
  return `${p.negative ? "-" : ""}${group(p.int)}${p.frac ? `.${p.frac}` : ""}`;
}
