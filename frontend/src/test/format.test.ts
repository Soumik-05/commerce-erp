import { addDays, addMonths, day, dayLabel, monthLabel, parseTyped, weekday } from "../dates";
import { drcr, inr, isNegative, qty } from "../format";

describe("money as the screens show it", () => {
  it("has 2 decimals and Indian digit grouping", () => {
    expect(inr("1700")).toBe("₹ 1,700.00");
    expect(inr("120000")).toBe("₹ 1,20,000.00");
    expect(inr("123456789.5")).toBe("₹ 12,34,56,789.50");
    expect(inr("999.99")).toBe("₹ 999.99");
    expect(inr("1000")).toBe("₹ 1,000.00");
    expect(inr("100000.00")).toBe("₹ 1,00,000.00");
  });
  it("never mixes 0 and 0.00", () => {
    for (const zero of ["0", "0.00", "0.0", "-0", "-0.00", "000"]) expect(inr(zero)).toBe("₹ 0.00");
  });
  it("puts negatives in brackets, and hides no decimals it was given", () => {
    expect(inr("-500")).toBe("(₹ 500.00)");
    expect(inr("-120000.5")).toBe("(₹ 1,20,000.50)");
    expect(isNegative("-0.01")).toBe(true);
    expect(isNegative("-0.00")).toBe(false);
    expect(isNegative("5")).toBe(false);
    expect(inr("12.3456")).toBe("₹ 12.3456");               // more than 2 decimals: shown, never rounded away
    expect(inr("12.3400")).toBe("₹ 12.34");
  });
  it("shows account balances as debit or credit", () => {
    expect(drcr("500")).toBe("₹ 500.00 Dr");
    expect(drcr("-500.00")).toBe("₹ 500.00 Cr");
    expect(drcr("-120000")).toBe("₹ 1,20,000.00 Cr");
    expect(drcr("0.00")).toBe("₹ 0.00");
  });
  it("leaves text that is not a number as it is", () => {
    expect(inr("")).toBe("");
    expect(inr("abc")).toBe("abc");
    expect(qty("n/a")).toBe("n/a");
  });
});

describe("quantities as the screens show them", () => {
  it("drops trailing zeros and groups digits", () => {
    expect(qty("10.0000")).toBe("10");
    expect(qty("2.5000")).toBe("2.5");
    expect(qty("0.0000")).toBe("0");
    expect(qty("0")).toBe("0");
    expect(qty("0.1250")).toBe("0.125");
    expect(qty("125000.0000")).toBe("1,25,000");
    expect(qty("1200.75")).toBe("1,200.75");
    expect(qty("-3.5000")).toBe("-3.5");
    expect(qty("-0.0000")).toBe("0");
  });
});

describe("dates as the screens show them", () => {
  it("shows ISO dates as dd-mm-yyyy", () => {
    expect(day("2026-12-14")).toBe("14-12-2026");
    expect(day("2028-02-29")).toBe("29-02-2028");
    expect(day(null)).toBe("");
    expect(day("not a date")).toBe("not a date");
    expect(monthLabel("2026-11")).toBe("November 2026");
    expect(dayLabel({ y: 2026, m: 12, d: 14 })).toBe("Monday 14 December 2026");
  });
  it("reads typed dates, day first", () => {
    expect(parseTyped("14-12-2026")).toBe("2026-12-14");
    expect(parseTyped(" 5/1/2027 ")).toBe("2027-01-05");
    expect(parseTyped("05.01.2027")).toBe("2027-01-05");
    expect(parseTyped("29-02-2028")).toBe("2028-02-29");      // a leap year
    expect(parseTyped("29-02-2100")).toBeNull();               // not one (divisible by 100)
    expect(parseTyped("29-02-2000")).toBe("2000-02-29");      // one again (by 400)
    for (const bad of ["31-02-2026", "29-02-2027", "00-01-2026", "01-13-2026", "31-04-2026", "2026-12-14", "14-12-26", "", "today"])
      expect(parseTyped(bad)).toBeNull();
  });
  it("does calendar arithmetic in whole days and months, whatever the machine's time zone", () => {
    expect(addDays({ y: 2026, m: 12, d: 31 }, 1)).toEqual({ y: 2027, m: 1, d: 1 });
    expect(addDays({ y: 2028, m: 3, d: 1 }, -1)).toEqual({ y: 2028, m: 2, d: 29 });
    expect(addMonths({ y: 2026, m: 1, d: 31 }, 1)).toEqual({ y: 2026, m: 2, d: 28 });   // the month's last day
    expect(addMonths({ y: 2026, m: 12, d: 15 }, 1)).toEqual({ y: 2027, m: 1, d: 15 });
    expect(addMonths({ y: 2026, m: 1, d: 15 }, -12)).toEqual({ y: 2025, m: 1, d: 15 });
    expect(weekday({ y: 2026, m: 12, d: 14 })).toBe(0);      // Monday first
    expect(weekday({ y: 2026, m: 12, d: 20 })).toBe(6);      // Sunday
  });
});
