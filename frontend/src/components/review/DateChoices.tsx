import { Button, Group, Stack, Text, TextInput } from "@mantine/core";
import { useState } from "react";
import type { DateCandidate, DateMarker } from "../../api/client";
import type { ChoiceSize } from "./FlagChoices";

/** How a line's date chip looks: green once a human has confirmed a date
 * (a DateMarker), blue/orange for a detected candidate (orange when it's
 * ambiguous or its weekday doesn't match), faint "+ date" with neither. */
export function dateChipLook(marker: DateMarker | null, candidate: DateCandidate | null) {
  const color = marker
    ? "green"
    : candidate?.confidence === "ambiguous" || candidate?.weekday_note
      ? "orange"
      : candidate
        ? "blue"
        : "gray";
  const label = marker ? marker.date : candidate?.iso ?? (candidate ? "date?" : "+ date");
  const variant = marker ? "filled" : candidate ? "dot" : "outline";
  return { color, label, variant: variant as "filled" | "dot" | "outline", faint: !marker && !candidate };
}

/** What can be done about a line's date: confirm or edit it, pick one
 * reading of an ambiguous one, remove a confirmed one, or say a detected
 * one isn't a date. Shown in a popover on the computer and a panel at the
 * bottom on a phone. Mounted only while it's open, so the date box starts
 * from the current date each time. */
export function DateChoices({
  marker,
  candidate,
  onConfirm,
  onRemove,
  onDismiss,
  onDone,
  size = "xs",
  w = 220,
}: {
  marker: DateMarker | null;
  candidate: DateCandidate | null;
  onConfirm: (iso: string, rawText: string | null) => void;
  onRemove: () => void;
  onDismiss: () => void;
  // Close whatever it's shown in.
  onDone: () => void;
  size?: ChoiceSize;
  w?: number | string;
}) {
  const [draft, setDraft] = useState(marker?.date ?? candidate?.iso ?? "");
  return (
    <Stack gap="xs" w={w}>
      {candidate && !marker && (
        <Text size={size} c="dimmed">
          Detected from "{candidate.raw}"
        </Text>
      )}
      {candidate?.weekday_note && !marker && (
        <Text size={size} c="orange">
          ⚠ {candidate.weekday_note}
        </Text>
      )}
      {candidate?.confidence === "ambiguous" && candidate.ambiguous_isos && !marker && (
        <Group gap="xs">
          {candidate.ambiguous_isos.map((iso) => (
            <Button key={iso} size={size} variant="light" onClick={() => { onConfirm(iso, candidate.raw); onDone(); }}>
              {iso}
            </Button>
          ))}
        </Group>
      )}
      <Group gap="xs" wrap="nowrap">
        <TextInput size={size} type="date" value={draft} onChange={(e) => setDraft(e.currentTarget.value)} flex={1} />
        <Button
          size={size}
          onClick={() => {
            if (!draft) return;
            onConfirm(draft, candidate?.raw ?? marker?.raw_text ?? null);
            onDone();
          }}
        >
          {marker ? "Update" : "Confirm"}
        </Button>
      </Group>
      {marker && (
        <Button size={size} color="red" variant="subtle" onClick={() => { onRemove(); onDone(); }}>
          Remove marker
        </Button>
      )}
      {candidate && !marker && (
        <Button size={size} color="gray" variant="subtle" onClick={() => { onDismiss(); onDone(); }}>
          Not a date
        </Button>
      )}
    </Stack>
  );
}
