import { Alert, Anchor } from "@mantine/core";
import { IconClock } from "@tabler/icons-react";
import { useState } from "react";
import { Link } from "react-router-dom";

const DISMISS_KEY = "timezoneReminderDismissed";

function wasDismissed(): boolean {
  try {
    return localStorage.getItem(DISMISS_KEY) === "true";
  } catch {
    return false;
  }
}

/** "UTC" is both the untouched default and a legitimate real choice,
 * so this can't tell the two apart with certainty -- shown whenever
 * the value is still "UTC", dismissible per-browser (localStorage, not
 * synced) for anyone who really does want UTC and doesn't want to be
 * asked again. Visible to every user, not just admins, since every
 * user gets their own timezone preference (see AccountPage).
 */
export default function TimezoneReminderBanner({ timezone }: { timezone: string | null }) {
  const [dismissed, setDismissed] = useState(wasDismissed);

  if (timezone !== "UTC" || dismissed) return null;

  const dismiss = () => {
    setDismissed(true);
    try {
      localStorage.setItem(DISMISS_KEY, "true");
    } catch {
      // private browsing / storage blocked -- fine, just won't persist across reloads
    }
  };

  return (
    <Alert color="blue" icon={<IconClock size={16} />} withCloseButton onClose={dismiss} mb="md">
      You haven't set your timezone yet — dates are shown in UTC until you do.{" "}
      <Anchor component={Link} to="/account">
        Set it in My Account
      </Anchor>
      .
    </Alert>
  );
}
