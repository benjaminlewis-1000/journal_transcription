import { Button, Combobox, Divider, Group, InputBase, Loader, Popover, Select, Stack, Text, useCombobox } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { useEffect, useState } from "react";
import { api, AppUser, ProjectMemberInfo, ProjectRole } from "../api/client";

// Who's in a project and what they can do there, for its own admin (the
// project edit window's Members tab; only offered when the project list
// says they can manage it, since the api refuses anyone else). Each change
// is saved at once, not by the Settings tab's Save.

const ROLES: { value: ProjectRole; label: string }[] = [
  { value: "viewer", label: "Viewer" },
  { value: "editor", label: "Editor" },
  { value: "owner", label: "Owner" },
];

// What each role allows (the routes decide: viewer reads, editor reviews,
// owner also ingests and submits batches).
const ROLE_HELP =
  "Viewers can read the journal. Editors can also review and correct pages. Owners can also fetch new scans and send pages to be transcribed, which can cost money on your account.";

// The "someone who hasn't logged in yet" option's value. No username starts
// with a space (they're trimmed when added).
const ADD_NEW = " add-new";

/** Someone to add: a person the app already knows (they've logged in, or
 * were added by username before), or a username typed in for someone who
 * hasn't logged in yet. */
export type PersonPick = { authSubject: string; isNew: boolean };

export function personLabel(person: { display_name: string; auth_subject: string }): string {
  return person.display_name && person.display_name !== person.auth_subject
    ? `${person.display_name} (${person.auth_subject})`
    : person.auth_subject;
}

/** Search the people who have logged in by name or username; with no such
 * person, offers the typed text as the username of someone who hasn't
 * logged in yet -- but not text with a space in it, which is someone's
 * name, not a username (they'd never be able to log in as it), nor the
 * name or username of someone already known or in the project. `people`:
 * who can be added; `members`: who's in the project already. */
export function PersonPicker({
  people,
  members,
  onChange,
}: {
  people: AppUser[];
  members: { auth_subject: string; display_name: string }[];
  onChange: (pick: PersonPick | null) => void;
}) {
  const combobox = useCombobox({ onDropdownClose: () => combobox.resetSelectedOption() });
  const [search, setSearch] = useState("");
  const typed = search.trim();
  const needle = typed.toLowerCase();
  const matches = people.filter(
    (person) => person.auth_subject.toLowerCase().includes(needle) || person.display_name.toLowerCase().includes(needle)
  );
  const named = (person: { auth_subject: string; display_name: string }) =>
    person.auth_subject.toLowerCase() === needle || person.display_name.toLowerCase() === needle;
  const member = members.find(named);
  const canAddNew = typed !== "" && !member && !people.some(named) && !/\s/.test(typed);
  return (
    <Combobox
      store={combobox}
      onOptionSubmit={(value) => {
        if (value === ADD_NEW) {
          onChange({ authSubject: typed, isNew: true });
          setSearch(typed);
        } else {
          const person = people.find((p) => p.auth_subject === value);
          if (person) {
            onChange({ authSubject: person.auth_subject, isNew: false });
            setSearch(personLabel(person));
          }
        }
        combobox.closeDropdown();
      }}
    >
      <Combobox.Target>
        <InputBase
          label="Person"
          placeholder="Pick someone, or type a username"
          value={search}
          onChange={(e) => {
            setSearch(e.currentTarget.value);
            onChange(null);
            combobox.openDropdown();
            combobox.updateSelectedOptionIndex();
          }}
          onClick={() => combobox.openDropdown()}
          onFocus={() => combobox.openDropdown()}
          onBlur={() => combobox.closeDropdown()}
          rightSection={<Combobox.Chevron />}
          rightSectionPointerEvents="none"
        />
      </Combobox.Target>
      <Combobox.Dropdown>
        <Combobox.Options mah={240} style={{ overflowY: "auto" }}>
          {matches.map((person) => (
            <Combobox.Option value={person.auth_subject} key={person.id}>
              {personLabel(person)}
            </Combobox.Option>
          ))}
          {canAddNew && (
            <Combobox.Option value={ADD_NEW}>
              Add “{typed}”, who hasn't logged in yet
            </Combobox.Option>
          )}
          {matches.length === 0 && !canAddNew && (
            <Combobox.Empty>
              {member
                ? `${personLabel(member)} is in this project already.`
                : typed
                  ? "No one by that name has logged in, and a username has no spaces."
                  : "Everyone who has logged in is in this project already. Type a username to add someone new."}
            </Combobox.Empty>
          )}
        </Combobox.Options>
      </Combobox.Dropdown>
    </Combobox>
  );
}

/** Remove, after a second click to confirm. */
function RemoveButton({ name, onConfirm }: { name: string; onConfirm: () => void }) {
  const [opened, setOpened] = useState(false);
  return (
    <Popover opened={opened} onChange={setOpened} position="bottom-end" withArrow shadow="md">
      <Popover.Target>
        <Button size="xs" variant="subtle" color="red" px={6} onClick={() => setOpened((o) => !o)}>
          Remove
        </Button>
      </Popover.Target>
      <Popover.Dropdown maw={260}>
        <Text size="sm" mb="xs">
          Remove {name} from this project? They won't be able to open it any more.
        </Text>
        <Group gap="xs" justify="flex-end">
          <Button size="xs" variant="default" onClick={() => setOpened(false)}>
            Cancel
          </Button>
          <Button
            size="xs"
            color="red"
            onClick={() => {
              setOpened(false);
              onConfirm();
            }}
          >
            Remove
          </Button>
        </Group>
      </Popover.Dropdown>
    </Popover>
  );
}

