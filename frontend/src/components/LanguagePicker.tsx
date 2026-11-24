import { Group, MultiSelect, Text, Tooltip } from "@mantine/core";
import { IconInfoCircle } from "@tabler/icons-react";
import { LANGUAGES } from "../constants/languages";

interface LanguagePickerProps {
  value: string[];
  onChange: (codes: string[]) => void;
  label?: string;
}

/** Multi-select of major world languages, by ISO 639-1 code -- used for a
 * project's `languages` field, which the transcription engine prompt uses
 * to know what it's reading. English is a sensible default when creating
 * a project (most likely case), but it's just a pre-selected value the
 * caller passes in, not enforced here -- a Portuguese-only journal with no
 * English at all is a real case (see the mission journals this app was
 * first built for).
 */
export default function LanguagePicker({ value, onChange, label = "Languages" }: LanguagePickerProps) {
  const data = LANGUAGES.map((l) => ({ value: l.code, label: l.name }));

  return (
    <MultiSelect
      label={
        <Group gap={4}>
          <Text size="sm" fw={500}>
            {label}
          </Text>
          <Tooltip
            multiline
            w={280}
            label="Which language(s) appear in these pages. Helps the transcription engine read mixed-language handwriting correctly -- add every language that shows up, not just the primary one."
          >
            <IconInfoCircle size={14} style={{ cursor: "help" }} />
          </Tooltip>
        </Group>
      }
      placeholder="Search languages..."
      data={data}
      value={value}
      onChange={onChange}
      searchable
      clearable
      nothingFoundMessage="No matching language"
    />
  );
}
