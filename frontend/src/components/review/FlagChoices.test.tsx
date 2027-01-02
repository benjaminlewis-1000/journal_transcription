import { MantineProvider } from "@mantine/core";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ReviewFlag } from "../../api/client";
import { theme } from "../../theme";
import { ChoiceSize, FLAG_COLOR, FlagChoices, flagGroupColor, flagShowsStruck } from "./FlagChoices";

function flag(overrides: Partial<ReviewFlag> = {}): ReviewFlag {
  return {
    id: "f1",
    line: 1,
    text: "mole",
    alts: ["male", "mule"],
    reason: "smudged",
    status: "open",
    kind: "uncertain",
    lang: null,
    bbox: null,
    bbox_approx: false,
    ...overrides,
  };
}

function show(props: Partial<Parameters<typeof FlagChoices>[0]> & { flags: ReviewFlag[] }) {
  const onResolve = vi.fn();
  render(
    <MantineProvider theme={theme}>
      <FlagChoices isOpen lineText={props.flags[0].text} onResolve={onResolve} {...props} />
    </MantineProvider>
  );
  return onResolve;
}

// The replacement box (the language search is a text box too).
function replacementBox(): HTMLElement | undefined {
  return screen.queryAllByRole("textbox").find((el) => el.getAttribute("placeholder") !== "Search language...");
}

