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

**To decide first:**
- **What counts as the same person.** Two different people can share a
  name, so "same name = same person" is wrong as a rule. Duplicate checks
  (and the double-click guard) depend on this.
- **How mentions get made:** by hand on the review or reading screen,
  suggested by the transcription (it already reads every name), or both.
- **Entries are rebuilt on every stitch.** `app/services/stitch.py`
  deletes and recreates a notebook's entries, and doesn't touch mentions.
  A mention tied to an `entry_id` (as the table has it now) would point at
  nothing after the next save, or block the rebuild. So it should hang on
  something that survives a rebuild, like the page and line, and the
  entry should be worked out from those.
- **Where it shows:** a people screen, names linked in the reader, and
  whether exports include an index.
