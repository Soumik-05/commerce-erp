import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { DateInput } from "../DateInput";

/** The field in a form, showing what it hands to the form ("" empty, null not a date). */
function Harness({ initial = "", max, today = "2026-12-14" }: { initial?: string; max?: string; today?: string }) {
  const [v, setV] = useState<string | null>(initial);
  return (
    <form>
      <DateInput label="Bill date" value={v} onChange={setV} max={max} today={today} />
      <output data-testid="value">{v === null ? "invalid" : v}</output>
      <button type="button">Elsewhere</button>
    </form>
  );
}
const value = () => screen.getByTestId("value").textContent;

describe("the dd-mm-yyyy date field", () => {
  it("is labelled, says its format, and takes typed dates", async () => {
    render(<Harness />);
    const field = screen.getByLabelText("Bill date");
    expect(field).toHaveAccessibleDescription(/dd-mm-yyyy/);
    await userEvent.type(field, "05-12-2026");
    expect(value()).toBe("2026-12-05");
    await userEvent.clear(field);
    await userEvent.type(field, "7/1/2027");
    expect(value()).toBe("2027-01-07");
    await userEvent.clear(field);
    expect(value()).toBe("");
  });

  it("shows a date it is given as dd-mm-yyyy", () => {
    render(<Harness initial="2026-12-14" />);
    expect(screen.getByLabelText("Bill date")).toHaveValue("14-12-2026");
  });

  it("refuses dates that do not exist, and says why when the person moves on", async () => {
    render(<Harness />);
    const field = screen.getByLabelText("Bill date");
    await userEvent.type(field, "31-02-2026");
    expect(value()).toBe("invalid");
    expect(field).not.toHaveAttribute("aria-invalid", "true");           // not while still typing
    await userEvent.tab();
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(field).toHaveAccessibleDescription(/There is no 31-02-2026/);
    await userEvent.clear(field);
    await userEvent.type(field, "next week");
    await userEvent.tab();
    expect(field).toHaveAccessibleDescription(/Enter the date as dd-mm-yyyy, for example 14-12-2026/);
    await userEvent.clear(field);
    await userEvent.type(field, "29-02-2028");
    expect(value()).toBe("2028-02-29");
    expect(field).not.toHaveAttribute("aria-invalid", "true");
  });

  it("opens a calendar at the chosen date, and a click picks a day", async () => {
    render(<Harness initial="2026-12-14" />);
    const open = screen.getByRole("button", { name: "Choose bill date from a calendar" });
    expect(open).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(open);
    const dialog = screen.getByRole("dialog", { name: "Bill date: choose a date" });
    expect(dialog).toHaveTextContent("December 2026");
    expect(screen.getByRole("button", { name: "Monday 14 December 2026" })).toHaveFocus();
    expect(screen.getByRole("gridcell", { selected: true })).toHaveTextContent("14");
    await userEvent.click(screen.getByRole("button", { name: "Next month" }));
    expect(dialog).toHaveTextContent("January 2027");
    await userEvent.click(screen.getByRole("button", { name: "Friday 8 January 2027" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByLabelText("Bill date")).toHaveValue("08-01-2027");
    expect(value()).toBe("2027-01-08");
    expect(open).toHaveFocus();                                           // back where the person was
  });

  it("works from the keyboard alone", async () => {
    render(<Harness />);
    await userEvent.tab();                                                // the text field
    await userEvent.tab();                                                // the calendar button
    expect(screen.getByRole("button", { name: "Choose bill date from a calendar" })).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(screen.getByRole("button", { name: "Monday 14 December 2026" })).toHaveFocus();  // the company's today
    await userEvent.keyboard("{ArrowRight}{ArrowDown}");                  // +1 day, +1 week
    expect(screen.getByRole("button", { name: "Tuesday 22 December 2026" })).toHaveFocus();
    await userEvent.keyboard("{ArrowLeft}{ArrowUp}");
    expect(screen.getByRole("button", { name: "Monday 14 December 2026" })).toHaveFocus();
    await userEvent.keyboard("{End}");
    expect(screen.getByRole("button", { name: "Sunday 20 December 2026" })).toHaveFocus();
    await userEvent.keyboard("{Home}");
    expect(screen.getByRole("button", { name: "Monday 14 December 2026" })).toHaveFocus();
    await userEvent.keyboard("{PageDown}");                               // a month on
    expect(screen.getByRole("dialog")).toHaveTextContent("January 2027");
    expect(screen.getByRole("button", { name: "Thursday 14 January 2027" })).toHaveFocus();
    await userEvent.keyboard("{Shift>}{PageUp}{/Shift}");                 // a year back
    expect(screen.getByRole("button", { name: "Wednesday 14 January 2026" })).toHaveFocus();
    await userEvent.keyboard("{Escape}");                                 // closes, changing nothing
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(value()).toBe("");
    expect(screen.getByRole("button", { name: "Choose bill date from a calendar" })).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    await userEvent.keyboard("{ArrowDown}{Enter}");                       // pick 21-12-2026 with Enter
    expect(value()).toBe("2026-12-21");
    expect(screen.getByLabelText("Bill date")).toHaveValue("21-12-2026");
  });

  it("keeps the focus inside the open calendar", async () => {
    render(<Harness initial="2026-12-14" />);
    await userEvent.click(screen.getByRole("button", { name: "Choose bill date from a calendar" }));
    const day = screen.getByRole("button", { name: "Monday 14 December 2026" });
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Previous month" })).toHaveFocus();   // round again, not out
    await userEvent.tab({ shift: true });
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
    await userEvent.tab({ shift: true });
    expect(day).toHaveFocus();
  });

  it("does not pick days after the latest allowed", async () => {
    render(<Harness max="2026-12-14" />);
    await userEvent.click(screen.getByRole("button", { name: "Choose bill date from a calendar" }));
    const later = screen.getByRole("button", { name: "Tuesday 15 December 2026" });
    expect(later).toHaveAttribute("aria-disabled", "true");
    await userEvent.click(later);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(value()).toBe("");
    await userEvent.keyboard("{ArrowRight}");                             // the keys stop at the last allowed day
    expect(screen.getByRole("button", { name: "Monday 14 December 2026" })).toHaveFocus();
  });

  it("closes when the person clicks outside it", async () => {
    render(<Harness />);
    await userEvent.click(screen.getByRole("button", { name: "Choose bill date from a calendar" }));
    await userEvent.click(screen.getByRole("button", { name: "Elsewhere" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
