import { Button, Group, Kbd, Select, Stack, Text, TextInput } from "@mantine/core";
import { CSSProperties, useEffect, useRef, useState } from "react";
import type { ReviewFlag } from "../../api/client";

// "xs" on the computer; bigger on a phone, where a finger does the tapping.
export type ChoiceSize = "xs" | "sm" | "md";

export const FLAG_COLOR: Record<string, string> = {
  open: "yellow",
  active: "blue",
  resolved: "green",
  struck: "red",
  // A resolved flag that's also tagged with a language reads differently
  // from an ordinary spelling confirmation -- distinct on purpose so a
  // reviewer can tell "this was non-English on purpose" apart from "this
  // spelling was just confirmed/corrected" at a glance, without opening
  // the popover.
  resolvedNonEnglish: "grape",
};

// ISO 639-1, labeled by English name so tagging a word never requires
// knowing a language code -- type "Portug..." and pick it from the list.
// Not the full ISO 639-1 standard (184 codes), but a broad practical set;
// extend it if a real journal needs a language that's missing.
export const LANGUAGES: { value: string; label: string }[] = [
  { value: "en", label: "English" },
  { value: "pt", label: "Portuguese" },
  { value: "es", label: "Spanish" },
  { value: "fr", label: "French" },
  { value: "de", label: "German" },
  { value: "it", label: "Italian" },
  { value: "nl", label: "Dutch" },
  { value: "ru", label: "Russian" },
  { value: "zh", label: "Chinese" },
  { value: "ja", label: "Japanese" },
  { value: "ko", label: "Korean" },
  { value: "ar", label: "Arabic" },
  { value: "hi", label: "Hindi" },
  { value: "bn", label: "Bengali" },
  { value: "pa", label: "Punjabi" },
  { value: "ur", label: "Urdu" },
  { value: "fa", label: "Persian" },
  { value: "tr", label: "Turkish" },
  { value: "pl", label: "Polish" },
  { value: "uk", label: "Ukrainian" },
  { value: "ro", label: "Romanian" },
  { value: "el", label: "Greek" },
  { value: "he", label: "Hebrew" },
  { value: "sv", label: "Swedish" },
  { value: "no", label: "Norwegian" },
  { value: "da", label: "Danish" },
  { value: "fi", label: "Finnish" },
  { value: "hu", label: "Hungarian" },
  { value: "cs", label: "Czech" },
  { value: "sk", label: "Slovak" },
  { value: "bg", label: "Bulgarian" },
  { value: "hr", label: "Croatian" },
  { value: "sr", label: "Serbian" },
  { value: "sl", label: "Slovenian" },
  { value: "et", label: "Estonian" },
  { value: "lv", label: "Latvian" },
  { value: "lt", label: "Lithuanian" },
  { value: "is", label: "Icelandic" },
  { value: "ga", label: "Irish" },
  { value: "cy", label: "Welsh" },
  { value: "eu", label: "Basque" },
  { value: "ca", label: "Catalan" },
  { value: "gl", label: "Galician" },
  { value: "sw", label: "Swahili" },
  { value: "am", label: "Amharic" },
  { value: "yo", label: "Yoruba" },
  { value: "ig", label: "Igbo" },
  { value: "ha", label: "Hausa" },
  { value: "zu", label: "Zulu" },
  { value: "xh", label: "Xhosa" },
  { value: "af", label: "Afrikaans" },
  { value: "th", label: "Thai" },
  { value: "vi", label: "Vietnamese" },
  { value: "id", label: "Indonesian" },
  { value: "ms", label: "Malay" },
  { value: "tl", label: "Tagalog" },
  { value: "km", label: "Khmer" },
  { value: "lo", label: "Lao" },
  { value: "my", label: "Burmese" },
  { value: "ne", label: "Nepali" },
  { value: "si", label: "Sinhala" },
  { value: "ta", label: "Tamil" },
  { value: "te", label: "Telugu" },
  { value: "ml", label: "Malayalam" },
  { value: "kn", label: "Kannada" },
  { value: "mr", label: "Marathi" },
  { value: "gu", label: "Gujarati" },
  { value: "ka", label: "Georgian" },
  { value: "hy", label: "Armenian" },
  { value: "az", label: "Azerbaijani" },
  { value: "kk", label: "Kazakh" },
  { value: "uz", label: "Uzbek" },
  { value: "mn", label: "Mongolian" },
  { value: "bo", label: "Tibetan" },
  { value: "ps", label: "Pashto" },
  { value: "so", label: "Somali" },
];

