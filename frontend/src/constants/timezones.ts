// The full IANA tz database list, read at runtime via Intl.supportedValuesOf
// -- always exactly matches what the browser itself resolves (and what
// Python's zoneinfo resolves server-side, same underlying database),
// so there's no separate list here to fall out of date. Intl.supportedValuesOf
// is widely supported (Chrome/Edge 109+, Firefox 110+, Safari 17+); the
// fallback below only matters for a genuinely old browser.
const FALLBACK_TIMEZONES = [
  "UTC",
  "America/New_York",
  "America/Chicago",
  "America/Denver",
  "America/Los_Angeles",
  "America/Sao_Paulo",
  "Europe/London",
  "Europe/Paris",
  "Europe/Berlin",
  "Asia/Tokyo",
  "Asia/Shanghai",
  "Asia/Kolkata",
  "Australia/Sydney",
];

// Not in this project's configured TS lib target (ES2020) even though
// every supported runtime browser has it -- declared locally rather than
// bumping the whole project's lib target for one API.
type IntlWithSupportedValuesOf = typeof Intl & {
  supportedValuesOf?: (key: "timeZone") => string[];
};

export function listTimezones(): string[] {
  try {
    const supportedValuesOf = (Intl as IntlWithSupportedValuesOf).supportedValuesOf;
    if (typeof supportedValuesOf === "function") {
      return supportedValuesOf("timeZone");
    }
  } catch {
    // fall through to the fallback list below
  }
  return FALLBACK_TIMEZONES;
}
