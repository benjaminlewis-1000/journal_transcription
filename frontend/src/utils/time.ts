/** Renders a UTC ISO timestamp (always sent with a "Z" suffix -- see
 * the backend's own notes on why that's load-bearing) as a readable
 * local date/time in the given IANA timezone. Never use
 * `new Date(iso).toLocaleString()` without an explicit `timeZone` --
 * that falls back to the browser's own zone, not the viewer's chosen
 * one, which is exactly the bug this app had before.
 */
export function formatInTimezone(iso: string, timezone: string): string {
  return new Intl.DateTimeFormat("en-US", {
    timeZone: timezone,
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(iso));
}