export function languageName(code: string | null | undefined): string | null {
  return LANGUAGES.find((l) => l.value === code)?.label ?? code ?? null;
}

// Mantine builds a Select's whole list as soon as the box is drawn, hidden
// until it opens. Every flag's choices have this box, so every flag opened
// built all its languages (2027-01-02, on a phone-speed CPU: most of the
// new pieces a tap made). Built when it opens instead, it's the same to
// tap, click or type in. (With a keyboard, if Escape closes just the list
// and the box keeps the focus, the first ↓ now only opens it again, and a
// second picks out a language. In a flag's choices Escape closes the
// choices themselves.)
const BUILT_WHEN_OPENED = { keepMounted: false };

/** Searchable, filter-as-you-type language picker -- selecting an option
 * both confirms it and fires `onSelect` right away (no separate confirm
 * button): there's nothing to double-check about which language was
 * picked once it's named rather than typed as a bare code.
 */
export function LanguageSelect({
  value,
  onSelect,
  placeholder = "Search language...",
  size = "xs",
  w = 170,
}: {
  value?: string | null;
  onSelect: (code: string) => void;
  placeholder?: string;
  size?: ChoiceSize;
  w?: number;
}) {
  return (
    <Select
      size={size}
      placeholder={placeholder}
      data={LANGUAGES}
      searchable
      nothingFoundMessage="No matching language"
      value={value ?? null}
      onChange={(code) => {
        if (code) onSelect(code);
      }}
      w={w}
      comboboxProps={BUILT_WHEN_OPENED}
    />
  );
}

export function flagKindLabel(kind: string): string {
  if (kind === "struck") return "Struck through: ";
  if (kind === "awkward") return "Reads awkwardly: ";
  if (kind === "non_english") return "Non-English: ";
  return "Uncertain: ";
}

/** The color a flag group is drawn in, on its words and its box on the
 * picture. */
export function flagGroupColor(flags: ReviewFlag[], isOpen: boolean): string {
  const hasStruck = flags.some((f) => f.kind === "struck");
  const allResolved = flags.every((f) => f.status !== "open");
  const isTaggedNonEnglish = flags.some((f) => f.lang);
  return allResolved
    ? isTaggedNonEnglish
      ? FLAG_COLOR.resolvedNonEnglish
      : FLAG_COLOR.resolved
    : isOpen
      ? FLAG_COLOR.active
      : hasStruck
        ? FLAG_COLOR.struck
        : FLAG_COLOR.open;
}

/** One flag's box on the page picture -- the computer's page, a phone's
 * line strips and its whole page all draw it this way. `activeKey` is the
 * key of the flag group whose choices are open (its flags' ids joined by
 * "+"), so every flag of a joined group lights up, not only a lone one. */
export function flagBoxStyle(flag: ReviewFlag, activeKey: string | null): CSSProperties {
  const color =
    flag.status !== "open"
      ? flag.lang
        ? FLAG_COLOR.resolvedNonEnglish
        : FLAG_COLOR.resolved
      : activeKey !== null && activeKey.split("+").includes(flag.id)
        ? FLAG_COLOR.active
        : FLAG_COLOR.open;
  return {
    // Dashed and fainter: a box only estimated, not found by OCR.
    border: `2px ${flag.bbox_approx ? "dashed" : "solid"} var(--mantine-color-${color}-6)`,
    opacity: flag.bbox_approx ? 0.6 : 1,
    borderRadius: 2,
    // Never in the way of a tap or click on what's underneath.
    pointerEvents: "none",
  };
}

