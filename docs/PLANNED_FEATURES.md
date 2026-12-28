# Planned features

Features we want but haven't built yet. Each entry says what's wanted,
what already exists for it, and what has to be decided before building.

## People index

**Wanted:** keep track of the people the journal mentions. Each person
gets a page listing every entry they appear in. Different spellings and
forms of one name ("Elder Smith", "Smith", "E. Smith") are merged into
one person, and each person can have a role (companion, member, ...) and
notes.

**Already there:** the database tables, and nothing else.
- `people` (`Person` in `app/models.py`): `canonical_name`, `role`, `notes`.
- `mentions` (`Mention`): links a person to an entry and a page, with the
  name as written there (`surface_form`).
- Both tables are empty, and nothing creates rows in them. Project
  deletion already removes them.

The old create, list and merge routes were removed on 2026-12-22. They
were unused scaffolding, and create made a second copy of a person on a
double-click (audit #26). Build them again with the feature.

**Tried on 2026-12-28, then tabled.** One notebook (161 pages, 127,000
characters, mostly reviewed) was read by `claude -p` with Sonnet 5.5, on
the plan, with no API credit used. The scripts and full results are in
`.scratch_people_trial/` on the dev machine, which git ignores because the
results hold real names.

How it worked:
- **The model reads the text and lists each person.** For each one it
  gives the name, every spelling as written, a kind (missionary, met in
  Brazil, family or friend, public figure), a few words on who they are,
  and "maybe the same as".
- **Plain code then finds every place each spelling appears.** It matches
  whole words and capitals, across line breaks too. That gives the exact
  page and line for free, and it can run again after every edit. The
  model is never asked where names are.

Three ways of running it, compared:

| | Calls | `claude -p` time | People | Name mentions found |
|---|---|---|---|---|
| Whole notebook + 4 parts, merged by code (matching spellings) | 5 | 5.5 min | 97 | 330 |
| 4 parts + one merge call that sees only the parts' lists | 5 | 1.5 min | 97 | 326 |

The third way was the whole-notebook call on its own: 83 people, and its
spellings found 87% of the mentions all five calls' spellings found. That
was measured before the line-break fix below.

What it showed:
- **One call on the whole notebook misses things.** The parts found 6
  people it left out entirely, plus 8 public figures. They also found
  short forms ("Smith" for "Elder Smith") of 15 of its people.
- **Grouping worked well both ways.**
  - Misspellings and nicknames were joined into one person.
  - Two people with the same first name were kept apart, with the shared
    name left to sort by hand.
  - The merge call recognized the writer on its own.
- **The merge call beat the code merge.**
  - It kept a husband and wife apart ("Pres. X" and "Sis. X"), whom the
    whole-notebook call had put together.
  - Two entries known only by a shared first name went to the right one
    of two people, by their notes. The code merge could only ask which
    one.
  - It used each of the 145 entries exactly once.
  - It lost 3 mentions that only the whole-notebook call had (two of them
    a shop's name).
- **Public and scripture figures** were about 15% of the people.

Problems found:
- **A name broken across two lines wasn't found.** Fixed in the trial by
  searching each page as one text: five people went from 0 mentions to
  found.
- **A spelling naming two people** ("Elders Smith and Jones", "Grandpa +
  Grandma Smith") credits both people's mention to one of them.
  - The trial dropped such spellings. That lost the only mention of one
    person, and a "contains ' e '" rule would also drop Portuguese
    surnames like "Ferreira e Silva".
  - Better, and not done yet: the model marks a spelling as naming
    several people, and the mention counts for each of them.
- **Very short spellings** ("D", initials) match too much, so they should
  go to review.

If it's picked up again:
- **Plan:** parts of about 33,000 characters (about 45 pages), then one
  merge call. That's roughly 1–3 minutes of `claude -p` a notebook.
  - Run it when a notebook is fully transcribed, and again when its
    review is done, since review fixes spellings.
  - The search re-runs free after any edit.
- **Review page (proposed, not decided):** it shows only mentions under a
  name several people share, very short spellings and "maybe the same"
  pairs. Everything else is applied automatically.
- **`claude_cli` needs a new endpoint for this.**
  - **The text goes in on stdin,** since a whole part is too long for a
    command-line argument.
  - **Flags:** `--system-prompt`, `--json-schema`, `--tools ""` and
    `--no-session-persistence`.
  - **Timeout:** minutes, not `/transcribe`'s 120 s.
  - **It must use the service's own staged HOME,** not a copy of the
    credential, because a refresh token can only be used once.
  - **Its calls count toward the `claude -p` call limits,** which the
    trial's didn't, and they follow the paid-call rules: a limit per
    notebook, and a stop after failures in a row.
- **API cost, as `claude -p` reported it:** about $0.39 for the five Sonnet
  calls on this notebook, and $0.13 for the merge call. The plan doesn't
  bill this. Haiku through the API would be cheaper, but wasn't tried.

**To decide first:**
- **What counts as the same person.** Two different people can share a
  name, so "same name = same person" is wrong as a rule. Duplicate checks
  (and the double-click guard) depend on this. The trial's answer: the
  model groups by its notes on who each person is, and a name that several
  people share goes to review.
- **How mentions get made:** found by the model and the search (as
  tried), with corrections by hand on the review screen.
- **Who counts:** whether public, historical and scripture figures are in
  the index, or in a section of their own.
- **Entries are rebuilt on every stitch.** `app/services/stitch.py`
  deletes and recreates a notebook's entries, and doesn't touch mentions.
  A mention tied to an `entry_id` (as the table has it now) would point at
  nothing after the next save, or block the rebuild. So it should hang on
  something that survives a rebuild, like the page and line, and the
  entry should be worked out from those.
- **Where it shows:** a people screen, names linked in the reader, and
  whether exports include an index.
