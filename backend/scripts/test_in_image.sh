#!/bin/bash
# Runs the backend tests on the production image's Python and SQLite
# (python:3.12-slim and its SQLite), not this machine's: a local venv is
# 3.11 with an older SQLite, so anything that differs only on 3.12 never
# showed up (audit #48).
#
# The code is streamed into a throwaway container of the api image with no
# network and no volumes: nothing live is touched, nothing can be sent
# anywhere. tests/private (real pages, gitignored) goes along if present
# and leaves with the container.
#
#   backend/scripts/test_in_image.sh                  # the whole suite
#   backend/scripts/test_in_image.sh tests/test_x.py  # pytest arguments
#
# The image is the one `docker compose build api` makes; IMAGE= picks
# another.
set -euo pipefail
cd "$(dirname "$0")/.."
IMAGE=${IMAGE:-journal_transcription-api}
tar --exclude=__pycache__ --exclude='*.pyc' --dereference -cf - app cli tests pytest.ini alembic alembic.ini \
  | docker run -i --rm --network none --entrypoint sh "$IMAGE" -c \
      'mkdir /t && tar -C /t -xf - && cd /t && python --version && python -c "import sqlite3; print(\"SQLite\", sqlite3.sqlite_version)" && exec python -m pytest -q -p no:cacheprovider "$@"' -- "$@"
