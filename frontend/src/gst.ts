/** GST input checks and display for the screens (roadmap 1.4). The server checks again and computes every tax amount:
 *  nothing here calculates tax. */
import { compare, isMoney, plain } from "./decimal";

/** A rate is data, not a slab: any percentage from 0 to 40 with at most 2 decimals. */
export const isGstRate = (v: string) => isMoney(v) && compare(v, "40", 2) !== 1;
/** An HSN (or SAC) code: 4, 6 or 8 digits. */
export const isHsn = (v: string) => /^(?:\d{4}|\d{6}|\d{8})$/.test(v);
/** A GSTIN as typed, upper case without spaces (the server checks its format and check character). */
export const normaliseGstin = (v: string) => v.replace(/\s+/g, "").toUpperCase();
/** "18.00" as "18%", "0.25" as "0.25%". */
export const rate = (v: string) => `${plain(v)}%`;