/** The Members tab: the people in the project, with a role picker and
 * Remove for each (none for the project's own admin), and a way to add
 * someone. `onChanged`: after each change (the admin screen reloads its
 * user list and audit log). */
export default function ProjectMembers({ projectId, onChanged }: { projectId: string; onChanged?: () => void }) {
  const [members, setMembers] = useState<ProjectMemberInfo[] | null>(null);
  const [users, setUsers] = useState<AppUser[]>([]);
  const [pick, setPick] = useState<PersonPick | null>(null);
  const [role, setRole] = useState<ProjectRole>("editor");
  const [adding, setAdding] = useState(false);
  // Starts the picker afresh after someone is added.
  const [added, setAdded] = useState(0);

  const load = () => {
    api
      .listMembers(projectId)
      .then(setMembers)
      .catch((err: Error) => notifications.show({ message: `Couldn't load the members: ${err.message}`, color: "red" }));
    api
      .listUsers()
      .then(setUsers)
      .catch(() => undefined); // the picker can still take a typed username
  };
  useEffect(load, [projectId]);

  const inProject = new Set((members ?? []).map((m) => m.user_id));
  const people = users.filter((user) => !inProject.has(user.id));

  const add = () => {
    if (!pick) return;
    const who = pick.authSubject;
    setAdding(true);
    api
      .addMember(projectId, who, role)
      .then(() => {
        notifications.show({ message: `Added ${who} as ${role === "owner" ? "an" : "a"} ${role}.`, color: "green" });
        setPick(null);
        setAdded((n) => n + 1);
        load();
        onChanged?.();
      })
      .catch((err: Error) => notifications.show({ message: `Couldn't add ${who}: ${err.message}`, color: "red" }))
      .finally(() => setAdding(false));
  };

  const changeRole = (member: ProjectMemberInfo, newRole: ProjectRole) => {
    setMembers((prev) => prev && prev.map((m) => (m.user_id === member.user_id ? { ...m, role: newRole } : m)));
    api
      .addMember(projectId, member.auth_subject, newRole)
      .then(() => onChanged?.())
      .catch((err: Error) => {
        notifications.show({ message: `Couldn't change ${personLabel(member)}'s role: ${err.message}`, color: "red" });
        load();
      });
  };

  const remove = (member: ProjectMemberInfo) => {
    api
      .removeMember(projectId, member.user_id)
      .then(() => {
        notifications.show({ message: `Removed ${personLabel(member)} from this project.`, color: "green" });
        load();
        onChanged?.();
      })
      .catch((err: Error) => notifications.show({ message: `Couldn't remove ${personLabel(member)}: ${err.message}`, color: "red" }));
  };

  return (
    <Stack gap="sm">
      <Text size="xs" c="dimmed">
        Changes here are saved straight away.
      </Text>
      {members === null ? (
        <Loader size="sm" />
      ) : (
        <Stack gap="xs" data-testid="member-list">
          {members.map((member) => (
            <Group key={member.user_id} justify="space-between" wrap="nowrap" gap="xs" data-testid="member-row">
              <div style={{ minWidth: 0 }}>
                <Text size="sm" fw={500} truncate>
                  {member.display_name}
                </Text>
                {member.display_name !== member.auth_subject && (
                  <Text size="xs" c="dimmed" truncate>
                    {member.auth_subject}
                  </Text>
                )}
              </div>
              {member.project_admin ? (
                <Text size="sm" c="dimmed" style={{ flexShrink: 0 }}>
                  Owner (admin)
                </Text>
              ) : (
                <Group gap={4} wrap="nowrap" style={{ flexShrink: 0 }}>
                  <Select
                    size="xs"
                    w={96}
                    data={ROLES}
                    value={member.role}
                    allowDeselect={false}
                    aria-label={`Role for ${member.auth_subject}`}
                    onChange={(value) => value && value !== member.role && changeRole(member, value as ProjectRole)}
                  />
                  <RemoveButton name={personLabel(member)} onConfirm={() => remove(member)} />
                </Group>
              )}
            </Group>
          ))}
        </Stack>
      )}

      <Divider label="Add someone" labelPosition="left" mt="xs" />
      <PersonPicker key={added} people={people} members={members ?? []} onChange={setPick} />
      {pick?.isNew && (
        <Text size="xs" c="dimmed">
          They'll have access once they log in as “{pick.authSubject}”.
        </Text>
      )}
      <Select
        label="Role"
        data={ROLES}
        value={role}
        allowDeselect={false}
        onChange={(value) => value && setRole(value as ProjectRole)}
      />
      <Text size="xs" c="dimmed">
        {ROLE_HELP}
      </Text>
      <Group justify="flex-end">
        <Button onClick={add} disabled={!pick} loading={adding}>
          Add to project
        </Button>
      </Group>
    </Stack>
  );
}
