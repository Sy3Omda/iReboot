# iReboot

Restart your router from Linux, manually or once a day. iReboot signs in with Chromium, checks whether the router comes back online, and writes a log. If you add a Discord webhook, it sends the result and the public IP before and after the restart, when available.

This was tested with the Huawei "5G CPE 5" web interface. Other firmware or languages may not work.

## 1. Install and configure

Use a Linux machine that can reach your router. Install Python 3.11 or newer and Chromium. On [Debian](https://packages.debian.org/stable/chromium), run:

```sh
sudo apt update
sudo apt install python3 python3-venv chromium ca-certificates tzdata
```

On Ubuntu, use the [Chromium snap](https://snapcraft.io/chromium):

```sh
sudo apt update
sudo apt install python3 python3-venv snapd ca-certificates tzdata
sudo snap install chromium
```

Then install the Python dependencies from the project folder:

```sh
python3 -m venv .venv
./.venv/bin/python -m pip install --only-binary=:all: -r requirements.txt
(umask 077; cp -n .env.example .env)
chmod 600 .env
```

Open `.env` and set `ROUTER_URL` to your router's login URL on the local network and `ROUTER_PASSWORD` to its password. Use single quotes around a password containing spaces or `#`.

Set `CHROME_PATH` to the installed browser's full path (`/usr/bin/chromium` on Debian or `/snap/bin/chromium` for the snap). iReboot uses that browser, so you don't need to download another one through Playwright. Run iReboot as a regular user so Chromium can use its sandbox.

iReboot defaults to `BROWSER_MODE=headless`, which does not need a desktop session. Set `BROWSER_MODE=headed` if you want to see the browser.

Leave `DISCORD_WEBHOOK_URL` blank if you don't want notifications. Use a private Discord channel if you enable it. Never publish `.env`.

## 2. Try it without restarting

```sh
./.venv/bin/python -m ireboot config-check
./.venv/bin/python -m ireboot run --dry-run
```

Look for `status=dry-run` and `restart_submitted=no`. The default log is `logs/router-restart.log`. If the router shows an unexpected dialog, iReboot stops rather than clicking through it.

To restart now, when a brief outage is okay:

```sh
./.venv/bin/python -m ireboot run --restart
```

After a restart, iReboot sends the Discord report only after the router accepts login again and the public-IP service responds. If either check runs out of retries, the result stays in the local log without a Discord failure message. Dry-run reports are unchanged.

## 3. Schedule it (optional)

On a system with systemd, set the daily time and timezone in `.env`. Keep headless mode for unattended runs:

```dotenv
RESTART_TIME=02:00
TIMEZONE=Asia/Riyadh
BROWSER_MODE=headless
```

Run the dry-run again with those settings. If it passes, install and enable the timer as your user (no `sudo`):

```sh
./.venv/bin/python scripts/install_user_service.py
systemctl --user enable --now ireboot.timer
systemctl --user list-timers ireboot.timer
```

Check the `NEXT` column. To change the schedule, edit `.env` and rerun the installer. To stop the schedule, run `systemctl --user disable --now ireboot.timer`. Starting `ireboot.service` directly requests a real restart.

Keep the machine on and connected to the router. For headless runs after logout or host reboot, you may need `loginctl enable-linger "$USER"`. An active calendar timer may run after the machine wakes from sleep. View service output with `journalctl --user -u ireboot.service -n 50`.

Made with ❤️ by [Sy3Omda](https://github.com/Sy3Omda).
