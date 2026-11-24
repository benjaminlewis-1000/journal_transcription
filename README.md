# Journal Transcription

Self-hosted app that turns scanned handwritten journal pages into a dated,
searchable journal, with a human review step only where the machine is
unsure. See `docs/SETUP.md` to configure Google Drive and Anthropic access,
and `CLAUDE.md` for the architecture and command reference.

## Quick start

```
cp .env.example .env   # fill in per docs/SETUP.md
mkdir -p secrets
docker compose up -d --build
docker compose exec api alembic upgrade head
```

Then open the frontend (behind your Authelia proxy) and, as a
`journal-admins` member, create your first project from the admin panel.
