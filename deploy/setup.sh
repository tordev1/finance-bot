#!/bin/sh
# One-time server setup (Ubuntu, user "ubuntu"). Run from /home/ubuntu/finance-bot.
set -e
sudo apt-get update
sudo apt-get install -y python3-venv sqlite3 git
sudo timedatectl set-timezone Asia/Tashkent
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
mkdir -p data
[ -f .env ] || { cp .env.example .env; echo ">>> Edit .env (BOT_TOKEN, OWNER_ID) then re-run"; exit 1; }
chmod 600 .env
chmod +x deploy/backup.sh
sudo cp deploy/finance-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now finance-bot
( crontab -l 2>/dev/null | grep -v backup.sh; echo "0 3 * * * /home/ubuntu/finance-bot/deploy/backup.sh" ) | crontab -
systemctl --no-pager status finance-bot
