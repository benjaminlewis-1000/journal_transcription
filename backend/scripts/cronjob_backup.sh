#!/bin/sh
# Host cron entry point -- add via `crontab -e`, not tracked here. Own
# lock, separate from other backup jobs on this host. Mirrors
# finance_projections/backend/scripts/cronjob_backup.sh.
flock -n /tmp/backup_journal_transcription.lock -c \
    "/usr/bin/python3 /home/benjamin/git_repos/journal_transcription/backend/scripts/backup.py >> /mnt/fast_storage/backups/journal_transcription/backup.log 2>&1"
