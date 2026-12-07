#!/bin/sh
# Daily SQLite backup, keeps 14 days.
# crontab: 0 3 * * * /home/ubuntu/finance-bot/deploy/backup.sh
set -e
DIR=/home/ubuntu/finance-bot/data
mkdir -p "$DIR/backups"
sqlite3 "$DIR/finance.db" ".backup '$DIR/backups/finance_$(date +%F).db'"
find "$DIR/backups" -name 'finance_*.db' -mtime +14 -delete
