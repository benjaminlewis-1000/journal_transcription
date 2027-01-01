import { Box, Group, Text } from "@mantine/core";
import type { PageNeighbor } from "../../api/client";
import { LINE_HEIGHT_RATIO, LINE_PADDING_BLOCK } from "../../utils/lineSpacing";
import { pageNumber } from "../../utils/pageNumber";

// Moved here unchanged from pages/TranscriptionReview.tsx (audit #50).

// The last words of the page before ("before", above the first line) or
// the first words of the page after ("after", below the last line), laid
// out like a line but read-only: context for whether the first line
// carries on the previous page's sentence -- the paragraph mark that
// decides how stitch joins pages. Just the words; which page they're from
// and whether it's reviewed is in the tooltip. Nothing at all when there's
// no neighbour or it has no words yet.
export default function NeighborLine({
  neighbor,
  where,
  top,
  fontSizePx,
}: {
  neighbor: PageNeighbor | null | undefined;
  where: "before" | "after";
  top: number | null;
  fontSizePx: number;
}) {
  if (!neighbor || neighbor.source === "none" || !neighbor.text) return null;
  const words = where === "before" ? `${neighbor.cut ? "…" : ""}${neighbor.text}` : `${neighbor.text}${neighbor.cut ? "…" : ""}`;
  const note =
    neighbor.source === "transcribed" ? ", not reviewed yet" : neighbor.source === "ocr" ? ", a rough reading by Vision OCR (not transcribed yet)" : "";
  return (
    <Box
      pos={top !== null ? "absolute" : "static"}
      style={{ top: top ?? undefined, width: "max-content", minWidth: "100%" }}
      data-testid={`neighbor-${where}`}
    >
      <Group gap={2} wrap="nowrap" align="flex-start">
        {/* Where a line's +↑ and ¶ buttons sit, so the words start where the lines' text does. */}
        <Box w={18} />
        <Box w={18} />
        <Text
          c="dimmed"
          fs="italic"
          title={`${where === "before" ? "End" : "Start"} of page ${pageNumber(neighbor.page_seq)}${note} -- shown for context, not part of this page`}
          style={{
            fontFamily: "monospace",
            fontSize: fontSizePx,
            lineHeight: LINE_HEIGHT_RATIO,
            paddingBlock: LINE_PADDING_BLOCK,
            whiteSpace: "nowrap",
          }}
        >
          {words}
        </Text>
      </Group>
    </Box>
  );
}
