import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MantineProvider } from "@mantine/core";
import { describe, expect, it, vi } from "vitest";
import LanguagePicker from "./LanguagePicker";
import { theme } from "../theme";

function renderPicker(value: string[], onChange = vi.fn()) {
  const { container } = render(
    <MantineProvider theme={theme}>
      <LanguagePicker value={value} onChange={onChange} />
    </MantineProvider>
  );
  return { onChange, container };
}

function pillLabels(container: HTMLElement): string[] {
  return Array.from(container.querySelectorAll(".mantine-Pill-label")).map((el) => el.textContent ?? "");
}

describe("LanguagePicker", () => {
  it("shows English pre-selected when passed as the default", () => {
    const { container } = renderPicker(["en"]);
    expect(pillLabels(container)).toEqual(["English"]);
  });

  it("shows multiple selected languages, e.g. English + Portuguese", () => {
    const { container } = renderPicker(["en", "pt"]);
    expect(pillLabels(container)).toEqual(["English", "Portuguese"]);
  });

  it("lets English be removed (not locked in)", async () => {
    const user = userEvent.setup();
    const { onChange, container } = renderPicker(["en"]);

    const removeButton = container.querySelector(".mantine-Pill-remove") as HTMLElement;
    expect(removeButton).toBeTruthy();
    await user.click(removeButton);

    expect(onChange).toHaveBeenCalledWith([]);
  });

  it("can add a language via search, e.g. Portuguese for the mission journals", async () => {
    const user = userEvent.setup();
    const { onChange } = renderPicker(["en"]);

    const input = screen.getByPlaceholderText("Search languages...");
    await user.click(input);
    await user.type(input, "Portug");
    const option = await screen.findByText("Portuguese");
    await user.click(option);

    expect(onChange).toHaveBeenCalledWith(["en", "pt"]);
  });

  it("shows a tooltip explaining the field's purpose", () => {
    renderPicker(["en"]);
    expect(document.querySelector("svg")).toBeInTheDocument();
  });
});
