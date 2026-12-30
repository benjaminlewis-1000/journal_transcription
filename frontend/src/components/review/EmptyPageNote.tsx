import { Box, Button, Text } from "@mantine/core";

/** In place of a page's lines when it has none: the transcription found no
 * writing on it (a blank page, or one of stamps or pictures). In the app's
 * own font, in a dashed box, so it can't be taken for words from the page
 * (typewriter-style) or from the pages around it (grey italic). "Type a
 * line" gives the page its first line, for writing the transcription
 * missed, such as faint pencil: the other ways to add a line put it next
 * to one that's there. */
export default function EmptyPageNote({
  howToCheck,
  howToFinish,
  onTypeLine,
  disabled,
  style,
}: {
  // Where the picture is on this screen ("Tap Page to check the picture.").
  howToCheck: string;
  // This screen's button for marking a page reviewed.
  howToFinish: string;
  onTypeLine: () => void;
  disabled: boolean;
  style?: React.CSSProperties;
}) {
  return (
    <Box
      data-testid="empty-page-note"
      my="md"
      px="md"
      py="lg"
      style={{
        border: "1px dashed var(--mantine-color-gray-5)",
        borderRadius: "var(--mantine-radius-md)",
        background: "var(--mantine-color-gray-0)",
        textAlign: "center",
        ...style,
      }}
    >
      <Text fw={600}>No writing found on this page</Text>
      <Text size="sm" c="dimmed" mt={4}>
        {howToCheck} If it's blank, {howToFinish}. If there's writing the transcription missed, type it in.
      </Text>
      <Button mt="sm" variant="default" onClick={onTypeLine} disabled={disabled}>
        Type a line
      </Button>
    </Box>
  );
}