// Only a still-undecided crossed-out word is drawn crossed out: once
// it's kept ("Keep anyway", or any other resolution), it's a real word
// in the text and looks like any other resolved flag (confirmed live on
// f2181979: a kept "that missionaries" still showed struck through).
export function flagShowsStruck(flags: ReviewFlag[]): boolean {
  return flags.some((f) => f.kind === "struck" && f.status === "open");
}

/** What can be done about one flag group (one or more flags on the same
 * words): the reasons, then keep / pick an alternative / type a
 * replacement / remove a crossed-out word / tag a language. Shown in a
 * popover on the computer and in a panel at the bottom on a phone, so
 * both always offer the same choices. Mounted only while it's open.
 */
export function FlagChoices({
  flags,
  lineText,
  isOpen,
  onResolve,
  size = "xs",
  w = 260,
  shortcutHint = true,
}: {
  flags: ReviewFlag[];
  // The text actually in the line where this group was located (see
  // FlagPopover) -- what the edit box starts with. Absent for an
  // unanchored group.
  lineText?: string;
  isOpen: boolean;
  // null replacement = accept as-is. lang is independent of it: a code
  // tags the word as that language, null removes its tag, undefined
  // leaves the tag alone.
  onResolve: (replacement: string | null, lang?: string | null) => void;
  size?: ChoiceSize;
  w?: number | string;
  // The "Press A" line: only where there's a keyboard to press it on.
  shortcutHint?: boolean;
}) {
  // The edit box starts as what's already in the line, so accepting it
  // unchanged *is* "accept as-is" (no separate button for that) -- and
  // goes back to that each time the popover opens, in case the line was
  // edited since.
  const initialText = lineText ?? flags[0].text;
  const [customText, setCustomText] = useState(initialText);
  useEffect(() => {
    if (isOpen) setCustomText(initialText);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen]);
  const unchanged = customText === initialText;
  // A group that couldn't be found in its line (the ⚠ ones, or a line
  // that doesn't exist at all): a replacement would have nowhere to go --
  // it used to update only the flag's own record, silently leaving the
  // line as it was (confirmed live on f2181979, where a typed note ended
  // up stored on the flag and never in the text). So only accepting it
  // is offered; changing the text means editing the line itself.
  const anchored = lineText !== undefined;
  const submitCustomText = () => onResolve(unchanged ? null : customText);
  // Picking an alternative fills the edit box (and the box's button
  // applies it), rather than applying it outright -- so the box always
  // shows exactly what will go into the line, and a picked alternative
  // can still be touched up before applying.
  const customInputRef = useRef<HTMLInputElement>(null);
  const pickAlternative = (alt: string) => {
    setCustomText(alt);
    customInputRef.current?.focus();
  };
  // Prefills from whichever member already has a language tagged -- a
  // model-detected "non_english" flag, or any flag a human tagged earlier.
  const [langValue, setLangValue] = useState<string | null>(flags.find((f) => f.lang)?.lang ?? null);
  // `every` (not `some`): only a *purely* struck-through group hides the
  // normal accept/alts UI entirely (see below) -- a group that's struck
  // *and* something else (e.g. the model also flagged the same
  // placeholder text as "uncertain", with its own alt guesses) still
  // needs the Remove option, which `hasStruck` covers instead. Confirmed
  // live on page f05fd8fe: a struck + uncertain pair landed on the same
  // placeholder text, `isStruck` (then `every`-based, with no `hasStruck`
  // fallback) was false, so the Remove button never rendered at all and
  // "[struck word]" got committed into the final text verbatim.
  const isStruck = flags.every((f) => f.kind === "struck");
  const hasStruck = flags.some((f) => f.kind === "struck");

  // "A" accepts as-is (for a crossed-out word: keeps it) while this
  // popover is open -- except while typing in a field (the edit box, the
  // language search), where "a" is just a letter.
  const onResolveRef = useRef(onResolve);
  onResolveRef.current = onResolve;
  useEffect(() => {
    if (!isOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key.toLowerCase() !== "a" || e.ctrlKey || e.metaKey || e.altKey) return;
      const target = e.target as HTMLElement | null;
      if (target && (["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName) || target.isContentEditable)) return;
      e.preventDefault();
      onResolveRef.current(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [isOpen]);
  // A single flag's own options are unchanged from before grouping existed
  // (just its own alts). A merged group also offers each member's own
  // `text` as an option -- e.g. "Funnel Singing" (one member's reading)
  // sits alongside "Fennel Singing" (another member's alt) as equally
  // valid choices for the one shared replacement.
  const altOptions = flags.length === 1 ? flags[0].alts : Array.from(new Set(flags.flatMap((f) => [f.text, ...f.alts])));

  return (
    <Stack gap="xs" w={w}>
      {flags.map((f) => (
        <Text key={f.id} size={size} c="dimmed">
          {f.kind === "non_english" && !f.lang ? (
            "Detected as non-English (tag removed)"
          ) : (
            <>
              {flagKindLabel(f.kind)}
              {f.kind === "non_english" && f.lang ? languageName(f.lang) : f.reason}
            </>
          )}
        </Text>
      ))}
      {hasStruck && (
        <Group gap="xs">
          <Button size={size} color={FLAG_COLOR.struck} onClick={() => onResolve("")}>
            Remove
          </Button>
          {isStruck && (
            <Button size={size} variant="light" onClick={() => onResolve(null)}>
              Keep anyway
            </Button>
          )}
        </Group>
      )}
      {!isStruck && !anchored && (
        <>
          <Text size={size}>
            This isn't in the line as written any more. If the line still needs changing, edit the line itself.
          </Text>
          <Group gap="xs">
            <Button size={size} onClick={() => onResolve(null)}>
              Accept as-is
            </Button>
          </Group>
        </>
      )}
      {!isStruck && anchored && (
        <>
          {altOptions.length > 0 && (
            <Group gap="xs">
              {altOptions.map((alt) => (
                <Button
                  key={alt}
                  size={size}
                  variant={customText === alt ? "filled" : "outline"}
                  onClick={() => pickAlternative(alt)}
                  // A long alternative wraps on a phone instead of being cut off.
                  styles={size === "xs" ? undefined : { root: { height: "auto", paddingBlock: 8 }, label: { whiteSpace: "normal" } }}
                >
                  {alt}
                </Button>
              ))}
            </Group>
          )}
          <Group gap="xs">
            <TextInput
              ref={customInputRef}
              size={size}
              value={customText}
              onChange={(e) => setCustomText(e.currentTarget.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") submitCustomText();
              }}
              flex={1}
            />
            <Button size={size} onClick={submitCustomText}>
              {unchanged ? "Accept as-is" : "Use this"}
            </Button>
          </Group>
          {/* Confirming the spelling is fine and noting it's actually a
              different language are independent -- this doesn't touch
              the text at all, just tags it (and marks the flag
              resolved, same as "Accept as-is") the instant a language
              is picked. */}
          <Group gap="xs" align="center">
            <Text size={size} c="dimmed">
              Non-English?
            </Text>
            <LanguageSelect
              size={size}
              w={size === "xs" ? 170 : 210}
              value={langValue}
              onSelect={(code) => {
                setLangValue(code);
                onResolve(null, code);
              }}
            />
            {langValue && (
              <Button
                size={size === "xs" ? "compact-xs" : "compact-md"}
                variant="subtle"
                color="gray"
                onClick={() => {
                  setLangValue(null);
                  onResolve(null, null);
                }}
              >
                Remove tag
              </Button>
            )}
          </Group>
        </>
      )}
      {shortcutHint && (
        <Text size={size} c="dimmed">
          Press <Kbd size="xs">A</Kbd> to {isStruck ? "keep it" : "accept as-is"}
        </Text>
      )}
    </Stack>
  );
}
