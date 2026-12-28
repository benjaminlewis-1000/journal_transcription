import { Box } from "@mantine/core";
import type { ReviewFlag } from "../../api/client";
import { flagBoxStyle } from "./FlagChoices";

type Box4 = { x0: number; y0: number; x1: number; y1: number };

/** A box on the page picture as percentages of a band of it (left/width
 * of the page's width, top/height of the band's height): a band is sized
 * by CSS alone, so it needs no measuring and fits any screen. */
export function boxInStrip(box: Box4, band: { top: number; height: number }, pageWidth: number) {
  return {
    left: (box.x0 / pageWidth) * 100,
    top: ((box.y0 - band.top) / band.height) * 100,
    width: ((box.x1 - box.x0) / pageWidth) * 100,
    height: ((box.y1 - box.y0) / band.height) * 100,
  };
}

/** A band of the page picture (`top` and `height` in the picture's own
 * pixels), the page's full width scaled to `zoom` times the width it's
 * given, with each flag's box drawn as on the computer. A phone's line
 * strip is one; its whole page is one from top to bottom. */
export function PageBand({
  imageUrl,
  natural,
  band,
  flags,
  activeFlagId,
  zoom = 1,
  testId,
  boxTestId,
  onClick,
}: {
  imageUrl: string;
  natural: { w: number; h: number };
  band: { top: number; height: number };
  flags: ReviewFlag[];
  activeFlagId: string | null;
  zoom?: number;
  testId: string;
  boxTestId: string;
  onClick?: (e: React.MouseEvent<HTMLDivElement>) => void;
}) {
  return (
    <Box
      pos="relative"
      data-testid={testId}
      onClick={onClick}
      style={{
        width: `${zoom * 100}%`,
        aspectRatio: `${natural.w} / ${band.height}`,
        overflow: "hidden",
        borderRadius: 3,
        background: "var(--mantine-color-gray-1)",
      }}
    >
      <img
        src={imageUrl}
        alt=""
        draggable={false}
        style={{ position: "absolute", left: 0, width: "100%", top: `${(-band.top / band.height) * 100}%`, display: "block" }}
      />
      {flags.map((f) => {
        if (!f.bbox) return null;
        const at = boxInStrip(f.bbox, band, natural.w);
        return (
          <Box
            key={f.id}
            pos="absolute"
            data-testid={`${boxTestId}-${f.id}`}
            style={{ left: `${at.left}%`, top: `${at.top}%`, width: `${at.width}%`, height: `${at.height}%`, ...flagBoxStyle(f, activeFlagId) }}
          />
        );
      })}
    </Box>
  );
}
