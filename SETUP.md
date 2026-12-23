# Setup (demo)

## 1. Deriv account and keys
1. Sign up at https://deriv.com (a demo account comes with it).
2. Go to https://developers.deriv.com, log in and register an app. Choose the **PAT** type. Copy the **App ID**.
3. In the dashboard's API tokens section, create a token with the **trade** scope. Copy it (shown only once).

## 2. Put the bot on your VPS (Ubuntu/Debian)
Copy the files into `~/bot`, then:

    sudo apt update && sudo apt install -y python3-venv
    cd ~/bot
    python3 -m venv venv
    ./venv/bin/pip install -r requirements.txt
    ./venv/bin/playwright install --with-deps chromium    # needed for trade screenshots
    cp env.example .env
    nano .env              # paste App ID and token
    chmod 600 .env

## Settings
Edit `config.ini` (`nano ~/bot/config.ini`), then run `sudo systemctl restart derivbot`.
Backtest again after any change.

## 3. Test
    ./venv/bin/python bot.py --check
    ./venv/bin/python backtest.py 180

Check the screenshots (places no trade):

    ./venv/bin/python screenshot.py --test

## 4. Run all the time
Create the service (`sudo nano /etc/systemd/system/derivbot.service`),
replacing YOURUSER with the output of `whoami`:

    [Unit]
    Description=Deriv swing bot
    After=network-online.target
    Wants=network-online.target

    [Service]
    User=YOURUSER
    WorkingDirectory=/home/YOURUSER/bot
    ExecStart=/home/YOURUSER/bot/venv/bin/python bot.py
    Restart=always
    RestartSec=30

    [Install]
    WantedBy=multi-user.target

Then:

    sudo systemctl daemon-reload
    sudo systemctl enable --now derivbot
    tail -f ~/bot/bot.log

Stop it with `sudo systemctl stop derivbot`. No cron is needed.
If you log in as root, the folder is `/root/bot` instead of `/home/YOURUSER/bot`.

The bot uses the demo account unless you add `DERIV_REAL=yes` to `.env`.
