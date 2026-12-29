# MCFTC — Music Collector from Telegram Channel

![Python](https://img.shields.io/badge/Python-3.10%2B-blue)
![License](https://img.shields.io/badge/License-MIT-green)
![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20Termux-lightgrey)

**MCFTC** collects new music from the Telegram channels you follow and
forwards it to your own channel — automatically, without duplicates,
and without ever losing track of where it stopped.

It is a single Python file. Run it manually from a simple menu, put
it on a schedule, or leave it running always-on on a server and
control it from a Telegram bot.

[Persian guide / راهنمای فارسی](README_FA.md)

## Contents

- [What is MCFTC?](#what-is-mcftc)
- [Before you start](#before-you-start)
- [Installation](#installation)
- [First setup, step by step](#first-setup-step-by-step)
- [Daily use: the manual menu](#daily-use-the-manual-menu)
- [Telegram bot: setup and commands](#telegram-bot-setup-and-commands)
- [Command-line modes](#command-line-modes)
- [Running on a server](#running-on-a-server)
- [How offsets, duplicates and state sync work](#how-offsets-duplicates-and-state-sync-work)
- [Data layout and security](#data-layout-and-security)
- [Configuration](#configuration)
- [Troubleshooting](#troubleshooting)
- [License](#license)
- [Author](#author)

---

## What is MCFTC?

Following dozens of music channels by hand is impossible. MCFTC does
the boring part for you:

- It scans every source channel and forwards only the **new** audio.
- It remembers the last processed message in every channel, so
  nothing is sent twice and nothing is skipped — even after a crash,
  a power cut, or a week offline.
- The same song posted by several channels is sent **once**.
- Every song keeps a clean caption with a link back to the original
  post.
- You can run it from your phone, your computer, or a small server,
  and control all of it from a Telegram bot.

```text
source channels ──► MCFTC ──► your main channel
                       │
                       ├─ offsets: where it stopped in each channel
                       ├─ duplicate index: what was already sent
                       └─ state group: shared files for every device
```

## Before you start

You need:

1. **Python 3.10 or newer** on the device that will run MCFTC.
2. **A Telegram account.** The collector reads channels with your
   user session, so the account must be a member of any private
   source channels and an **admin with post permission** in your
   main channel (and in your test channel, if you use one).
3. **Telegram API credentials** (free):
   - Go to [my.telegram.org](https://my.telegram.org) and log in.
   - Open **API development tools**.
   - Create an app with any name and short name.
   - Copy the **api_id** and **api_hash**. Keep the hash secret.
4. Optional but recommended: **a Telegram bot** for remote control.
   Talk to [@BotFather](https://t.me/BotFather), send `/newbot`,
   choose a name and username, and copy the token. Keep it secret.
5. Optional but recommended: **a private Telegram group** for shared
   state, so phone, computer and server always continue from the
   same point. Only you and your bot should be in it.

## Installation

### Windows

```powershell
git clone https://github.com/al13tarr/mcftc.git
cd mcftc
py -m pip install -r requirements.txt
py mcftc.py
```

No Git? Download the ZIP from GitHub, extract it, open a terminal in
the folder, and run the last two commands.

### Linux / macOS

```bash
git clone https://github.com/al13tarr/mcftc.git
cd mcftc
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python mcftc.py
```

### Termux (Android)

```bash
pkg update && pkg install python git
git clone https://github.com/al13tarr/mcftc.git
cd mcftc
pip install -r requirements.txt
python mcftc.py
```

Dependencies (`telethon`, `rich`, `cryptography`, `python-socks`,
`PySocks`) are also installed automatically on first run if missing.

## First setup, step by step

Run `python mcftc.py`. You will see the main menu:

```text
 [1] Run Collector
 [2] Telegram Login / Logout
 [3] Source Channels
 [4] Main Channel (Target)
 [5] Proxy
 [6] Caption
 [7] State Sync
 [8] Telegram Bot
 [9] Duplicate Filter
 [0] Exit
```

Do the steps in this order the first time.

### Step 1 — Log in: menu `[2]`

Enter your **API ID**, **API hash**, phone number (with country
code), the login code Telegram sends you, and your two-step
verification password if you have one.

The session is stored **encrypted** in `mcfc_data/essential/` on this
device only. You log in once; later runs reuse the session.

> Logging out from this menu deletes the session and credentials.
> You would have to log in again, and a saved bot token becomes
> unusable, so only log out when you really mean it.

### Step 2 — Proxy, only if needed: menu `[5]`

Skip this if Telegram connects directly. If your network needs a
proxy, enter it as `address:port` (for example `127.0.0.1:1080`),
then the optional username and password. Enter `d` to disable the
proxy, or just press Enter to change nothing.

A proxy that points to `127.0.0.1` only works on that same device.
On a server, either use a direct connection or set the
`MCFTC_PROXY_URL` environment variable for that host.

### Step 3 — Source channels: menu `[3]`

Type the channels to collect from, separated by commas:

```text
@channel_one, @channel_two, @channel_three
```

- New channels are **added** to the existing list; the list is not
  replaced.
- To delete one, enter `d`, then the number shown in the list.
- Press Enter to cancel without changes.
- For private channels, your account must already be a member.

### Step 4 — Main channel: menu `[4]`

Enter your channel username or ID, for example `@my_music_channel`.
Your account must be an admin there with permission to post.

Enter `d` to clear the target, or press Enter to keep it unchanged.
Whenever you change the target, double-check it before the next main
run — the program prints `Sending to: ...` at the start of every run.

### Step 5 — Caption: menu `[6]`

The default caption is:

```text
{time}
<a href="{link}">🎵 {channel}</a>
{custom}
```

- `{time}` — original message time
- `{link}` — link to the original message
- `{channel}` — source channel name
- `{custom}` — your own text

Type plain text to use it as your custom line, type a full template
(containing `{time}` or `{link}`) to replace the template, enter
`r` to reset to the default, or press Enter to keep it unchanged.

### Step 6 — Duplicate filter: menu `[9]`

Songs with exactly the same file size **and** duration as a song
sent in the last N days are skipped. The default is **7 days**.
Enter a number of days (`0` turns the filter off), or press Enter
to keep it unchanged.

Title and performer are deliberately ignored, because source
channels add their own tags to the same song.

### Step 7 — Shared state group: menu `[7]` (recommended)

This keeps channels, offsets and settings identical on every
device.

1. Create a **private** Telegram group. Add only yourself and your
   bot, and make the bot an **admin**. Turn off auto-delete for
   messages in the group.
2. In the menu choose `[7]`, then `s`, and paste the group invite
   link, `@username`, or numeric ID (`-100...`).
3. On the device that already has your correct channels and
   offsets, choose `[7]` then `u` (**push**) for the first upload.
4. On every other device, choose `[7]` then `p` (**pull**).

After that, every main run pulls the latest state before collecting
and pushes the updated state when it finishes. Choose `l` in this
menu only if you want local-only mode with no group.

Secrets (session, API hash, bot token, proxy) are **never** uploaded
to the state group — only channels, offsets, target, caption,
duplicate index and settings.

### Step 8 — Telegram bot: menu `[8]` (recommended)

1. Create the bot with [@BotFather](https://t.me/BotFather)
   (`/newbot`) if you have not already.
2. In the menu choose `[8]` and paste the bot token. The input is
   hidden, and the token is saved encrypted in
   `mcfc_data/essential/bot_token.enc`. From then on, the bot starts
   automatically in the background whenever you run the script.
3. **Add yourself as the first admin.** Open your bot in Telegram
   and send `/myid`. It replies with your numeric ID. Then set it
   in the environment and restart the script:

   ```bash
   # Linux / Termux
   export MCFTC_ADMIN_IDS=123456789
   python mcftc.py
   ```

   ```powershell
   # Windows PowerShell
   $env:MCFTC_ADMIN_IDS = "123456789"
   py mcftc.py
   ```

   Until at least one admin exists, the bot stays locked and only
   answers `/myid`. After that, you can add more admins from inside
   the bot with `/addadmin <id>` (they send `/myid` first).
4. Send `/start` to the bot. You should get the welcome guide, and
   `/status` should show your channels, target and offsets.

While the bot is running, menu `[8]` offers: `[1]` keep running,
`[2]` stop the bot, `[3]` stop it and delete the saved token.

> The bot only answers while an MCFTC process is running somewhere.
> For an always-answering bot, use serve mode on a server — see
> [Running on a server](#running-on-a-server). Only one instance can
> own the bot at a time; if another device already runs it, a second
> copy simply does not poll.

### Step 9 — Test channel and first test run

Create a separate test channel and make your account an admin there.
Then tell MCFTC its name:

```bash
# Linux / Termux
export MCFTC_TEST_TARGET=your_test_channel
```

```powershell
# Windows PowerShell
$env:MCFTC_TEST_TARGET = "your_test_channel"
```

Now test safely, in this order:

1. Menu `[1]` → `[3]` **Dry run** — scans and reports what would be
   sent, sends nothing.
2. Menu `[1]` → `[2]` **Test run** — sends to the test channel.
   Offsets are not consumed, so the same songs can be collected
   again by the real run.
3. Check the test channel and the report. If everything looks
   right, do the real run: menu `[1]` → `[1]`, then confirm with
   `y`.

## Daily use: the manual menu

- `[1] Run Collector` — `[1]` main run (asks for confirmation),
  `[2]` test run, `[3]` dry run, Enter cancels.
- `[2] Telegram Login / Logout`
- `[3] Source Channels` — add with a comma-separated list, `d` then
  a number deletes one.
- `[4] Main Channel (Target)` — set or clear (`d`) the target.
- `[5] Proxy` — set `address:port`, or `d` to disable.
- `[6] Caption` — custom text, full template, or `r` for default.
- `[7] State Sync` — `s` set group, `p` pull, `u` push, `l` local
  mode.
- `[8] Telegram Bot` — start, stop, or delete the saved token.
- `[9] Duplicate Filter` — window in days, `0` = off.
- `[0] Exit`

After editing channels, target, caption or the duplicate filter,
the program offers to push the change to the state group right away.

**Stopping a run gracefully:** press **Enter** (or `q` then Enter),
send `/stop` to the bot, or press **Ctrl+C once**. The current
message finishes, offsets are saved, state is pushed, a report is
sent, and you return to the menu. Pressing Ctrl+C a second time
forces an immediate exit.

**Reading the run report:** it shows the device, duration, target,
channels checked / OK / with problems, messages checked, audio
found, sent, duplicates skipped (with links), incomplete messages,
and problem channels with reasons. Problem channels are also
reported to bot admins automatically. The full log of every run is
saved on the device in `mcfc_data/logs/` (the newest 30 are kept),
the bot sends it as a file after each run, and `/log` sends the
latest one again — useful when the host console history is short.

## Telegram bot: setup and commands

Setup is [Step 8 above](#step-8--telegram-bot-menu-8-recommended).
Once you are an admin, these commands work:

| Command | What it does |
| --- | --- |
| `/start` | Welcome guide |
| `/help` | Command list |
| `/status` | Status, channels, target, offsets, last run report |
| `/log` | Send the latest full run log file |
| `/run test` | Test run to the test channel, offsets untouched |
| `/run confirm` | Main run to your channel |
| `/dryrun` | Scan only, send nothing |
| `/stop` | Stop the running collector gracefully |
| `/channels` | List source channels |
| `/addchannel @name` | Add a source channel |
| `/delchannel @name` | Remove a source channel |
| `/target` | Show the main channel |
| `/settarget @name confirm` | Change the main channel |
| `/caption` | Show the caption template |
| `/caption <text>` | Set the caption template |
| `/dedupe` | Show the duplicate-filter window |
| `/dedupe 7` / `/dedupe 0` | Set the window / turn it off |
| `/proxy` / `/proxy off` | Proxy settings / turn proxy off |
| `/statechat` | State group settings |
| `/sync pull` | Download the latest state from the group |
| `/sync push` | Upload state to the group |
| `/admins` | List bot admins |
| `/addadmin 123456789` | Add an admin (they send `/myid` first) |
| `/deladmin 123456789` | Remove an admin |
| `/myid` | Your numeric ID and this chat ID |

Notes:

- Only admins can use the bot; everyone else gets `Unauthorized`.
- While a run is in progress, commands that change things wait
  until it finishes. `/stop` and `/status` always work.
- `/stop` stops the collector on the same host where the bot
  process is running.
- Admins added with `/addadmin` are stored on that device. Admins
  from the `MCFTC_ADMIN_IDS` environment variable cannot be removed
  from inside the bot.

## Command-line modes

```bash
python mcftc.py                                  # manual menu
python mcftc.py --run                            # one main run (cron)
python mcftc.py --dry-run --limit-channels 3     # scan only
python mcftc.py --run --target your_test_channel # test run
python mcftc.py --serve                          # bot + scheduler, every 3h
python mcftc.py --serve --interval-hours 0.5     # every 30 minutes
python mcftc.py --serve --run-on-start           # run immediately at start
python mcftc.py --bot                            # bot control only
python mcftc.py --sync pull                      # download state
python mcftc.py --sync push                      # upload state
python mcftc.py --check                          # offline config check
python mcftc.py --stop                           # stop a running collector
python mcftc.py --run --max-send 100             # cap sends per run
python mcftc.py --help                           # all options
```

Test and dry runs never consume offsets and never push state. A
main run pulls state first; if the state group is unreachable, it
stops before sending instead of risking duplicates.

## Running on a server

Serve mode is made for this: **one process** keeps the bot answering
and runs the collector on schedule. No web address, domain or open
port is needed — the bot uses long polling. 256 MB RAM and 1 GB disk
are plenty.

Before moving to a server:

1. Push your latest state from your current device
   (`python mcftc.py --sync push`, or menu `[7]` → `u`).
2. Close MCFTC on your phone and computer, so only the server owns
   the bot and the schedule. Never run two instances at once.

### Option A — Linux VPS with systemd (recommended)

```bash
sudo apt update && sudo apt install -y python3 python3-venv git
git clone https://github.com/al13tarr/mcftc.git
cd mcftc
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Copy your `mcfc_data/essential/` folder from your current device to
the server (for example with `scp` or SFTP over SSH). This folder
contains your session and bot token — transfer it privately, never
through a public link or a Git repository. Then lock it down:

```bash
chmod 700 mcfc_data mcfc_data/essential
chmod 600 mcfc_data/essential/*
```

Create the service file `/etc/systemd/system/mcftc.service`
(adjust the user and paths):

```ini
[Unit]
Description=MCFTC music collector
After=network-online.target
Wants=network-online.target

[Service]
User=youruser
WorkingDirectory=/home/youruser/mcftc
Environment=MCFTC_ADMIN_IDS=123456789
Environment=MCFTC_TEST_TARGET=your_test_channel
Environment=MCFTC_DEVICE_NAME=Server
ExecStart=/home/youruser/mcftc/.venv/bin/python mcftc.py --serve --interval-hours 3
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

Start it and watch the logs:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now mcftc
journalctl -u mcftc -f
```

You should see `Serve mode: bot + collector every 3.0h` and
`Bot @YourBot is running`. The first scheduled run happens after
the interval (add `--run-on-start` to the `ExecStart` line if you
want one immediately at every start).

### Option B — Hosting panel / container

If your host gives you a file manager, a startup command and
environment variables:

1. Create a **Python app**. No domain or instance add-on is needed.
2. Upload `mcftc.py`, `requirements.txt` and your `mcfc_data/`
   folder to the app root. Make sure the storage is **persistent**,
   so `mcfc_data/essential/` survives restarts.
3. Set the startup command:

   ```bash
   python mcftc.py --serve --interval-hours 3
   ```

   If the panel installs `requirements.txt` automatically, keep
   that enabled. If it asks for a main file, use `mcftc.py`.
4. If the panel supports environment variables, set
   `MCFTC_ADMIN_IDS`, `MCFTC_TEST_TARGET` and `MCFTC_DEVICE_NAME`.
   If it does not, the saved files in `essential/` already carry
   your token, admins and state group.
5. Do **not** enable the panel's cron/schedules for MCFTC — serve
   mode already includes the schedule, and a second trigger would
   start a competing instance.
6. Start the app and check the logs for `Serve mode` and
   `Bot @YourBot is running`.

### Option C — Termux or a home computer

```bash
nohup python mcftc.py --serve --interval-hours 3 > mcftc.log 2>&1 &
```

or run it inside `tmux`/`screen` so you can reattach later. The
device must stay on and online for the bot and schedule to work.

### After the server starts: verify

1. Send `/status` to the bot. Channels, main target and offsets
   should match your setup. If they show `0` / `(not set)`, send
   `/sync pull`, then `/status` again.
2. Send `/run test` and confirm songs arrive in the test channel
   and the report looks right.
3. Only then let the schedule take over, or send `/run confirm`
   for an immediate main run.

### Updating MCFTC on the server

Stop the service/app, replace **only `mcftc.py`** with the new
version, keep your `mcfc_data/` folder untouched, and start again.
Check the logs and `/status` after updating.

### Moving to another host

Push state from the old host, stop it completely, copy
`mcftc.py`, `requirements.txt` and `mcfc_data/essential/` to the
new host, start serve mode there, then verify with `/status` and
`/run test`. State is pulled from the group automatically, so
collection continues exactly where it stopped.

## How offsets, duplicates and state sync work

**Offsets.** For every source channel, MCFTC stores the ID of the
last processed message. A channel with no offset sends its last 10
messages; after that, only newer messages are collected. The offset
is saved after every processed message, so a crash or power cut
loses at most the message that was in flight. Offsets only ever move
forward, and state files are written atomically, so a restart
mid-write cannot truncate them. As a safety guard, if a channel's
offset is abnormally far behind (more than 300 messages) **and** the
backlog starts more than 7 days ago — the sign of a regressed or
hand-edited offset — only its last 10 messages are processed
instead of resending the whole history, and the report says so.
Normal backlogs are never touched. A message that can never be
forwarded (protected channel) is skipped so the channel is not
blocked on it forever, and a long Telegram flood wait ends the run
gracefully, leaving the remaining channels for the next run.

**Duplicates.** Each sent song is fingerprinted by exact file size +
exact duration and kept in a rolling index (7 days by default). A
song matching the index is skipped, and the offset still advances
past it. On the first main run with an empty index, MCFTC seeds it
from your main channel's recent posts, so songs already there are
not re-sent. Songs without size or duration metadata are always
sent.

**State sync.** With a state group configured, a main run pulls the
newest state files before collecting and pushes the updated files at
the end. Offsets and the duplicate index are merged by keeping the
largest value per channel, on pull as well as on push, so a stale
copy can never move an offset backwards. You can also edit a state file by hand and upload it to
the group with the exact same filename — the newest copy wins, no
caption needed. Test and dry runs pull but never push.

## Data layout and security

```text
mcfc_data/
  essential/        # per-device secrets — never synced, never shared
    session.file.enc
    api_creds.enc
    key.key
    local_config.json
    bot_token.enc   # optional, encrypted
    proxy.json      # optional, device-specific
  backup/           # local cache of the shared state
    channels.txt
    last_offsets.txt
    target_chat.txt
    caption_template.txt
    sent_index.txt
    settings.json
  logs/             # full run logs, this device only (newest 30)
```

- `essential/` must exist on every device that runs MCFTC. Back it
  up privately; without it you must log in again.
- `backup/` is only a cache of the state group. It can be deleted
  and is recreated on the next pull.
- Never commit or share `essential/`, your session, API hash, or
  bot token. The included `.gitignore` already excludes
  `mcfc_data/`.
- Keep the state group private: only you and your bot, no casual
  chat, auto-delete off.
- If a bot token ever leaks, revoke it immediately with @BotFather
  and save the new one.

## Configuration

Environment variables override the saved settings:

| Variable | Purpose |
| --- | --- |
| `MCFTC_BOT_TOKEN` | Bot token (overrides the saved encrypted token) |
| `MCFTC_ADMIN_IDS` | Comma-separated numeric bot admin IDs |
| `MCFTC_TEST_TARGET` | Test channel for safe runs |
| `MCFTC_INTERVAL_HOURS` | Serve-mode interval (default `3`) |
| `MCFTC_MAX_SEND` | Per-run send cap (`0` = unlimited) |
| `MCFTC_STATE_CHAT` | State group ID, @username, or invite link |
| `MCFTC_STATE_MODE` | `local` or `telegram` |
| `MCFTC_PROXY_URL` | Per-host proxy, e.g. `socks5://host:port` |
| `MCFTC_DEDUPE_DAYS` | Duplicate-filter window in days |
| `MCFTC_DEVICE_NAME` | Device name shown in run reports |
| `MCFTC_BOT_AUTOSTART` | `0` disables bot auto-start in the menu |
| `MCFTC_DATA_DIR` | Custom data directory |
| `MCFTC_API_ID`, `MCFTC_API_HASH`, `MCFTC_SESSION` | Login without files |

## Troubleshooting

**The bot does not answer.**
An MCFTC process must be running (menu open, `--bot`, or `--serve`).
Check that the token is saved (menu `[8]`), that you are an admin
(send `/myid`), and that another device is not already running the
bot — only one instance can own it.

**`/status` shows channels 0, target not set, offsets 0.**
That device has an empty local cache and has not pulled yet. Send
`/sync pull` to the bot (or menu `[7]` → `p`), then check
`/status` again.

**"State group unavailable" and the run aborted.**
The state group could not be reached, so the run stopped before
sending to avoid duplicates from stale offsets. Check the group
link/ID (menu `[7]`), that your account and bot are still members,
and your connection, then run again.

**Songs are being skipped.**
They matched the duplicate filter: same file size and duration as a
song sent within the window. The report lists skipped duplicates
with links. Shorten the window or turn it off with `/dedupe 0` if
that is not what you want.

**A channel is listed as a problem channel.**
Its link changed, it became private, your account lost access, or
forwarding is restricted. The report gives the reason per channel.
Fix the username with `/channels` and `/delchannel` + `/addchannel`,
or rejoin the channel.

**Nothing new is sent.**
There may simply be no new audio since the offsets. Check with
`/dryrun`, which reports how many messages were checked and how
much audio was found.

**Telegram does not connect.**
Try menu `[5]` proxy settings, or `MCFTC_PROXY_URL` on that host.
Remember a `127.0.0.1` proxy only works on the device running the
proxy app.

**Session expired or login rejected.**
Log in again from menu `[2]`. If you changed your Telegram
password or revoked sessions, a fresh login is required.

**"A run is already in progress."**
Wait for the current run to finish, or stop it with `/stop`. Do not
start a second instance on another device at the same time.

## License

MIT — see [LICENSE](LICENSE). You are free to use, modify and share
this project.

---

## Author

- GitHub: [@al13tarr](https://github.com/al13tarr)
- Instagram: [@ali.mahmmudii](https://instagram.com/ali.mahmmudii)
- Telegram: [@al13tar](https://t.me/al13tar)
