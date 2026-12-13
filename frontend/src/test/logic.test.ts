import { friendlyMessage } from "../errors";
import { compare, isMoney, isPositive, isQty, isZero, minus, orderTotal, plain, remaining } from "../decimal";
import { toId } from "../ids";

describe("friendly errors", () => {
  it("rewrites known backend messages into plain language", () => {
    expect(friendlyMessage(409, { error: "Receipt exceeds ordered quantity" })).toMatch(/more than was ordered/);
    expect(friendlyMessage(403, { error: "You cannot approve your own PO" })).toMatch(/another approver/);
    expect(friendlyMessage(401, { detail: "Incorrect email or password" })).toMatch(/Email or password is wrong/);
    expect(friendlyMessage(409, { error: "Another request changed the same data at the same moment; please retry" }))
      .toMatch(/Nothing was saved; please try again/);
    expect(friendlyMessage(409, { error: "Stock moved while the import ran; opening stock must come first. Nothing was saved" }))
      .toMatch(/nothing was saved/);
  });
  it("never leaks raw server text for validation or server errors", () => {
    expect(friendlyMessage(422, { detail: [{ loc: ["body", "lines"], msg: "internal" }] })).toMatch(/check what you entered/);
    const m = friendlyMessage(500, { error: "Traceback (most recent call last)" });
    expect(m).not.toMatch(/Traceback/); expect(m).toMatch(/Nothing was lost/);
  });
  it("covers permission, missing and rate-limit cases", () => {
    expect(friendlyMessage(403, {})).toMatch(/permission/);
    expect(friendlyMessage(404, null)).toMatch(/wasn't found/);
    expect(friendlyMessage(429, {})).toMatch(/Too many/);
  });
  it("says sign-in is briefly unavailable when the server cannot check its limits (503)", () => {
    const m = friendlyMessage(503, { detail: "Temporarily unavailable; try again shortly" });
    expect(m).toBe("This can't be done right now. Please try again in a few minutes.");
  });
});

describe("decimal helpers (string maths, no floats)", () => {
  it("validates quantity (4dp) and money (2dp)", () => {
    expect(isQty("1.2345")).toBe(true); expect(isQty("1.23456")).toBe(false); expect(isQty("abc")).toBe(false); expect(isQty("1e5")).toBe(false);
    expect(isMoney("10.50")).toBe(true); expect(isMoney("10.505")).toBe(false); expect(isMoney("-1")).toBe(false);
    expect(isPositive("0", 4)).toBe(false); expect(isPositive("0.0001", 4)).toBe(true);
  });
  it("totals exactly where floats would drift", () => {
    expect(orderTotal([{ qty: "3", price: "0.10" }, { qty: "3", price: "0.20" }])).toBe("0.90");   // 0.1*3+0.2*3 in floats is 0.9000000000000001
    expect(orderTotal([{ qty: "1.5", price: "10.01" }])).toBe("15.02");
    expect(orderTotal([{ qty: "x", price: "1" }])).toBeNull();
  });
  it("computes what is still due", () => {
    expect(remaining("10.0000", "4.0000")).toBe("6"); expect(remaining("3.5000", "0.0000")).toBe("3.5");
    expect(remaining("10.0000", "10.0000")).toBe("0"); expect(remaining("1.0000", "2.0000")).toBe("0");
  });
});

describe("exact comparisons and differences (strings, never Number())", () => {
  it("compares quantities and money exactly", () => {
    expect(compare("6", "6.0000")).toBe(0); expect(compare("6.0001", "6")).toBe(1); expect(compare("0.1", "0.2")).toBe(-1);
    expect(compare("12345678901234.0001", "12345678901234")).toBe(1);   // beyond a float's 15-16 digits
    expect(compare("x", "1")).toBeNull(); expect(compare("1.00001", "1")).toBeNull();   // over 4 dp is not a quantity
    expect(compare("10.50", "10.5", 2)).toBe(0); expect(compare("10.505", "10", 2)).toBeNull();
  });
  it("knows zero", () => {
    expect(isZero("0")).toBe(true); expect(isZero("0.0000")).toBe(true); expect(isZero("0.0001")).toBe(false);
    expect(isZero("")).toBe(false); expect(isZero("abc")).toBe(false); expect(isZero("0.00", 2)).toBe(true);
  });
  it("subtracts money to the cent", () => {
    expect(minus("100.00", "0.10")).toBe("99.90"); expect(minus("0.30", "0.10")).toBe("0.20");   // 0.3-0.1 is 0.19999999999999998 in floats
    expect(minus("5", "7.25")).toBe("-2.25"); expect(minus("1", "1")).toBe("0.00"); expect(minus("x", "1")).toBeNull();
  });
  it("turns an id from a form or a URL into a number, and refuses anything else", () => {
    expect(toId("7")).toBe(7); expect(toId(undefined)).toBeNaN(); expect(toId("7.5")).toBeNaN(); expect(toId("")).toBeNaN();
    expect(toId("1e3")).toBeNaN(); expect(toId("-1")).toBeNaN();
  });
});

describe("plain language for state errors", () => {
  it("says an order has moved on, whatever its states", () => {
    expect(friendlyMessage(409, { error: "Order is shipped, expected confirmed" }))
      .toBe("This order has already moved on: it is shipped now. Reload the page to see where it is.");
  });
  it("shows quantities without trailing zeros", () => {
    expect(plain("2.0000")).toBe("2"); expect(plain("0.5000")).toBe("0.5"); expect(plain("100")).toBe("100"); expect(plain("10.50")).toBe("10.5");
  });
});
