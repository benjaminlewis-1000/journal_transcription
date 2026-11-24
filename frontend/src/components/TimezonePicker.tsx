import { Select, Tooltip } from "@mantine/core";
import { IconClock } from "@tabler/icons-react";
import { useMemo } from "react";

function timezoneOptions(): string[] {
  try {
    // Intl.supportedValuesOf is ES2022 -- widely supported in current
    // browsers, but not yet in every TS lib.d.ts, hence the cast.
    return (Intl as unknown as { supportedValuesOf: (key: string) => string[] }).supportedValuesOf("timeZone");
  } catch {
    return ["UTC"];
  }
}

/** A personal display preference every authenticated user sets for
 * themselves -- not admin-gated, unlike project/credential settings --
 * used wherever a UTC timestamp is bucketed/shown for them (e.g. the
 * usage report's day/week/month grouping).
 */
export default function TimezonePicker({ value, onChange }: { value: string; onChange: (timezone: string) => void }) {
  const options = useMemo(timezoneOptions, []);
  return (
    <Tooltip label="Your timezone — controls day/week/month boundaries in reports">
      <Select
        aria-label="Your timezone"
        leftSection={<IconClock size={14} />}
        value={value}
        onChange={(v) => v && onChange(v)}
        data={options}
        searchable
        size="xs"
        w={240}
      />
    </Tooltip>
  );
}