// The computer's size and the phone's: the same choices either way.
describe.each<ChoiceSize>(["xs", "md"])("FlagChoices at size %s", (size) => {
  it("shows each flag's reason under its kind", () => {
    show({
      size,
      flags: [
        flag({ id: "a", kind: "uncertain", reason: "smudged" }),
        flag({ id: "b", kind: "awkward", reason: "odd wording" }),
        flag({ id: "c", kind: "non_english", lang: "pt", reason: "ignored" }),
        flag({ id: "d", kind: "non_english", lang: null }),
      ],
    });
    expect(screen.getByText("Uncertain: smudged")).toBeInTheDocument();
    expect(screen.getByText("Reads awkwardly: odd wording")).toBeInTheDocument();
    expect(screen.getByText("Non-English: Portuguese")).toBeInTheDocument();
    expect(screen.getByText("Detected as non-English (tag removed)")).toBeInTheDocument();
  });

  it("accepts the reading as it is when the box is left alone", async () => {
    const onResolve = show({ size, flags: [flag()] });
    await userEvent.click(screen.getByRole("button", { name: "Accept as-is" }));
    expect(onResolve).toHaveBeenCalledWith(null);
  });

  it("puts a picked alternative in the box, and uses it only when asked", async () => {
    const onResolve = show({ size, flags: [flag()] });
    await userEvent.click(screen.getByRole("button", { name: "mule" }));
    expect(onResolve).not.toHaveBeenCalled();
    expect(replacementBox()).toHaveValue("mule");
    await userEvent.click(screen.getByRole("button", { name: "Use this" }));
    expect(onResolve).toHaveBeenCalledWith("mule");
  });

  it("uses a typed replacement, by button or by Enter", async () => {
    const onResolve = show({ size, flags: [flag()] });
    const box = replacementBox()!;
    await userEvent.clear(box);
    await userEvent.type(box, "mile{Enter}");
    expect(onResolve).toHaveBeenLastCalledWith("mile");
    await userEvent.click(screen.getByRole("button", { name: "Use this" }));
    expect(onResolve).toHaveBeenLastCalledWith("mile");
  });

  it("starts the box from what's in the line, which can differ from the flag's own text", () => {
    show({ size, flags: [flag({ text: "mole" })], lineText: "male" });
    expect(replacementBox()).toHaveValue("male");
  });

  it("offers every member's reading and alternatives for a group, once each", () => {
    show({
      size,
      flags: [flag({ id: "a", text: "Funnel Singing", alts: ["Fennel Singing"] }), flag({ id: "b", text: "Fennel Singing", alts: ["Fennel Signing"] })],
    });
    for (const name of ["Funnel Singing", "Fennel Singing", "Fennel Signing"]) {
      expect(screen.getAllByRole("button", { name })).toHaveLength(1);
    }
  });

  it("removes or keeps a crossed-out word, with nothing else to choose", async () => {
    const onResolve = show({ size, flags: [flag({ kind: "struck", alts: ["x"] })] });
    expect(replacementBox()).toBeUndefined();
    expect(screen.queryByRole("button", { name: "x" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Remove" }));
    expect(onResolve).toHaveBeenLastCalledWith("");
    await userEvent.click(screen.getByRole("button", { name: "Keep anyway" }));
    expect(onResolve).toHaveBeenLastCalledWith(null);
  });

  it("still offers Remove when a crossed-out word is also flagged otherwise, alongside the usual choices", () => {
    show({ size, flags: [flag({ id: "a", kind: "struck" }), flag({ id: "b", kind: "uncertain" })] });
    expect(screen.getByRole("button", { name: "Remove" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Keep anyway" })).not.toBeInTheDocument();
    expect(replacementBox()).toBeInTheDocument();
  });

  it("offers only Accept as-is for a flag that isn't in the line any more", async () => {
    const onResolve = show({ size, flags: [flag()], lineText: undefined });
    expect(screen.getByText(/isn't in the line as written any more/)).toBeInTheDocument();
    expect(replacementBox()).toBeUndefined();
    expect(screen.queryByRole("button", { name: "male" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Accept as-is" }));
    expect(onResolve).toHaveBeenCalledWith(null);
  });

  it("tags the words with a language without changing them, and takes a tag off", async () => {
    const onResolve = show({ size, flags: [flag()] });
    expect(screen.queryByRole("button", { name: "Remove tag" })).not.toBeInTheDocument();
    const select = screen.getByPlaceholderText("Search language...");
    await userEvent.click(select);
    await userEvent.type(select, "Portug");
    await userEvent.click(await screen.findByText("Portuguese"));
    expect(onResolve).toHaveBeenLastCalledWith(null, "pt");
    await userEvent.click(screen.getByRole("button", { name: "Remove tag" }));
    expect(onResolve).toHaveBeenLastCalledWith(null, null);
  });

  it("offers Remove tag for a flag that already has one", () => {
    show({ size, flags: [flag({ lang: "es" })] });
    expect(screen.getByRole("button", { name: "Remove tag" })).toBeInTheDocument();
  });
});

describe("FlagChoices' language box", () => {
  // Built while closed, it made every flag's choices build all its
  // languages, which was most of what opening them made on a phone.
  it("builds its list only once it's opened", async () => {
    show({ flags: [flag()] });
    expect(screen.queryByText("Portuguese")).not.toBeInTheDocument();
    await userEvent.click(screen.getByPlaceholderText("Search language..."));
    expect(await screen.findByText("Portuguese")).toBeInTheDocument();
  });

  it("picks a language from the keyboard too", async () => {
    const onResolve = show({ flags: [flag()] });
    const select = screen.getByPlaceholderText("Search language...");
    await userEvent.click(select);
    await userEvent.type(select, "Portug{ArrowDown}{Enter}");
    expect(onResolve).toHaveBeenLastCalledWith(null, "pt");
  });
});

describe("FlagChoices' A key", () => {
  it("accepts as it is while open, but not while typing in the box, nor once closed", async () => {
    const onResolve = show({ flags: [flag()] });
    await userEvent.click(replacementBox()!);
    await userEvent.keyboard("a");
    expect(onResolve).not.toHaveBeenCalled();
    (document.activeElement as HTMLElement).blur();
    await userEvent.keyboard("a");
    expect(onResolve).toHaveBeenCalledWith(null);
  });

  it("does nothing when the choices aren't open", async () => {
    const onResolve = show({ flags: [flag()], isOpen: false });
    await userEvent.keyboard("a");
    expect(onResolve).not.toHaveBeenCalled();
  });

  it("is mentioned only where there's a keyboard", () => {
    show({ flags: [flag()] });
    expect(screen.getByText(/to accept as-is/)).toBeInTheDocument();
  });

  it("isn't mentioned on a phone", () => {
    show({ flags: [flag()], shortcutHint: false });
    expect(screen.queryByText(/to accept as-is/)).not.toBeInTheDocument();
  });
});

describe("flagGroupColor and flagShowsStruck", () => {
  it("colors a group by where it stands", () => {
    expect(flagGroupColor([flag()], false)).toBe(FLAG_COLOR.open);
    expect(flagGroupColor([flag()], true)).toBe(FLAG_COLOR.active);
    expect(flagGroupColor([flag({ kind: "struck" })], false)).toBe(FLAG_COLOR.struck);
    expect(flagGroupColor([flag({ status: "edited" })], true)).toBe(FLAG_COLOR.resolved);
    expect(flagGroupColor([flag({ status: "accepted", lang: "pt" })], false)).toBe(FLAG_COLOR.resolvedNonEnglish);
    expect(flagGroupColor([flag({ id: "a", status: "accepted" }), flag({ id: "b" })], false)).toBe(FLAG_COLOR.open);
  });

  it("draws a word crossed out only while its crossing-out is undecided", () => {
    expect(flagShowsStruck([flag({ kind: "struck" })])).toBe(true);
    expect(flagShowsStruck([flag({ kind: "struck", status: "accepted" })])).toBe(false);
    expect(flagShowsStruck([flag()])).toBe(false);
  });
});
