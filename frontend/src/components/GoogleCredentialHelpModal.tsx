import { Anchor, List, Modal, Stack, Text } from "@mantine/core";

interface GoogleCredentialHelpModalProps {
  opened: boolean;
  onClose: () => void;
  authSubject: string;
}

/** The full step-by-step for setting up the one shared Drive+Vision
 * credential, moved out of the settings page itself and into an
 * on-demand modal -- the page shows the controls and a "How do I set
 * this up?" link, not the whole procedure every time.
 */
export default function GoogleCredentialHelpModal({ opened, onClose, authSubject }: GoogleCredentialHelpModalProps) {
  return (
    <Modal opened={opened} onClose={onClose} title="Setting up your Google credential" size="lg">
      <Stack gap="md">
        <Text size="sm">
          Drive access and Vision OCR use the <Text span fw={600}>same</Text> Google Cloud project and the same
          uploaded credential — there's only one to set up, not two.
        </Text>

        <List type="ordered" size="sm" spacing="sm">
          <List.Item>
            Go to the{" "}
            <Anchor href="https://console.cloud.google.com/" target="_blank" rel="noreferrer">
              Google Cloud Console
            </Anchor>{" "}
            and pick a project — a new one, or an existing one you already use for something similar (e.g. one
            already set up for handwriting OCR work). It doesn't need to be dedicated to this app.
          </List.Item>
          <List.Item>
            In <strong>APIs &amp; Services → Library</strong>, enable both{" "}
            <strong>Google Drive API</strong> and <strong>Cloud Vision API</strong> for that project (search for
            each by name; click <strong>Enable</strong> if it's not already on).
          </List.Item>
          <List.Item>
            Confirm the project has <strong>billing enabled</strong> (Billing in the left sidebar) — Vision API
            requires a linked billing account to make any calls, even within its free monthly quota. Drive's free
            tier doesn't need this, but Vision does.
          </List.Item>
          <List.Item>
            Create the credential itself, in whichever auth mode you picked above:
            <List withPadding size="sm" mt={4}>
              <List.Item>
                <strong>Service account (recommended)</strong>: <strong>IAM &amp; Admin → Service Accounts →
                Create Service Account</strong>. No specific role needs to be granted. Open it →{" "}
                <strong>Keys</strong> → <strong>Add Key</strong> → <strong>Create new key</strong> → type{" "}
                <strong>JSON</strong>. Upload that downloaded file above.
              </List.Item>
              <List.Item>
                <strong>OAuth</strong>: <strong>APIs &amp; Services → Credentials → Create Credentials → OAuth
                client ID</strong>, type <strong>Desktop app</strong>. Download it, upload it above, then run{" "}
                <Text component="code" fz="sm">
                  docker compose run --rm api python -m cli auth google --user {authSubject}
                </Text>{" "}
                once to complete the one-time browser consent.
              </List.Item>
            </List>
          </List.Item>
          <List.Item>
            If a project's source is Google Drive, share that Drive folder with the service account's email address
            (shown on its detail page) — or, in OAuth mode, make sure the signed-in Google account can already see
            it.
          </List.Item>
          <List.Item>
            Back on the settings page, click <strong>Check APIs are enabled</strong> to confirm both work, then
            turn on <strong>Vision OCR enabled</strong> if you want that running too.
          </List.Item>
        </List>
      </Stack>
    </Modal>
  );
}
