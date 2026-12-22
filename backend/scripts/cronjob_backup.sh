#!/bin/sh
# Host cron entry point -- add via `crontab -e`, not tracked here, e.g.
#   25 2 * * * bash <this repo>/backend/scripts/cronjob_backup.sh
# Own lock, separate from other backup jobs on this host. The backup folder
# comes from JOURNAL_BACKUP_DIR in the repo's .env (host paths stay out of
# this public repo); backup.py reads it there too.
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
BACKUP_DIR="$(sed -n 's/^JOURNAL_BACKUP_DIR=//p' "$REPO/.env" | tr -d "\"'")"
if [ -z "$BACKUP_DIR" ]; then
    echo "JOURNAL_BACKUP_DIR isn't set in $REPO/.env -- not backing up" >&2
    exit 1
fi
flock -n /tmp/backup_journal_transcription.lock -c \
    "/usr/bin/python3 '$REPO/backend/scripts/backup.py' >> '$BACKUP_DIR/backup.log' 2>&1"
