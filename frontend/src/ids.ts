/** A record id from a form field or the URL, as the API takes it: a positive whole number, otherwise NaN (the API then
 *  answers 404 or 422). The only place that makes a number from text: money and quantities stay strings (decimal.ts). */
export const toId = (v: string | undefined | null): number => (v && /^[1-9]\d{0,15}$/.test(v) ? Number(v) : NaN);
