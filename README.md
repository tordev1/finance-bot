# Finance bot

Private Telegram finance bot (aiogram 3 + SQLite). Commands: /start, /balance, /report, /undo, /backup, /id.

## Deploy (Oracle Cloud Always Free, Ubuntu)

```sh
git clone https://github.com/tordev1/finance-bot.git ~/finance-bot
cd ~/finance-bot
sh deploy/setup.sh        # first run creates .env and stops
nano .env                 # set BOT_TOKEN and OWNER_ID
sh deploy/setup.sh        # installs + starts the service
```

No inbound ports needed (long polling is outbound only).

## Operate

```sh
journalctl -u finance-bot -f                          # logs
git pull && sudo systemctl restart finance-bot        # update
```

Daily backups go to `data/backups/` (14 days). `/backup` in Telegram sends you the DB file.
