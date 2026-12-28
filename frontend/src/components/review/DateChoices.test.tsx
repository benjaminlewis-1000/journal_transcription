import { MantineProvider } from "@mantine/core";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { DateCandidate, DateMarker } from "../../api/client";
import { theme } from "../../theme";
import { DateChoices, dateChipLook } from "./DateChoices";
import { ChoiceSize } from "./FlagChoices";

const HIGH: DateCandidate = { line_n: 1, raw: "March 25, 2010", iso: "2010-03-25", confidence: "high", ambiguous_isos: null, weekday_note: null };
const AMBIGUOUS: DateCandidate = {
  line_n: 1,
  raw: "03/04/10",
  iso: null,
  confidence: "ambiguous",
  ambiguous_isos: ["2010-03-04", "2010-04-03"],
  weekday_note: null,
};
const MARKER: DateMarker = { id: "m1", line_n: 1, date: "2010-03-25", raw_text: "March 25, 2010" };

function show(size: ChoiceSize, marker: DateMarker | null, candidate: DateCandidate | null) {
  const calls = { onConfirm: vi.fn(), onRemove: vi.fn(), onDismiss: vi.fn(), onDone: vi.fn() };
  render(
    <MantineProvider theme={theme}>
      <DateChoices size={size} marker={marker} candidate={candidate} {...calls} />
    </MantineProvider>
  );
  const box = document.querySelector('input[type="date"]') as HTMLInputElement;
  return { ...calls, box };
}

describe.each<ChoiceSize>(["xs", "md"])("DateChoices at size %s", (size) => {
  it("confirms a detected date, saying where it was found", async () => {
    const { onConfirm, onDone, box } = show(size, null, HIGH);
    expect(screen.getByText('Detected from "March 25, 2010"')).toBeInTheDocument();
    expect(box).toHaveValue("2010-03-25");
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(onConfirm).toHaveBeenCalledWith("2010-03-25", "March 25, 2010");
    expect(onDone).toHaveBeenCalled();
  });

  it("confirms a corrected date in place of the detected one", async () => {
    const { onConfirm, box } = show(size, null, HIGH);
    fireEvent.change(box, { target: { value: "2010-03-26" } });
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(onConfirm).toHaveBeenCalledWith("2010-03-26", "March 25, 2010");
  });

  it("shows a weekday that doesn't match", () => {
    show(size, null, { ...HIGH, weekday_note: "March 25, 2010 was a Thursday" });
    expect(screen.getByText("⚠ March 25, 2010 was a Thursday")).toBeInTheDocument();
  });

  it("offers each reading of an ambiguous date, and confirms the one picked", async () => {
    const { onConfirm, onDone, box } = show(size, null, AMBIGUOUS);
    expect(box).toHaveValue("");
    await userEvent.click(screen.getByRole("button", { name: "2010-04-03" }));
    expect(onConfirm).toHaveBeenCalledWith("2010-04-03", "03/04/10");
    expect(onDone).toHaveBeenCalled();
  });

  it("does nothing on Confirm with no date in the box", async () => {
    const { onConfirm, onDone } = show(size, null, AMBIGUOUS);
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(onConfirm).not.toHaveBeenCalled();
    expect(onDone).not.toHaveBeenCalled();
  });

  it("says a detected date isn't one", async () => {
    const { onDismiss, onDone } = show(size, null, HIGH);
    await userEvent.click(screen.getByRole("button", { name: "Not a date" }));
    expect(onDismiss).toHaveBeenCalled();
    expect(onDone).toHaveBeenCalled();
  });

  it("updates or removes a confirmed date, keeping the words it was read from", async () => {
    // Still detected on its line, but confirmed: what was detected no longer matters.
    const { onConfirm, onRemove, onDone, box } = show(size, MARKER, { ...HIGH, iso: "2010-03-24", weekday_note: "wrong weekday" });
    expect(box).toHaveValue("2010-03-25");
    expect(screen.queryByRole("button", { name: "Not a date" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Detected from/)).not.toBeInTheDocument();
    expect(screen.queryByText(/wrong weekday/)).not.toBeInTheDocument();
    fireEvent.change(box, { target: { value: "2010-03-27" } });
    await userEvent.click(screen.getByRole("button", { name: "Update" }));
    expect(onConfirm).toHaveBeenCalledWith("2010-03-27", "March 25, 2010");
    await userEvent.click(screen.getByRole("button", { name: "Remove marker" }));
    expect(onRemove).toHaveBeenCalled();
    expect(onDone).toHaveBeenCalledTimes(2);
  });

  it("keeps a confirmed date's own words when nothing is detected on its line any more", async () => {
    const { onConfirm, box } = show(size, { ...MARKER, raw_text: "25 de março" }, null);
    fireEvent.change(box, { target: { value: "2010-03-26" } });
    await userEvent.click(screen.getByRole("button", { name: "Update" }));
    expect(onConfirm).toHaveBeenCalledWith("2010-03-26", "25 de março");
  });

  it("puts a date by hand on a line with none detected", async () => {
    const { onConfirm, box } = show(size, null, null);
    expect(box).toHaveValue("");
    expect(screen.queryByText(/Detected from/)).not.toBeInTheDocument();
    fireEvent.change(box, { target: { value: "2010-05-01" } });
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    expect(onConfirm).toHaveBeenCalledWith("2010-05-01", null);
  });
});

describe("dateChipLook", () => {
  it("says at a glance whether a line's date is confirmed, detected, doubtful or missing", () => {
    expect(dateChipLook(MARKER, HIGH)).toEqual({ color: "green", label: "2010-03-25", variant: "filled", faint: false });
    expect(dateChipLook(null, HIGH)).toEqual({ color: "blue", label: "2010-03-25", variant: "dot", faint: false });
    expect(dateChipLook(null, AMBIGUOUS)).toEqual({ color: "orange", label: "date?", variant: "dot", faint: false });
    expect(dateChipLook(null, { ...HIGH, weekday_note: "x" }).color).toBe("orange");
    expect(dateChipLook(null, null)).toEqual({ color: "gray", label: "+ date", variant: "outline", faint: true });
  });
});
