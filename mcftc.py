#!/usr/bin/env python3
"""
Music Collector from Telegram Channel (MCFTC)

Manual use (original behaviour):
    python mcftc.py

Non-interactive / cron use:
    python mcftc.py --run
    python mcftc.py --dry-run --target <your_test_channel> --limit-channels 3
    python mcftc.py --run --target <your_test_channel> --limit-channels 3

Telegram-group state sync (shared between phone / computer / server):
    python mcftc.py --sync pull
    python mcftc.py --sync push

Telegram bot control (bot process must be running somewhere):
    MCFTC_BOT_TOKEN=... MCFTC_ADMIN_IDS=123456 python mcftc.py --bot

See README_FA.md for setup. Secrets (session / api creds / key / bot token)
are NEVER uploaded to the Telegram state group.
"""
import os, sys, subprocess, asyncio, argparse, hashlib, html, io, json, re, signal, socket, threading, time
import uuid
import urllib.request, urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

HELP_TEXT = """MCFTC - Music Collector from Telegram Channel

Manual menu:            python mcftc.py
Collector (cron):       python mcftc.py --run
Dry run (no sending):   python mcftc.py --dry-run --target <your_test_channel> --limit-channels 3
Test channel run:       python mcftc.py --run --target <your_test_channel> --limit-channels 3
State sync:             python mcftc.py --sync pull|push
Bot control:            python mcftc.py --bot
All-in-one (portable):  python mcftc.py --serve   # bot + scheduler every 3h
Offline config check:   python mcftc.py --check

Options: --target NAME  --limit-channels N  --state local|telegram
         --state-chat ID_OR_@USERNAME  --advance-offsets (test runs only, explicit)
Env: MCFTC_DATA_DIR, MCFTC_STATE_MODE, MCFTC_STATE_CHAT, MCFTC_BOT_TOKEN,
     MCFTC_ADMIN_IDS, MCFTC_API_ID, MCFTC_API_HASH, MCFTC_SESSION,
     MCFTC_INTERVAL_HOURS (default 3), MCFTC_MAX_SEND (0=unlimited),
     MCFTC_TEST_TARGET (test channel for safe runs)
"""
if any(a in sys.argv[1:] for a in ("-h", "--help")):
    print(HELP_TEXT); raise SystemExit(0)

def install_dependencies():
    required = [
        ("telethon", "telethon"),
        ("rich", "rich"),
        ("cryptography", "cryptography"),
        ("python-socks", "python_socks"),
        ("PySocks", "socks"),
    ]
    
    for pkg_name, import_name in required:
        try:
            __import__(import_name)
            continue
        except ImportError:
            pass
        
        installed = False
        for cmd in (
            [sys.executable, "-m", "pip", "install", pkg_name],
            ["pip", "install", pkg_name],
            [sys.executable, "-m", "pip", "install", pkg_name, "--break-system-packages"],
            ["pip", "install", pkg_name, "--break-system-packages"],
        ):
            if subprocess.call(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0:
                installed = True
                break
        
        if installed:
            try:
                __import__(import_name)
                continue
            except ImportError:
                pass
        
        if pkg_name in ("python-socks", "PySocks"):
            print(f"[Warning] {pkg_name} not installed. Proxy (SOCKS5) will not work.")
            print(f"         Install manually: {sys.executable} -m pip install {pkg_name}")
        else:
            raise RuntimeError(f"Required package '{pkg_name}' missing and could not be installed.")

if len(sys.argv) == 1 and os.environ.get("MCFTC_AUTO_INSTALL", "1") != "0":
    install_dependencies()

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.prompt import Prompt, IntPrompt
    from telethon import TelegramClient, types
    from telethon.sessions import StringSession
    from cryptography.fernet import Fernet
except ImportError as _e:
    print(f"Missing dependency: {_e.name or _e}")
    print("Install with:  python -m pip install -r requirements.txt")
    raise SystemExit(2)

CFG = Path(os.environ.get("MCFTC_DATA_DIR") or (Path(__file__).parent / "mcfc_data"))
# Organized data layout:
#   mcfc_data/essential/  MUST exist on every device/host: session, key,
#                         api creds, local config, proxy. Never synced.
#   mcfc_data/backup/     Local cache/backup of the shared state files.
#                         The Telegram state group is the source of truth;
#                         these are pulled/pushed automatically and can be
#                         deleted - the next run recreates them from the group.
ESSENTIAL_DIR = CFG / "essential"
BACKUP_DIR = CFG / "backup"
for _d in (CFG, ESSENTIAL_DIR, BACKUP_DIR):
    _d.mkdir(parents=True, exist_ok=True)

def _migrate_flat_layout():
    """Move old flat mcfc_data/* files into essential/ and backup/ once."""
    essential = ["session.file.enc", "key.key", "api_creds.enc",
                 "local_config.json", "proxy.json"]
    backup = ["channels.txt", "last_offsets.txt", "source_peer.txt",
              "target_chat.txt", "target_peer.txt", "caption_template.txt",
              "sent_index.txt", "settings.json"]
    moved = []
    for name, dest_dir in ([(n, ESSENTIAL_DIR) for n in essential]
                           + [(n, BACKUP_DIR) for n in backup]):
        src, dest = CFG / name, dest_dir / name
        if src.is_file() and not dest.exists():
            src.replace(dest); moved.append(name)
    if moved:
        print(f"Migrated old data files into essential/ and backup/: {moved}")

_migrate_flat_layout()

SESSION_FILE   = ESSENTIAL_DIR / "session.file.enc"
KEY_FILE       = ESSENTIAL_DIR / "key.key"
CREDS_FILE     = ESSENTIAL_DIR / "api_creds.enc"
PROXY_FILE     = ESSENTIAL_DIR / "proxy.json"
LOCAL_CONFIG_FILE = ESSENTIAL_DIR / "local_config.json"  # state chat id, admin ids, bot offset
BOT_TOKEN_FILE = ESSENTIAL_DIR / "bot_token.enc"  # encrypted, this device only, never synced
CHANNELS_FILE  = BACKUP_DIR / "channels.txt"
TARGET_FILE    = BACKUP_DIR / "target_chat.txt"
PEERS_FILE     = BACKUP_DIR / "source_peer.txt"
OFFSETS_FILE   = BACKUP_DIR / "last_offsets.txt"
CAPTION_FILE   = BACKUP_DIR / "caption_template.txt"
SENT_INDEX_FILE = BACKUP_DIR / "sent_index.txt"  # rolling duplicate index (default 7 days)
SETTINGS_FILE = BACKUP_DIR / "settings.json"     # shared settings (synced via state group)
LOCK_FILE      = BACKUP_DIR / ".mcftc.lock"
LOG_DIR        = CFG / "logs"  # full run logs, this device only, never synced
STOP_FILE      = BACKUP_DIR / "STOP"  # create this file to stop a running collector gracefully
# Files shared through the Telegram state group (kept locally in backup/).
# Deliberately EXCLUDES essential/ secrets (session, api creds, key, proxy).
STATE_FILES = ["channels.txt", "last_offsets.txt", "source_peer.txt",
               "target_chat.txt", "target_peer.txt", "caption_template.txt",
               "sent_index.txt", "settings.json"]
STATE_MARKER = "MCFTC_STATE_V1"
# Test channel for safe runs; override with MCFTC_TEST_TARGET=<your_test_channel>
TEST_TARGET = os.environ.get("MCFTC_TEST_TARGET", "mcftctest").strip().lstrip("@") or "mcftctest"

class _MCFTCConsole(Console):
    """Console that also mirrors plain text into the current run log file,
    so the full log survives even when the host console history is short."""
    log_file = None
    def print(self, *objects, **kwargs):
        super().print(*objects, **kwargs)
        if self.log_file:
            try:
                try:
                    from rich.text import Text
                except Exception:
                    Text = None
                parts = []
                for o in objects:
                    if isinstance(o, str):
                        if Text is not None:
                            try: parts.append(Text.from_markup(o).plain); continue
                            except Exception: pass
                        parts.append(re.sub(r"\[[^\]]*\]", "", o))
                    else:
                        parts.append(str(o))
                self.log_file.write(" ".join(parts) + "\n")
                self.log_file.flush()
            except Exception:
                pass

console = _MCFTCConsole()

def _start_run_log() -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # Keep only the newest 30 run logs so disk use stays tiny.
    logs = sorted(LOG_DIR.glob("run-*.log"), key=lambda f: f.stat().st_mtime)
    for old in logs[:-29]:
        try: old.unlink()
        except OSError: pass
    path = LOG_DIR / time.strftime("run-%Y%m%d-%H%M%S.log")
    console.log_file = open(path, "a", encoding="utf-8")
    console.print(f"[dim]Run log: {path}[/dim]")
    return path

def _stop_run_log():
    if console.log_file:
        try: console.log_file.close()
        except Exception: pass
        console.log_file = None

def _latest_run_log() -> Path | None:
    if not LOG_DIR.exists(): return None
    logs = sorted(LOG_DIR.glob("run-*.log"), key=lambda f: f.stat().st_mtime)
    return logs[-1] if logs else None

# Safety guard: a channel whose offset is abnormally far behind AND whose
# backlog starts more than 7 days ago is treated as a regressed/corrupt
# offset: only its last 10 messages are processed instead of resending
# the whole history. Normal backlogs (even a missed day, ~200) are untouched.
BACKLOG_GUARD_MESSAGES = 300
BACKLOG_GUARD_DAYS = 7

def _atomic_write_bytes(path: Path, data: bytes):
    """Write via a temp file + os.replace so a crash/restart mid-write can
    never leave a truncated state file behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "wb") as f:
        f.write(data); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)

def _atomic_write_text(path: Path, text: str):
    _atomic_write_bytes(path, text.encode("utf-8"))

def _fernet():
    if not KEY_FILE.exists():
        KEY_FILE.write_bytes(Fernet.generate_key())
    return Fernet(KEY_FILE.read_bytes())

def _enc(data: str) -> bytes:   return _fernet().encrypt(data.encode())
def _dec(data: bytes) -> str:   return _fernet().decrypt(data).decode()

def _load_session() -> StringSession | None:
    env_session = os.environ.get("MCFTC_SESSION", "").strip()
    if env_session:
        return StringSession(env_session)
    if not SESSION_FILE.exists(): return None
    return StringSession(_dec(SESSION_FILE.read_bytes()))

def _save_session(session: StringSession):
    SESSION_FILE.write_bytes(_enc(session.save()))

def _load_creds() -> tuple[int, str] | None:
    env_id, env_hash = os.environ.get("MCFTC_API_ID", "").strip(), os.environ.get("MCFTC_API_HASH", "").strip()
    if env_id and env_hash:
        return (int(env_id), env_hash)
    if not CREDS_FILE.exists(): return None
    parts = _dec(CREDS_FILE.read_bytes()).split(":")
    return (int(parts[0]), parts[1])

def _save_creds(api_id: int, api_hash: str):
    CREDS_FILE.write_bytes(_enc(f"{api_id}:{api_hash}"))

def get_bot_token() -> str:
    """Env var wins; otherwise the encrypted token saved on this device."""
    env = os.environ.get("MCFTC_BOT_TOKEN", "").strip()
    if env:
        return env
    if BOT_TOKEN_FILE.exists():
        try:
            return _dec(BOT_TOKEN_FILE.read_bytes()).strip()
        except Exception:
            return ""
    return ""

def _save_bot_token(token: str):
    BOT_TOKEN_FILE.write_bytes(_enc(token.strip()))

def _delete_bot_token():
    BOT_TOKEN_FILE.unlink(missing_ok=True)

def _channel_key(value: str) -> str:
    """One canonical key per channel, however it was written:
    @Name, Name, https://t.me/Name and t.me/@Name are the same channel.
    Invite links (t.me/+...) keep their exact form."""
    s = str(value).strip()
    if "/+" in s:
        return s
    m = re.fullmatch(r"(?:https?://)?(?:t\.me|telegram\.me)/@?([A-Za-z0-9_]+)/?", s)
    if m:
        return "@" + m.group(1).lower()
    if re.fullmatch(r"@?[A-Za-z0-9_]+", s):
        return "@" + s.lstrip("@").lower()
    return s

def _load_channels() -> list[str]:
    if not CHANNELS_FILE.exists(): return []
    seen, out = set(), []
    for l in CHANNELS_FILE.read_text(encoding="utf-8").splitlines():
        c = l.strip()
        key = _channel_key(c)
        if c and key not in seen:
            seen.add(key); out.append(c)
    return out

def _save_channels(channels: list[str]):
    _atomic_write_text(CHANNELS_FILE, "\n".join(channels))

def _load_target() -> str:
    return TARGET_FILE.read_text(encoding="utf-8").strip() if TARGET_FILE.exists() else ""

def _save_target(target: str):
    _atomic_write_text(TARGET_FILE, target.strip())
    # The cached peer belongs to the OLD target. Keeping it made runs send
    # to the previous channel even after the target name was changed.
    (BACKUP_DIR / "target_peer.txt").unlink(missing_ok=True)

def _load_caption_template() -> str:
    if not CAPTION_FILE.exists():
        return "{time}\n<a href=\"{link}\">🎵 {channel}</a>\n{custom}"
    template = CAPTION_FILE.read_text(encoding="utf-8").strip()
    template = template.replace("🎵 Source", "🎵 {channel}")  # migrate old templates
    return template or "{time}\n<a href=\"{link}\">{channel}</a>\n{custom}"

def _save_caption_template(template: str):
    _atomic_write_text(CAPTION_FILE, template.strip())

def _load_proxy() -> dict | None:
    if not PROXY_FILE.exists():
        return None
    import json
    return json.loads(PROXY_FILE.read_text(encoding="utf-8"))

def _save_proxy(proxy: dict | None):
    import json
    if proxy is None:
        if PROXY_FILE.exists():
            PROXY_FILE.unlink()
    else:
        PROXY_FILE.write_text(json.dumps(proxy, ensure_ascii=False, indent=2), encoding="utf-8")

_RATE_SLEEP = 1.0

def _load_offsets() -> dict[str, int]:
    if not OFFSETS_FILE.exists(): return {}
    off = {}
    for line in OFFSETS_FILE.read_text(encoding="utf-8").splitlines():
        if "=" not in line: continue
        k, v = line.split("=", 1)
        try:
            key = _channel_key(k)
            off[key] = max(off.get(key, 0), int(v.strip()))
        except ValueError: continue
    return off

def _save_offsets(off: dict[str, int]):
    # Offsets only ever move forward: merge with what is already on disk so
    # a stale in-memory copy can never regress a channel.
    merged = _load_offsets()
    for k, v in off.items():
        key = _channel_key(k)
        merged[key] = max(merged.get(key, 0), int(v))
    channels = _load_channels()
    if channels:
        keep = {_channel_key(c) for c in channels}
        merged = {k: v for k, v in merged.items() if k in keep}
    _atomic_write_text(OFFSETS_FILE, "\n".join(f"{k}={v}" for k, v in merged.items()))

def _load_source_peers() -> dict[str, tuple[int, int]]:
    if not PEERS_FILE.exists(): return {}
    m = {}
    for line in PEERS_FILE.read_text(encoding="utf-8").splitlines():
        if "=" not in line: continue
        link, ids = line.split("=", 1)
        try:
            id_str, hash_str = ids.split(":", 1)
            m[link.strip()] = (int(id_str.strip()), int(hash_str.strip()))
        except ValueError:
            continue
    return m

def _save_source_peers(mapping: dict[str, tuple[int, int]]):
    _atomic_write_text(PEERS_FILE, "\n".join(f"{k}={v[0]}:{v[1]}" for k, v in mapping.items()))

def is_private_link(s: str) -> bool:
    return s.startswith("https://t.me/+")

def show_menu():
    title = "[bold magenta]Music Collector from Telegram Channel[/bold magenta]"
    footer = "[dim]Creator => Telegram: @AL13TAR | Instagram: @Ali_Mahmmudi[/dim]"
    dedupe = _dedupe_days() if "_dedupe_days" in globals() else 7
    dedupe_text = "off" if dedupe == 0 else f"{dedupe:g} days"
    menu = f"""
 [1] Run Collector - send new songs from source channels to the main channel
 [2] Telegram Login / Logout
 [3] Source Channels - channels songs are collected from
 [4] Main Channel (Target) - where songs are sent
 [5] Proxy - only if Telegram does not connect without one
 [6] Caption - text shown under each song
 [7] State Sync - share files between phone / computer / server
 [8] Telegram Bot - control the program from Telegram
 [9] Duplicate Filter - now: {dedupe_text}
 [0] Exit
 """
    console.print(Panel.fit(f"{title}\n\n{menu}\n{footer}"))

async def telegram_login_logout():
    session = _load_session()
    if session:
        console.print("[bold]Already logged in.[/bold]")
        if Prompt.ask("Log out?", choices=["y","n"], default="n") == "y":
            if Prompt.ask("Delete this session and log out?", choices=["y","n"], default="n") == "y":
                for f in (SESSION_FILE, KEY_FILE, CREDS_FILE):
                    if f.exists(): f.unlink()
                console.print("[green]Logged out — session & credentials deleted.[/green]")
            return
        else:
            return
    # Login
    api_id  = IntPrompt.ask("Enter API ID")
    api_hash = Prompt.ask("Enter API Hash")
    client = TelegramClient(StringSession(), api_id, api_hash)
    await client.start()
    _save_session(client.session)
    _save_creds(api_id, api_hash)
    console.print("[green]Session saved. You are logged in.[/green]")
    await client.disconnect()

def edit_channels():
    current = _load_channels()
    if current:
        console.print("[bold]Current source channels:[/bold]")
        for i, ch in enumerate(current, 1): console.print(f"  [{i}] {ch}")
    console.print("[dim]Options: [Enter]=cancel, (d)=delete one, or enter new comma-separated list[/dim]")
    raw = Prompt.ask("Action (or new list)", default="")
    if not raw.strip():
        console.print("[yellow]No change — list preserved.[/yellow]"); return
    if raw.strip().lower() == "d":
        idx = Prompt.ask("Delete which number?", default="")
        try:
            idx = int(idx.strip()) - 1
            if 0 <= idx < len(current):
                removed = current.pop(idx)
                _save_channels(current)
                console.print(f"[green]Removed: {removed}[/green]")
            else:
                console.print("[red]Invalid number.[/red]")
        except ValueError:
            console.print("[red]Invalid number.[/red]")
        return
    new = [c.strip() for c in raw.split(",") if c.strip()]
    all_channels = current + [c for c in new if c not in current]
    _save_channels(all_channels)
    console.print(f"[green]Channels updated ({len(all_channels)} entries).[/green]")

def edit_target_chat():
    current = _load_target()
    console.print(f"[bold]Current target: {current}[/bold]" if current else "[bold]No target set.[/bold]")
    console.print("[dim]Options: [Enter]=cancel, (d)=clear target, or enter new target[/dim]")
    raw = Prompt.ask("Action (or new target)", default="")
    if not raw.strip():
        console.print("[yellow]No change — target preserved.[/yellow]"); return
    if raw.strip().lower() == "d":
        if current:
            _save_target("")
            console.print("[green]Target cleared.[/green]")
        else:
            console.print("[yellow]No target to clear.[/yellow]")
        return
    _save_target(raw)
    console.print("[green]Target chat updated.[/green]")

def manage_proxy():
    import json
    proxy = None
    if PROXY_FILE.exists():
        try:
            proxy = json.loads(PROXY_FILE.read_text(encoding="utf-8"))
        except Exception:
            proxy = None
    
    if proxy:
        console.print(f"[bold]Current proxy:[/bold] {proxy.get('addr', '')}:{proxy.get('port', '')} (user: {proxy.get('username', 'none')})")
    else:
        console.print("[bold]No proxy configured.[/bold]")
    
    console.print("[dim]Options: [Enter]=cancel, (d)=disable proxy, or enter new proxy details[/dim]")
    action = Prompt.ask("Action (addr:port or 'd' to disable)", default="")
    
    if not action.strip():
        console.print("[yellow]No change.[/yellow]"); return
    
    if action.strip().lower() == "d":
        if proxy:
            PROXY_FILE.unlink()
            console.print("[green]Proxy disabled.[/green]")
        else:
            console.print("[yellow]No proxy to disable.[/yellow]")
        return
    
    try:
        if ":" not in action:
            raise ValueError
        addr, port_str = action.split(":", 1)
        port = int(port_str)
        username = Prompt.ask("Username (optional)", default="")
        password = Prompt.ask("Password (optional)", default="", password=True)
        
        proxy = {"addr": addr.strip(), "port": port}
        if username.strip():
            proxy["username"] = username.strip()
        if password.strip():
            proxy["password"] = password.strip()
        
        PROXY_FILE.write_text(json.dumps(proxy, ensure_ascii=False, indent=2), encoding="utf-8")
        console.print(f"[green]Proxy set to {addr}:{port}[/green]")
    except ValueError:
        console.print("[red]Invalid format. Use addr:port (e.g., 127.0.0.1:1080)[/red]")

def edit_caption_template():
    current = _load_caption_template()
    console.print(f"[bold]Current template:[/bold]")
    console.print(f"  {current}")
    console.print("[dim]Placeholders: {time}=message time, {link}=message link, {channel}=source channel name, {custom}=custom text[/dim]")
    console.print("[dim]Options: [Enter]=cancel, (r)=reset to default, or enter custom text to append[/dim]")
    raw = Prompt.ask("Custom text to append (or full template)", default="")
    if not raw.strip():
        console.print("[yellow]No change — template preserved.[/yellow]"); return
    if raw.strip().lower() == "r":
        _save_caption_template("{time}\n<a href=\"{link}\">🎵 {channel}</a>\n{custom}")
        console.print("[green]Template reset to default.[/green]")
        return
    if "{time}" not in raw and "{link}" not in raw:
        base = current
        if "{custom}" in base:
            base = base.replace("{custom}", raw)
        else:
            base = base + "\n" + raw
        _save_caption_template(base)
    else:
        _save_caption_template(raw)
    console.print("[green]Caption template updated.[/green]")

async def is_admin(client, entity) -> bool:
    try:
        return bool(await client.get_permissions(entity, await client.get_me()))
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Local (per-device) config + shared-state configuration
# ---------------------------------------------------------------------------
def _load_local_config() -> dict:
    if LOCAL_CONFIG_FILE.exists():
        try:
            return json.loads(LOCAL_CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}

def _save_local_config(cfg: dict):
    _atomic_write_text(LOCAL_CONFIG_FILE, json.dumps(cfg, ensure_ascii=False, indent=2))

def get_state_chat(explicit: str | None = None) -> str:
    if explicit:
        return str(explicit).strip()
    env = os.environ.get("MCFTC_STATE_CHAT", "").strip()
    if env:
        return env
    return str(_load_local_config().get("state_chat", "")).strip()

def get_state_mode(explicit: str | None = None, state_chat: str = "") -> str:
    mode = (explicit or os.environ.get("MCFTC_STATE_MODE", "") or
            _load_local_config().get("state_mode", "")).strip().lower()
    if mode in ("local", "telegram"):
        return mode
    return "telegram" if state_chat else "local"

def _device_name() -> str:
    name = (os.environ.get("MCFTC_DEVICE_NAME", "").strip()
            or _load_local_config().get("device_name", "")
            or socket.gethostname() or "device")
    return re.sub(r"[^A-Za-z0-9_. -]", "_", str(name))[:40] or "device"

def _env_admin_ids() -> set[int]:
    ids = set()
    for part in re.split(r"[,\s]+", os.environ.get("MCFTC_ADMIN_IDS", "").strip()):
        if part.isdigit():
            ids.add(int(part))
    return ids

def _save_admin_ids(ids) -> None:
    cfg = _load_local_config()
    cfg["admin_ids"] = sorted(int(i) for i in ids)
    _save_local_config(cfg)

def get_admin_ids() -> set[int]:
    ids: set[int] = set()
    raw = os.environ.get("MCFTC_ADMIN_IDS", "")
    for part in re.split(r"[,\s]+", raw.strip()):
        if part.isdigit():
            ids.add(int(part))
    for v in _load_local_config().get("admin_ids", []) or []:
        try:
            ids.add(int(v))
        except (TypeError, ValueError):
            pass
    return ids

def _entity_ref(value):
    """Accept -1001234567890 / 12345 / @username / https://t.me/... as-is."""
    s = str(value).strip()
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    return s

def _make_client():
    """Create (but do not connect) a Telethon client from saved/env creds."""
    creds, session = _load_creds(), _load_session()
    if not creds or not session:
        return None, "Missing login: run the manual menu once (option 2) or set MCFTC_API_ID/MCFTC_API_HASH/MCFTC_SESSION."
    api_id, api_hash = creds
    proxy_tuple = _proxy_tuple()
    if proxy_tuple:
        return TelegramClient(session, api_id, api_hash, proxy=proxy_tuple), ""
    return TelegramClient(session, api_id, api_hash), ""

def _proxy_tuple():
    """MCFTC_PROXY_URL env (socks5://, socks4://, http://) wins over the
    local proxy.json, so each host can use its own proxy. proxy.json from
    one device (e.g. 127.0.0.1) must never be reused on another host."""
    import urllib.parse
    url = os.environ.get("MCFTC_PROXY_URL", "").strip()
    if url:
        u = urllib.parse.urlparse(url)
        types = {"socks5": 2, "socks4": 1, "http": 3, "https": 3}
        if u.scheme in types and u.hostname and u.port:
            return (types[u.scheme], u.hostname, u.port, True,
                    urllib.parse.unquote(u.username or ""),
                    urllib.parse.unquote(u.password or ""))
    proxy = _load_proxy()
    if proxy:
        return (2, proxy["addr"], proxy["port"], True,
                proxy.get("username", ""), proxy.get("password", ""))
    return None

def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        if os.name == "nt":
            import ctypes
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return True
            return False
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False
    except Exception:
        return True  # unknown: assume alive, do not steal the lock

class _RunLock:
    """Prevent two collector runs on the same machine at the same time.
    A lock left by a crashed/killed run (dead pid) is cleared automatically."""
    def __enter__(self):
        try:
            fd = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            pid, age = 0, 0
            try:
                pid = int(LOCK_FILE.read_text().strip() or 0)
                age = time.time() - LOCK_FILE.stat().st_mtime
            except (OSError, ValueError):
                pass
            if age > 6 * 3600 or not _pid_alive(pid):
                print("Clearing stale run lock from a previous crashed run.")
                LOCK_FILE.unlink(missing_ok=True)
                return self.__enter__()
            raise RuntimeError("Another MCFTC run is already in progress on this device (lock file exists).")
        os.write(fd, str(os.getpid()).encode()); os.close(fd)
        return self
    def __exit__(self, *exc):
        LOCK_FILE.unlink(missing_ok=True)
        return False


# Graceful stop: bot /stop, CLI --stop, STOP file, or first Ctrl+C.
# The collector finishes the current message, saves offsets up to the last
# processed message, pushes state, and reports. A second Ctrl+C forces exit.
_stop_event = threading.Event()

def request_stop(source: str = ""):
    _stop_event.set()
    try:
        STOP_FILE.write_text(source or "stop", encoding="utf-8")
    except OSError:
        pass

def _stop_requested() -> bool:
    return _stop_event.is_set() or STOP_FILE.exists()

_listener_active = threading.Event()

def _keyboard_stop_listener():
    """Enter or q during a run = graceful stop. Polls keys so it can be
    switched off at run end and never steals menu input afterwards."""
    try:
        if os.name == "nt":  # Windows cmd
            import msvcrt
            while _listener_active.is_set() and not _stop_event.is_set():
                if msvcrt.kbhit():
                    key = msvcrt.getwch()
                    if key in ("\r", "\n", "q", "Q"):
                        print("Stop requested (keyboard): finishing current "
                              "message, saving offsets and pushing state...")
                        request_stop("keyboard")
                        return
                time.sleep(0.05)
        else:
            import select
            while _listener_active.is_set() and not _stop_event.is_set():
                ready, _, _ = select.select([sys.stdin], [], [], 0.2)
                if ready:
                    line = sys.stdin.readline()
                    if not line or line.strip().lower() in ("q", "stop", ""):
                        print("Stop requested (keyboard): finishing current "
                              "message, saving offsets and pushing state...")
                        request_stop("keyboard")
                        return
    except Exception:
        return

def _clear_stop():
    _stop_event.clear()
    STOP_FILE.unlink(missing_ok=True)

# ---------------------------------------------------------------------------
# Duplicate filter: exact file size + exact duration, rolling window.
# Metadata only - files are never downloaded for this. Title/performer are
# deliberately NOT used (channels add their own tags).
# Index line format: "<unix_ts> <size>:<duration>"
# ---------------------------------------------------------------------------
def _load_settings() -> dict:
    if SETTINGS_FILE.exists():
        try:
            return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}

def _save_settings(settings: dict):
    _atomic_write_text(SETTINGS_FILE, json.dumps(settings, ensure_ascii=False, indent=2))

def _dedupe_days() -> float:
    env = os.environ.get("MCFTC_DEDUPE_DAYS", "").strip()
    if env:
        try:
            return float(env)
        except ValueError:
            pass
    for source in (_load_settings(), _load_local_config()):
        if "dedupe_days" in source:
            try:
                return float(source["dedupe_days"])
            except (TypeError, ValueError):
                pass
    return 7.0

def set_dedupe_days(days: float):
    if days < 0 or days > 365:
        raise ValueError("days must be between 0 (off) and 365")
    settings = _load_settings()
    settings["dedupe_days"] = days
    _save_settings(settings)

def _msg_fingerprint(msg) -> str | None:
    size = getattr(getattr(msg, "file", None), "size", None)
    duration = getattr(getattr(msg, "audio", None), "duration", None)
    if duration is None:
        for attr in getattr(getattr(msg, "document", None), "attributes", []) or []:
            if hasattr(attr, "duration"):
                duration = attr.duration
                break
    if not size or not duration:
        return None
    return f"{int(size)}:{int(duration)}"

def _parse_sent_index(text: str, days: float | None = None) -> dict[str, int]:
    days = _dedupe_days() if days is None else days
    cutoff = time.time() - days * 86400 if days > 0 else 0
    index: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) != 2 or ":" not in parts[1]:
            continue
        try:
            ts = int(parts[0])
        except ValueError:
            continue
        if ts >= cutoff:
            index[parts[1]] = max(index.get(parts[1], 0), ts)
    return index

def _load_sent_index() -> dict[str, int]:
    if not SENT_INDEX_FILE.exists():
        return {}
    return _parse_sent_index(SENT_INDEX_FILE.read_text(encoding="utf-8", errors="ignore"))

def _save_sent_index(index: dict[str, int]):
    days = _dedupe_days()
    cutoff = time.time() - days * 86400 if days > 0 else 0
    lines = [f"{ts} {fp}" for fp, ts in sorted(index.items(), key=lambda kv: kv[1])
             if ts >= cutoff]
    _atomic_write_text(SENT_INDEX_FILE, "\n".join(lines))

def _merge_sent_index_text(local_text: str, remote_text: str) -> str:
    merged = _parse_sent_index(remote_text)
    for fp, ts in _parse_sent_index(local_text).items():
        merged[fp] = max(merged.get(fp, 0), ts)
    return "\n".join(f"{ts} {fp}" for fp, ts in sorted(merged.items(), key=lambda kv: kv[1]))

async def _seed_sent_index(client, target_entity, days: float) -> dict[str, int]:
    """First main run only: build the index from the target channel's last
    `days` days (metadata only, no downloads, never the whole history)."""
    index: dict[str, int] = {}
    cutoff = time.time() - days * 86400
    async for msg in client.iter_messages(target_entity):
        ts = int(msg.date.timestamp()) if getattr(msg, "date", None) else 0
        if ts and ts < cutoff:
            break
        fp = _msg_fingerprint(msg)
        if fp and ts:
            index[fp] = max(index.get(fp, 0), ts)
    return index

# ---------------------------------------------------------------------------
# Telegram-group state store
# Latest document per file wins. Caption: MCFTC_STATE_V1 file=.. sha256=.. ts=..
# ---------------------------------------------------------------------------
def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def _state_caption(filename: str, data: bytes) -> str:
    device = re.sub(r"[^A-Za-z0-9_.-]", "_", socket.gethostname() or "device")[:32]
    return (f"{STATE_MARKER} file={filename} sha256={_sha256(data)} "
            f"ts={int(time.time())} device={device}")

def _parse_state_caption(text: str | None) -> dict | None:
    if not text or not text.startswith(STATE_MARKER):
        return None
    out = {}
    for token in text.split()[1:]:
        if "=" in token:
            k, v = token.split("=", 1)
            out[k] = v
    if out.get("file") not in STATE_FILES or "sha256" not in out:
        return None
    return out

def _merge_offsets_text(local_text: str, remote_text: str) -> str:
    """Offsets conflict merge: keep the larger offset per channel."""
    merged: dict[str, int] = {}
    for text in (remote_text, local_text):
        for line in text.splitlines():
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            try:
                key = _channel_key(k)
                merged[key] = max(merged.get(key, 0), int(v.strip()))
            except ValueError:
                continue
    return "\n".join(f"{k}={v}" for k, v in merged.items())

def _document_filename(msg) -> str:
    doc = getattr(msg, "document", None)
    for attr in getattr(doc, "attributes", []) or []:
        name = getattr(attr, "file_name", None)
        if name:
            return name
    f = getattr(msg, "file", None)
    return getattr(f, "name", "") or ""

async def _find_remote_state(client, state_entity) -> dict:
    """Return {filename: {msg_id, sha256, ts, message}} - newest per file.

    A file the user uploaded manually (same filename, no marker caption)
    counts too: the sha256 in the caption is only a change-detection hint,
    never a permission check. The real hash is computed from the content.
    """
    found: dict[str, dict] = {}
    async for msg in client.iter_messages(state_entity, limit=1000):
        if not getattr(msg, "document", None):
            continue
        meta = _parse_state_caption(getattr(msg, "message", None))
        if meta:
            name, sha, ts = meta["file"], meta["sha256"], meta.get("ts", "")
        else:
            name = _document_filename(msg)
            if name not in STATE_FILES:
                continue
            sha, ts = None, ""  # manual upload; hash computed from content
        if name not in found:  # iter_messages is newest-first
            found[name] = {"msg_id": msg.id, "sha256": sha, "ts": ts,
                           "message": msg, "manual": meta is None}
            if len(found) == len(STATE_FILES):
                break
    return found

async def _remote_data_and_hash(info: dict) -> tuple[bytes, str]:
    if info.get("_data") is None:
        info["_data"] = await info["message"].download_media(file=bytes) or b""
        info["sha256"] = _sha256(info["_data"])  # trust content, not caption
    return info["_data"], info["sha256"]

def _record_synced_hashes(hashes: dict):
    cfg = _load_local_config()
    current = cfg.get("state_hashes", {}) or {}
    current.update(hashes)
    cfg["state_hashes"] = current
    _save_local_config(cfg)


async def _resolve_state_entity(client, state_chat: str):
    try:
        return await client.get_entity(_entity_ref(state_chat))
    except Exception:
        wanted = str(state_chat).strip()
        async for d in client.iter_dialogs():
            if wanted in (str(d.id), str(getattr(d.entity, "id", "")),
                          f"-100{getattr(d.entity, 'id', '')}"):
                return d.entity
        raise RuntimeError(f"Cannot find state group {state_chat}. Make sure your "
                           "Telegram account is a member and the id/@username is correct.")

class StateGroupUnavailable(RuntimeError):
    """The Telegram state group could not be reached/read/written."""

def _state_unavailable(action: str, e: Exception, detail: str = "") -> StateGroupUnavailable:
    return StateGroupUnavailable(
        f"State group unavailable: could not {action} state files "
        f"from/to the Telegram state group ({type(e).__name__}: {e}). "
        f"{detail}Check internet/proxy and that your account is still "
        "a member of the state group.")

async def pull_state(client, state_chat: str) -> dict:
    """Download newest state files from the group into the local cache."""
    entity = await _resolve_state_entity(client, state_chat)
    remote = await _find_remote_state(client, entity)
    pulled, unchanged, overwritten, kept_local = [], [], [], []
    last_synced = _load_local_config().get("state_hashes", {}) or {}
    for name, info in remote.items():
        data, remote_hash = await _remote_data_and_hash(info)
        if not data:
            continue
        local_path = BACKUP_DIR / name
        local_hash = _sha256(local_path.read_bytes()) if local_path.exists() else None
        if name in ("last_offsets.txt", "sent_index.txt") and local_path.exists():
            # Never let a pull regress offsets/index: keep the max of both.
            merge_fn = (_merge_offsets_text if name == "last_offsets.txt"
                        else _merge_sent_index_text)
            merged = merge_fn(local_path.read_text(encoding="utf-8", errors="ignore"),
                              data.decode("utf-8", "ignore")).encode("utf-8")
            if merged == data and local_hash == remote_hash:
                unchanged.append(name); continue
            if merged != local_path.read_bytes():
                _atomic_write_bytes(local_path, merged)
                pulled.append(name)
            if merged != data:
                kept_local.append(name)  # merged is ahead; push uploads it
            continue
        if local_hash == remote_hash:
            unchanged.append(name); continue
        base_hash = (last_synced.get(name) or {}).get("sha256")
        if local_hash is not None and base_hash == remote_hash and local_hash != base_hash:
            # Remote unchanged since last sync, but the local file was edited
            # (e.g. by hand). Keep the local edit; push uploads it after.
            kept_local.append(name); continue
        if local_path.exists() and local_path.stat().st_size:
            (BACKUP_DIR / f"{name}.local-backup").write_bytes(local_path.read_bytes())
            if local_hash != base_hash:
                overwritten.append(name)  # local had unsynced edits; kept in .local-backup
        _atomic_write_bytes(local_path, data)
        pulled.append(name)
    snapshot = {k: {"msg_id": v["msg_id"], "sha256": v["sha256"]} for k, v in remote.items()}
    # Do not record kept-local files as synced: their local hash differs and
    # the following push must still upload them.
    _record_synced_hashes({k: v for k, v in snapshot.items() if k not in kept_local})
    return {"pulled": pulled, "unchanged": unchanged, "overwritten": overwritten,
            "kept_local": kept_local, "remote": snapshot,
            "remote_files": sorted(remote.keys())}

async def push_state(client, state_chat: str, base_snapshot: dict | None = None) -> dict:
    """Upload changed state files. Refuses to overwrite a file that changed
    in the group since our pull (except last_offsets.txt, which is merged)."""
    entity = await _resolve_state_entity(client, state_chat)
    remote = await _find_remote_state(client, entity)
    pushed, skipped, conflicts = [], [], []
    for name in STATE_FILES:
        local_path = BACKUP_DIR / name
        if not local_path.exists():
            continue
        data = local_path.read_bytes()
        local_hash = _sha256(data)
        remote_info = remote.get(name)
        if remote_info and remote_info.get("sha256") is None:
            await _remote_data_and_hash(remote_info)
        if remote_info and remote_info["sha256"] == local_hash:
            skipped.append(name); continue
        if remote_info:
            base = ((base_snapshot or {}).get(name) or {}).get("sha256")
            if base != remote_info["sha256"]:
                # Someone else pushed since we pulled.
                if name in ("last_offsets.txt", "sent_index.txt"):
                    remote_data, _ = await _remote_data_and_hash(remote_info)
                    merge_fn = (_merge_offsets_text if name == "last_offsets.txt"
                                else _merge_sent_index_text)
                    merged = merge_fn(data.decode("utf-8", "ignore"),
                                      remote_data.decode("utf-8", "ignore"))
                    data = merged.encode("utf-8")
                    _atomic_write_bytes(local_path, data)
                    local_hash = _sha256(data)
                    if local_hash == remote_info["sha256"]:
                        skipped.append(name); continue
                else:
                    (BACKUP_DIR / f"{name}.conflict-{int(time.time())}").write_bytes(data)
                    conflicts.append(name)
                    continue
        buf = io.BytesIO(data); buf.name = name
        await client.send_file(entity, buf, caption=_state_caption(name, data),
                               force_document=True)
        pushed.append(name)
    _record_synced_hashes({name: {"sha256": _sha256((BACKUP_DIR / name).read_bytes())}
                           for name in pushed + skipped if (BACKUP_DIR / name).exists()})
    return {"pushed": pushed, "skipped": skipped, "conflicts": conflicts}

async def sync_state(action: str, state_chat: str) -> dict:
    """Standalone pull/push (menu, CLI, bot). action: pull|push"""
    if not state_chat:
        raise RuntimeError("State group is not set. Set it in menu option 7, --state-chat, or MCFTC_STATE_CHAT.")
    client, err = _make_client()
    if client is None:
        raise RuntimeError(err)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise RuntimeError("Session expired. Login again from the manual menu (option 2).")
        if action == "pull":
            try:
                result = await pull_state(client, state_chat)
            except Exception as e:
                raise _state_unavailable("pull", e, "Local files were left as they are. ") from e
            console.print(f"[green]State pull:[/green] updated={result['pulled']} unchanged={result['unchanged']} kept_local_edits={result.get('kept_local', [])}")
            return result
        # push against the hashes from our last pull/push on THIS device.
        # (Pulling first would overwrite the local edits we want to push.)
        base = _load_local_config().get("state_hashes", {}) or {}
        try:
            result = await push_state(client, state_chat, base_snapshot=base)
        except Exception as e:
            raise _state_unavailable("push", e, "Local files are kept on this device. ") from e
        console.print(f"[green]State push:[/green] pushed={result['pushed']} "
                      f"skipped={result['skipped']} conflicts={result['conflicts']}")
        return result
    finally:
        await client.disconnect()


# ---------------------------------------------------------------------------
# Collector
# ---------------------------------------------------------------------------
class FloodWaitTooLong(RuntimeError):
    def __init__(self, seconds):
        super().__init__(f"Flood wait {seconds}s")
        self.seconds = seconds

async def _send_with_flood_retry(client, target, media, caption):
    try:
        await client.send_file(target, media, caption=caption, parse_mode="html")
    except Exception as e:
        if "FloodWaitError" in type(e).__name__:
            wait = int(getattr(e, "seconds", 60))
            if wait <= 120:
                console.print(f"[yellow]Flood wait {wait}s, retrying once...[/yellow]")
                await asyncio.sleep(wait + 1)
                await client.send_file(target, media, caption=caption, parse_mode="html")
                return
            raise FloodWaitTooLong(wait) from e
        raise

async def _run_collector_impl(target_override: str | None = None, dry_run: bool = False,
                              state_mode: str = "local", state_chat: str = "",
                              limit_channels: int | None = None,
                              advance_offsets: bool = True,
                              max_send: int = 0) -> dict:
    stats = {"ok_channels": 0, "failed_channels": 0, "sent": 0, "would_send": 0,
             "send_failures": 0, "dry_run": dry_run,
             "target": target_override or _load_target(), "state": state_mode,
             "conflicts": [], "errors": [], "capped": False,
             "duplicates_skipped": 0, "device": _device_name(),
             "started_at": int(time.time()), "channels": 0,
             "messages_checked": 0, "audio_found": 0,
             "incomplete_channels": [], "problem_channels": [],
             "duplicates_detail": [], "stopped": False, "reset_channels": [],
             "protected_skipped": 0, "flood_wait": 0}
    client, err = _make_client()
    if client is None:
        raise RuntimeError(err)
    await client.connect()
    base_snapshot = None
    try:
        if not await client.is_user_authorized():
            raise RuntimeError("Session expired. Please login again (manual menu option 2).")

        if state_mode == "telegram":
            if not state_chat:
                raise RuntimeError("State mode is telegram but no state group is set (menu 7 / MCFTC_STATE_CHAT).")
            try:
                pull = await pull_state(client, state_chat)
            except Exception as e:
                raise _state_unavailable(
                    "pull", e, "Run aborted before sending; nothing was sent. ") from e
            base_snapshot = pull["remote"]
            console.print(f"[cyan]State pull:[/cyan] updated={pull['pulled']} "
                          f"overwritten_local={pull['overwritten']} kept_local_edits={pull.get('kept_local', [])}")
            if not pull["remote_files"]:
                console.print("[yellow]State group is empty; current local files will be "
                              "uploaded after this run (initial migration).[/yellow]")

        # Load config AFTER pull so we use the shared, newest values.
        target = target_override or _load_target()
        channels = _load_channels()
        if limit_channels:
            channels = channels[:limit_channels]
        stats["target"] = target
        stats["channels"] = len(channels)
        if not target or not channels:
            raise RuntimeError("Missing config: set target and channels first.")

        # Resolve the target by its NAME first. The cached target_peer.txt
        # is only a fallback: trusting it blindly sent songs to the previous
        # channel after the target name had been changed to the test channel.
        target_peer_file = BACKUP_DIR / "target_peer.txt"
        try:
            target_entity = await client.get_entity(_entity_ref(target))
        except Exception:
            target_entity = None
            if not target_override and target_peer_file.exists():
                parts = target_peer_file.read_text().strip().split(":")
                try:
                    pid = int(parts[0])
                    phash = int(parts[1]) if len(parts) == 2 else None
                    ref = (types.InputPeerChannel(pid, phash)
                           if phash is not None else pid)
                    target_entity = await client.get_entity(ref)
                    console.print("[yellow]Target name did not resolve; using "
                                  "cached target peer. Check the target name.[/yellow]")
                except Exception:
                    target_entity = None
            if target_entity is None:
                raise RuntimeError(f"Cannot find target channel {target!r}. "
                                   "Check menu option 4.")
        target_id = target_entity.id
        target_hash = getattr(target_entity, "access_hash", None)
        # Safety check: a @username target must resolve to that username.
        expected = target.strip().lstrip("@").lower()
        actual = (getattr(target_entity, "username", None) or "").lower()
        if expected and actual and not expected.replace("-", "").isdigit() \
                and "/" not in expected and expected != actual:
            raise RuntimeError(
                f"Target mismatch: config says {target!r} but it resolved to "
                f"@{actual}. Run aborted, nothing sent.")
        if not target_override:
            _atomic_write_text(target_peer_file, f"{target_id}:{target_hash}")
        console.print(f"[bold]Sending to: {target}"
                      f"{' (@' + actual + ')' if actual else ''} id={target_id}"
                      f"{' [TEST RUN]' if target_override else ''}[/bold]")
        if not await is_admin(client, target_entity):
            raise RuntimeError(f"You are NOT admin of target {target}. Run aborted.")
        send_target = (types.InputPeerChannel(target_id, target_hash)
                       if target_hash is not None else target_id)

        dedupe_days = _dedupe_days()
        sent_index = _load_sent_index() if dedupe_days > 0 else {}
        if (dedupe_days > 0 and not sent_index and not dry_run
                and advance_offsets and not target_override):
            sent_index = await _seed_sent_index(client, target_entity, dedupe_days)
            _save_sent_index(sent_index)
            console.print(f"[cyan]Duplicate index seeded from target's last "
                          f"{dedupe_days:g} days: {len(sent_index)} entries.[/cyan]")

        source_peers = _load_source_peers()
        dialogs = None  # loaded lazily, only if a channel is not in the peer cache
        async def _load_dialogs():
            nonlocal dialogs
            if dialogs is None:
                dialogs = {}
                async for d in client.iter_dialogs():
                    if d.is_channel or d.is_group:
                        dialogs[str(d.id)] = d.entity
                        if getattr(d.entity, "username", None):
                            dialogs[f"@{d.entity.username.lower()}"] = d.entity
            return dialogs

        async def get_entity_cached(identifier: str):
            if identifier in source_peers:
                id_val, hash_val = source_peers[identifier]
                try:
                    return await client.get_entity(types.InputPeerChannel(id_val, hash_val))
                except Exception:
                    pass
            dialogs_map = await _load_dialogs()
            if identifier in dialogs_map:
                entity = dialogs_map[identifier]
                source_peers[identifier] = (entity.id, entity.access_hash)
                _save_source_peers(source_peers)
                return entity
            while True:
                try:
                    entity = await client.get_entity(_entity_ref(identifier))
                    break
                except Exception as e:
                    if "FloodWaitError" in type(e).__name__:
                        wait = int(getattr(e, "seconds", 60))
                        if wait > 300:
                            raise RuntimeError(f"FloodWait too long for {identifier}")
                        await asyncio.sleep(wait + 1)
                    else:
                        raise
            if hasattr(entity, "id") and hasattr(entity, "access_hash"):
                source_peers[identifier] = (entity.id, entity.access_hash)
                source_peers[str(entity.id)] = (entity.id, entity.access_hash)
                _save_source_peers(source_peers)
            return entity

        offsets = _load_offsets()
        template = _load_caption_template()

        for ch in channels:
            if _stop_requested():
                stats["stopped"] = True
                console.print("[yellow]Stop requested; ending run gracefully.[/yellow]")
                break
            console.print(f"\n[bold]Scanning: {ch}[/bold]")
            try:
                entity = await get_entity_cached(ch)
            except Exception as e:
                console.print(f"  [red]Invalid or unknown channel ID: {ch}[/red]")
                stats["failed_channels"] += 1
                stats["problem_channels"].append(ch)
                stats["errors"].append(f"{ch}: cannot access channel ({type(e).__name__}: {e}) "
                                        f"- link may have changed or no permission")
                continue
            last_msg = await client.get_messages(entity, limit=1)
            if not last_msg:
                console.print(f"[red]No messages in {ch}.[/red]")
                stats["failed_channels"] += 1
                stats["problem_channels"].append(ch)
                stats["errors"].append(f"{ch}: no messages / cannot read channel")
                continue
            last_id = last_msg[0].id
            offset_id = offsets.get(_channel_key(ch), 0) or offsets.get(str(entity.id), 0)
            stats["ok_channels"] += 1
            last_processed_id = offset_id
            channel_failed = False
            reset_to_last10 = False
            if offset_id and last_id - offset_id > BACKLOG_GUARD_MESSAGES:
                # Abnormal backlog: only reset when it also starts more
                # than 7 days ago (regressed offset), never for a merely
                # busy recent channel.
                first_backlog = None
                async for m in client.iter_messages(entity, reverse=True,
                                                    offset_id=offset_id, limit=1):
                    first_backlog = m
                    break
                first_date = getattr(first_backlog, "date", None)
                if first_date and first_date < datetime.now(timezone.utc) - timedelta(days=BACKLOG_GUARD_DAYS):
                    reset_to_last10 = True
                    detail = (f"{ch}: offset {offset_id} is {last_id - offset_id} messages "
                              f"behind and starts {first_date:%Y-%m-%d}; "
                              f"processing only the last 10 messages")
                    stats["reset_channels"].append(detail)
                    console.print(f"  [yellow]Backlog guard: {detail}[/yellow]")

            async def _channel_messages():
                if offset_id == 0 or reset_to_last10:
                    for m in reversed(await client.get_messages(entity, limit=10)):
                        yield m
                else:
                    async for m in client.iter_messages(entity, reverse=True, offset_id=offset_id):
                        yield m

            async for msg in _channel_messages():
                if _stop_requested():
                    stats["stopped"] = True
                    channel_failed = True  # offset stops at last processed
                    if ch not in stats["incomplete_channels"]:
                        stats["incomplete_channels"].append(ch)
                    console.print("[yellow]Stop requested; ending run gracefully.[/yellow]")
                    break
                stats["messages_checked"] += 1
                is_audio = bool(msg.media and (msg.audio or msg.voice or
                                (msg.file and (msg.file.mime_type or "").startswith("audio/"))))
                if is_audio:
                    stats["audio_found"] += 1
                    fingerprint = _msg_fingerprint(msg) if dedupe_days > 0 else None
                    if fingerprint and fingerprint in sent_index:
                        stats["duplicates_skipped"] += 1
                        size_b, dur_s = (int(x) for x in fingerprint.split(":"))
                        uname = getattr(entity, "username", None)
                        link = (f"https://t.me/{uname}/{msg.id}" if uname
                                else f"https://t.me/c/{entity.id}/{msg.id}")
                        title = getattr(entity, "title", None) or ch
                        detail = (f"{title} ({ch}) msg {msg.id} | "
                                  f"{size_b / 1048576:.2f} MB | "
                                  f"{dur_s // 60}:{dur_s % 60:02d} | {link}")
                        stats["duplicates_detail"].append(detail)
                        console.print(f"  [yellow]duplicate skipped: {detail}[/yellow]")
                        last_processed_id = msg.id
                        continue
                    username = getattr(entity, "username", None)
                    url = (f"https://t.me/{username}/{msg.id}" if username
                           else f"https://t.me/c/{entity.id}/{msg.id}")
                    channel_name = (getattr(entity, "title", None) or
                                    (f"@{username}" if username else "Source"))
                    caption = template.format(
                        time=msg.date.astimezone().strftime("%Y-%m-%d %H:%M"),
                        link=url, custom="",
                        channel=html.escape(str(channel_name)),
                        channel_username=username or "")
                    if dry_run:
                        stats["would_send"] += 1
                        if fingerprint:
                            sent_index[fingerprint] = int(time.time())
                        console.print(f"  [cyan][dry-run] would send: {msg.id}[/cyan]")
                    else:
                        try:
                            await _send_with_flood_retry(client, send_target, msg.media, caption)
                            stats["sent"] += 1
                            if fingerprint:
                                sent_index[fingerprint] = int(time.time())
                                if advance_offsets:
                                    _save_sent_index(sent_index)
                            console.print(f"  [green]-> forwarded: {msg.id}[/green]")
                            await asyncio.sleep(_RATE_SLEEP)
                        except Exception as e:
                            if "ChatForwardsRestrictedError" in type(e).__name__ or \
                                    "protected chat" in str(e):
                                # Permanent: this message can never be
                                # forwarded. Skip it so the channel is not
                                # blocked on it forever.
                                stats["protected_skipped"] += 1
                                console.print(f"  [yellow]protected message skipped: {msg.id}[/yellow]")
                                last_processed_id = msg.id
                                if advance_offsets and not dry_run:
                                    offsets[_channel_key(ch)] = max(offsets.get(_channel_key(ch), 0), last_processed_id)
                                    _save_offsets(offsets)
                                continue
                            stats["send_failures"] += 1
                            if isinstance(e, FloodWaitTooLong):
                                stats["flood_wait"] = e.seconds
                            channel_failed = True
                            if ch not in stats["incomplete_channels"]:
                                stats["incomplete_channels"].append(ch)
                            if ch not in stats["problem_channels"]:
                                stats["problem_channels"].append(ch)
                            stats["errors"].append(
                                f"{ch}: send failed for message {msg.id} "
                                f"({type(e).__name__}: {e}) - channel may not allow "
                                f"forwarding/sending")
                            console.print(f"  [red]Forward failed: {e} (stopping this channel; "
                                          f"offset will not pass this message)[/red]")
                            break
                last_processed_id = msg.id
                if advance_offsets and not dry_run:
                    offsets[_channel_key(ch)] = max(offsets.get(_channel_key(ch), 0), last_processed_id)
                    _save_offsets(offsets)
                if max_send and (stats["sent"] + stats["would_send"]) >= max_send:
                    stats["capped"] = True
                    channel_failed = True  # offset stops here; rest next run
                    if ch not in stats["incomplete_channels"]:
                        stats["incomplete_channels"].append(ch)
                    break

            if advance_offsets and not dry_run:
                offsets[_channel_key(ch)] = max(offsets.get(_channel_key(ch), 0), last_processed_id if channel_failed else last_id)
                _save_offsets(offsets)
            if stats["capped"]:
                console.print(f"[yellow]Reached max-send cap ({max_send}); "
                              f"remaining messages stay for the next run.[/yellow]")
                break
            if stats.get("flood_wait"):
                console.print(f"[yellow]Flood wait {stats['flood_wait']}s: ending run "
                              f"gracefully; remaining channels stay for the next run.[/yellow]")
                break
            if stats["stopped"]:
                break

        if advance_offsets and not dry_run:
            console.print(f"[cyan]Offsets saved: {OFFSETS_FILE} "
                          f"({len(offsets)} channels)[/cyan]")
        console.print(
            f"\n[bold green]Done[/bold green] — ok channels: {stats['ok_channels']} | "
            f"failed channels: {stats['failed_channels']} | messages sent: {stats['sent']}"
            + (f" | would send (dry-run): {stats['would_send']}" if dry_run else "")
            + f" | send failures: {stats['send_failures']}"
            + f" | duplicates skipped: {stats['duplicates_skipped']}")

        # Push shared state back. Dry-runs and test-target runs (without the
        # explicit --advance-offsets flag) never push, so a test can never
        # make the main channel skip messages.
        if state_mode == "telegram" and not dry_run and advance_offsets:
            try:
                push = await push_state(client, state_chat, base_snapshot=base_snapshot)
            except Exception as e:
                raise _state_unavailable(
                    "push", e,
                    f"Songs were already sent this run (sent={stats['sent']}), "
                    "but the new offsets/state are only on this device for now. "
                    "Do not run from another device until a push succeeds; "
                    "the next successful run merges and pushes them. ") from e
            stats["conflicts"] = push["conflicts"]
            console.print(f"[cyan]State push:[/cyan] pushed={push['pushed']} "
                          f"skipped={push['skipped']} conflicts={push['conflicts']}")
        stats["duration_sec"] = int(time.time()) - stats["started_at"]
        return stats
    except BaseException as e:
        stats["duration_sec"] = int(time.time()) - stats["started_at"]
        if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
            stats["stopped"] = True
            if state_mode == "telegram" and not dry_run and advance_offsets:
                try:
                    await asyncio.shield(push_state(
                        client, state_chat, base_snapshot=base_snapshot))
                    console.print("[cyan]State pushed after stop.[/cyan]")
                except BaseException:
                    pass
        e.stats = stats  # partial report for the admin alert
        raise
    finally:
        await client.disconnect()

async def run_collector(target_override: str | None = None, dry_run: bool = False,
                        state_mode: str | None = None, state_chat: str | None = None,
                        limit_channels: int | None = None,
                        advance_offsets: bool | None = None,
                        max_send: int | None = None,
                        notify: bool = True) -> dict:
    chat = get_state_chat(state_chat)
    mode = get_state_mode(state_mode, chat)
    if advance_offsets is None:
        # Test runs must not consume offsets for the main channel.
        advance_offsets = target_override is None
    if max_send is None:
        try:
            max_send = int(os.environ.get("MCFTC_MAX_SEND", "0") or 0)
        except ValueError:
            max_send = 0
    _clear_stop()
    log_path = _start_run_log()
    console.print("[dim]To stop this run gracefully: press Enter (or q + Enter), "
                  "send /stop to the bot, or press Ctrl+C once.[/dim]")
    if sys.stdin and sys.stdin.isatty():
        _listener_active.set()
        threading.Thread(target=_keyboard_stop_listener, daemon=True).start()
    _ctrl_c = {"count": 0}
    _loop = asyncio.get_running_loop()
    _sigint_installed = False
    def _sigint_handler():
        _ctrl_c["count"] += 1
        if _ctrl_c["count"] >= 2:
            print("\nForce exit (second Ctrl+C).")
            raise KeyboardInterrupt
        print("\nStop requested (Ctrl+C): finishing current message, "
              "saving offsets and pushing state... press Ctrl+C again to force exit.")
        request_stop("ctrl+c")
    _old_sigint = None
    try:
        _loop.add_signal_handler(signal.SIGINT, _sigint_handler)
        _sigint_installed = True
    except (NotImplementedError, RuntimeError, ValueError, OSError):
        try:  # Windows cmd: plain signal handler in the main thread
            _old_sigint = signal.signal(
                signal.SIGINT, lambda s, f: _sigint_handler())
            _sigint_installed = True
        except (ValueError, OSError):
            _sigint_installed = False
    try:
        with _RunLock():
            stats = await _run_collector_impl(
                target_override=target_override, dry_run=dry_run, state_mode=mode,
                state_chat=chat, limit_channels=limit_channels,
                advance_offsets=advance_offsets, max_send=max_send)
    except Exception as e:
        console.print(f"[red]Run failed: {e}[/red]")
        _stop_run_log()
        if notify and not dry_run:
            partial = getattr(e, "stats", None)
            _notify_admins("❌ MCFTC run failed\n"
                           f"device: {_device_name()}\n"
                           f"target: {target_override or _load_target()}\n"
                           f"error: {e}"
                           + (f"\n\nPartial report:\n{_format_run_report(partial)}"
                              if partial else ""),
                           document=log_path)
        raise
    finally:
        if _sigint_installed:
            try:
                _loop.remove_signal_handler(signal.SIGINT)
            except (NotImplementedError, RuntimeError, ValueError, OSError):
                pass
            if _old_sigint is not None:
                try:
                    signal.signal(signal.SIGINT, _old_sigint)
                except (ValueError, OSError):
                    pass
        _listener_active.clear()
        _clear_stop()
    stats["log_file"] = str(log_path)
    _stop_run_log()
    if notify and not dry_run:
        _notify_admins(_format_run_report(stats), document=log_path)
    return stats


# ---------------------------------------------------------------------------
# Telegram bot control (Bot API, long polling, no extra dependency)
# The bot is only a remote control: the collector still runs with your user
# session, in this same process. Something must keep this process running
# (server, computer, or phone) for the bot to answer.
# ---------------------------------------------------------------------------
class BotAPI:
    def __init__(self, token: str):
        self.base = f"https://api.telegram.org/bot{token}"
    def call(self, method: str, params: dict | None = None, timeout: int = 35) -> dict:
        data = json.dumps(params or {}).encode("utf-8")
        req = urllib.request.Request(f"{self.base}/{method}", data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read().decode("utf-8"))
            except Exception:
                raise RuntimeError(f"Bot API HTTP {e.code} on {method}")
        if not payload.get("ok"):
            raise RuntimeError(f"Bot API error on {method}: {payload.get('description', payload)}")
        return payload.get("result")
    def send(self, chat_id, text: str):
        # Telegram limit is 4096 chars; chunk long replies.
        for i in range(0, max(len(text), 1), 3900):
            self.call("sendMessage", {"chat_id": chat_id, "text": text[i:i + 3900],
                                      "disable_web_page_preview": True})
    def send_document(self, chat_id, path, caption: str = ""):
        path = Path(path)
        boundary = "----mcftc" + uuid.uuid4().hex
        body = io.BytesIO()
        def field(name, value):
            body.write(f"--{boundary}\r\nContent-Disposition: form-data; "
                       f'name="{name}"\r\n\r\n{value}\r\n'.encode())
        field("chat_id", str(chat_id))
        if caption: field("caption", caption[:1024])
        body.write(f"--{boundary}\r\nContent-Disposition: form-data; "
                   f'name="document"; filename="{path.name}"\r\n'
                   f"Content-Type: text/plain\r\n\r\n".encode())
        body.write(path.read_bytes())
        body.write(f"\r\n--{boundary}--\r\n".encode())
        req = urllib.request.Request(
            f"{self.base}/sendDocument", data=body.getvalue(),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Bot API HTTP {e.code} on sendDocument") from e
        if not payload.get("ok"):
            raise RuntimeError(f"Bot API error on sendDocument: {payload.get('description', payload)}")
        return payload.get("result")

BOT_WELCOME = f"""👋 Welcome to MCFTC Manager!
I am the remote control for your Music Collector script.

What I can do:
• Start a test run, a dry run, or the main run
• Stop a running collector gracefully with /stop
• Show status and the full report of every run
• Manage source channels, main channel, caption and duplicate filter
• Sync the shared files with the state group
• Manage bot admins

Safety:
• /run test sends only to {TEST_TARGET} and does not consume offsets.
• /run confirm sends to the MAIN channel.
• Do not run the script on two devices at the same time.
• Only admins can control me. Send /myid to see your numeric ID.

Type /help for all commands."""

BOT_HELP = f"""MCFTC bot commands:

/start - welcome and guide
/help - this help

/status - program status and last run
/log - send the latest full run log file
/run test - test run on {TEST_TARGET} (nothing goes to the main channel)
/run confirm - main run (sends to the main channel)
/dryrun - check only, sends nothing
/stop - stop the running collector gracefully (offsets saved)
/channels - list source channels
/addchannel @name - add a source channel
/delchannel @name - remove a source channel
/target - show the main channel
/settarget @name confirm - change the main channel
/caption - caption text under songs
/dedupe - duplicate filter (how many recent days)
/dedupe 7 - set filter to 7 days / /dedupe 0 - turn it off
/proxy - proxy settings / /proxy off - turn proxy off
/statechat - file-sharing (state) group
/sync pull - get the latest files from the group
/sync push - send files to the group
/admins - list bot admins
/addadmin 123456789 - add an admin (they send /myid first)
/deladmin 123456789 - remove an admin
/myid - your numeric ID and this chat ID"""

_bot_state = {"task": None, "last_stats": None, "last_error": ""}

async def _bot_run_and_report(api: BotAPI, chat_id, **kwargs):
    try:
        stats = await run_collector(**kwargs)
        _bot_state["last_stats"] = stats; _bot_state["last_error"] = ""
        api.send(chat_id, _format_run_report(stats))
        log_file = stats.get("log_file")
        if log_file and Path(log_file).exists() and hasattr(api, "send_document"):
            api.send_document(chat_id, log_file, caption="Full run log")
    except Exception as e:
        _bot_state["last_error"] = str(e)
        api.send(chat_id, f"❌ Run failed: {e}")
    finally:
        _bot_state["task"] = None

async def _maybe_push_state(api: BotAPI, chat_id):
    chat = get_state_chat()
    if get_state_mode(state_chat=chat) == "telegram" and chat:
        result = await sync_state("push", chat)
        api.send(chat_id, f"State push: pushed={result['pushed']} conflicts={result['conflicts']}")

async def handle_bot_command(api: BotAPI, chat_id, user_id, text: str):
    parts = text.strip().split(maxsplit=1)
    cmd = parts[0].split("@")[0].lower() if parts else ""
    arg = parts[1].strip() if len(parts) > 1 else ""
    admins = get_admin_ids()

    if cmd == "/myid":
        api.send(chat_id, f"Your user id: {user_id}\nThis chat id: {chat_id}\n"
                 + ("" if admins else "No admins configured yet. Set MCFTC_ADMIN_IDS="
                    f"{user_id} (env) and restart the bot."))
        return
    if not admins:
        api.send(chat_id, "Bot is locked: no admin ids configured. Send /myid, "
                          "set MCFTC_ADMIN_IDS, then restart the bot.")
        return
    if user_id not in admins:
        api.send(chat_id, "⛔ Unauthorized.")
        return

    running = ((_bot_state["task"] is not None and not _bot_state["task"].done())
               or LOCK_FILE.exists())
    mutating = cmd in ("/run", "/dryrun", "/addchannel", "/delchannel",
                       "/settarget", "/caption", "/proxy", "/sync", "/statechat",
                       "/dedupe", "/duplicates", "/addadmin", "/deladmin")
    if running and mutating:
        api.send(chat_id, "⏳ A run is already in progress. Wait for it to finish.")
        return

    if cmd == "/stop":
        if running:
            request_stop("bot /stop")
            api.send(chat_id, "🛑 Stop requested. The collector will finish the "
                              "current message, save offsets, push state and "
                              "send the report.")
        else:
            api.send(chat_id, "No run is in progress on this device/host.")
    elif cmd == "/start":
        api.send(chat_id, BOT_WELCOME)
    elif cmd == "/help":
        api.send(chat_id, BOT_HELP)
    elif cmd == "/admins":
        env_ids = _env_admin_ids()
        lines = [f"• {i}" + (" (from MCFTC_ADMIN_IDS env)" if i in env_ids else "")
                 for i in sorted(admins)]
        api.send(chat_id, f"Bot admins ({len(admins)}):\n" + "\n".join(lines)
                 + "\n\nAdd: /addadmin <numeric id>   Remove: /deladmin <numeric id>"
                 + "\nThe person must first send /myid to this bot to get their id.")
    elif cmd in ("/addadmin", "/deladmin"):
        if not arg.isdigit():
            api.send(chat_id, f"Usage: {cmd} <numeric id>\n"
                              "The person sends /myid to this bot first.")
            return
        target_id = int(arg)
        stored = set()
        for v in _load_local_config().get("admin_ids", []) or []:
            try:
                stored.add(int(v))
            except (TypeError, ValueError):
                pass
        if cmd == "/addadmin":
            if target_id in admins:
                api.send(chat_id, f"{target_id} is already an admin."); return
            stored.add(target_id); _save_admin_ids(stored)
            api.send(chat_id, f"✅ Admin added: {target_id}\n"
                              f"Admins now: {sorted(get_admin_ids())}")
        else:
            if target_id == user_id:
                api.send(chat_id, "⛔ You cannot remove yourself."); return
            if target_id in _env_admin_ids():
                api.send(chat_id, f"⛔ {target_id} comes from MCFTC_ADMIN_IDS env; "
                                  "remove it there and restart."); return
            if target_id not in stored:
                api.send(chat_id, f"{target_id} is not a stored admin."); return
            if len(get_admin_ids()) <= 1:
                api.send(chat_id, "⛔ Cannot remove the last admin."); return
            stored.discard(target_id); _save_admin_ids(stored)
            api.send(chat_id, f"✅ Admin removed: {target_id}\n"
                              f"Admins now: {sorted(get_admin_ids())}")
    elif cmd == "/status":
        chat = get_state_chat()
        api.send(chat_id,
                 f"running: {running}\nchannels: {len(_load_channels())}\n"
                 f"main target: {_load_target() or '(not set)'}\n"
                 f"offsets tracked: {len(_load_offsets())}\n"
                 f"duplicate filter: {_dedupe_days():g} days\n"
                 f"state mode: {get_state_mode(state_chat=chat)}"
                 f"{' (' + chat + ')' if chat else ''}\n"
                 f"login files present: {bool(_load_creds() and _load_session())}\n"
                 f"device: {_device_name()}\nadmins: {sorted(get_admin_ids())}\n"
                 + ("last run:\n" + _format_run_report(_bot_state["last_stats"])
                    if _bot_state["last_stats"] else
                    f"last run: {_bot_state['last_error'] or '(none this session)'}"))
    elif cmd == "/log":
        log_file = _latest_run_log()
        if log_file and hasattr(api, "send_document"):
            api.send_document(chat_id, log_file, caption=f"Latest run log: {log_file.name}")
        else:
            api.send(chat_id, "No run log yet on this device/host.")
    elif cmd == "/run":
        if arg == "test":
            api.send(chat_id, f"▶️ Test run to {TEST_TARGET} started (offsets not consumed).")
            _bot_state["task"] = asyncio.create_task(
                _bot_run_and_report(api, chat_id, target_override=TEST_TARGET, notify=False))
        elif arg == "confirm":
            api.send(chat_id, "▶️ MAIN run started.")
            _bot_state["task"] = asyncio.create_task(_bot_run_and_report(api, chat_id, notify=False))
        else:
            api.send(chat_id, f"Use /run test  (safe, {TEST_TARGET})  or  /run confirm  (MAIN target).")
    elif cmd == "/dryrun":
        api.send(chat_id, "▶️ Dry run started (nothing will be sent).")
        _bot_state["task"] = asyncio.create_task(
            _bot_run_and_report(api, chat_id, target_override=TEST_TARGET, dry_run=True, notify=False))
    elif cmd == "/channels":
        channels = _load_channels()
        api.send(chat_id, f"{len(channels)} source channels:\n" +
                 "\n".join(f"{i}. {c}" for i, c in enumerate(channels[:30], 1)) +
                 ("\n…" if len(channels) > 30 else ""))
    elif cmd == "/addchannel":
        if not arg:
            api.send(chat_id, "Usage: /addchannel <@name|id|link>"); return
        channels = _load_channels()
        if arg in channels:
            api.send(chat_id, "Already in the list."); return
        channels.append(arg); _save_channels(channels)
        api.send(chat_id, f"✅ Added. Now {len(channels)} channels.")
        await _maybe_push_state(api, chat_id)
    elif cmd == "/delchannel":
        channels = _load_channels()
        removed = None
        if arg.isdigit() and 1 <= int(arg) <= len(channels):
            removed = channels.pop(int(arg) - 1)
        elif arg in channels:
            channels.remove(arg); removed = arg
        if not removed:
            api.send(chat_id, "Not found. Usage: /delchannel <@name|id|number>"); return
        _save_channels(channels)
        api.send(chat_id, f"✅ Removed {removed}. Now {len(channels)} channels.")
        await _maybe_push_state(api, chat_id)
    elif cmd == "/target":
        api.send(chat_id, f"Main target: {_load_target() or '(not set)'}\nTest target: {TEST_TARGET}")
    elif cmd == "/settarget":
        bits = arg.rsplit(maxsplit=1)
        if len(bits) != 2 or bits[1] != "confirm":
            api.send(chat_id, "Usage: /settarget <@name|id> confirm"); return
        _save_target(bits[0])
        (BACKUP_DIR / "target_peer.txt").unlink(missing_ok=True)
        api.send(chat_id, f"✅ Main target set to {bits[0]}")
        await _maybe_push_state(api, chat_id)
    elif cmd == "/caption":
        if not arg:
            api.send(chat_id, "Caption template:\n" + _load_caption_template())
        elif arg == "reset":
            _save_caption_template("{time}\n<a href=\"{link}\">🎵 {channel}</a>\n{custom}")
            api.send(chat_id, "✅ Caption reset.")
            await _maybe_push_state(api, chat_id)
        else:
            _save_caption_template(arg)
            api.send(chat_id, "✅ Caption template updated.")
            await _maybe_push_state(api, chat_id)
    elif cmd == "/proxy":
        proxy = _load_proxy()
        if not arg:
            api.send(chat_id, f"Proxy: {proxy['addr']}:{proxy['port']}" if proxy else "Proxy: off")
        elif arg == "off":
            _save_proxy(None); api.send(chat_id, "✅ Proxy off (local only, not synced).")
        elif re.fullmatch(r"[^:\s]+:\d+", arg):
            addr, port = arg.rsplit(":", 1)
            _save_proxy({"addr": addr, "port": int(port)})
            api.send(chat_id, f"✅ Proxy set to {addr}:{port} (local only, not synced).")
        else:
            api.send(chat_id, "Usage: /proxy | /proxy off | /proxy <addr:port>")
    elif cmd == "/statechat":
        if not arg:
            api.send(chat_id, f"State group: {get_state_chat() or '(not set)'}")
        else:
            cfg = _load_local_config()
            cfg["state_chat"] = arg; cfg["state_mode"] = "telegram"
            _save_local_config(cfg)
            api.send(chat_id, f"✅ State group set to {arg}. Use /sync push for first upload "
                              "or /sync pull on a new device.")
    elif cmd in ("/dedupe", "/duplicates"):
        if not arg:
            days = _dedupe_days()
            api.send(chat_id, "Duplicate filter: " +
                     ("off" if days == 0 else f"last {days:g} days") +
                     "\nTo change: /dedupe 7  or turn off: /dedupe 0")
        else:
            try:
                days = float(arg.replace("off", "0"))
                set_dedupe_days(days)
            except ValueError:
                api.send(chat_id, "That is not a valid number. Example: /dedupe 7 or /dedupe 0")
                return
            api.send(chat_id, "✅ Duplicate filter set to: " +
                     ("off" if days == 0 else f"last {days:g} days"))
            await _maybe_push_state(api, chat_id)
    elif cmd == "/sync":
        if arg not in ("pull", "push"):
            api.send(chat_id, "Usage: /sync pull | /sync push"); return
        try:
            result = await sync_state(arg, get_state_chat())
            api.send(chat_id, f"✅ Sync {arg}: { {k: v for k, v in result.items() if k != 'remote'} }")
        except Exception as e:
            api.send(chat_id, f"❌ Sync failed: {e}")
    else:
        api.send(chat_id, "Unknown command.\n" + BOT_HELP)

async def run_bot(token: str | None = None):
    token = (token or get_bot_token()).strip()
    if not token:
        raise RuntimeError("Bot token missing. Set MCFTC_BOT_TOKEN (from @BotFather). "
                           "Never paste the token into a group chat.")
    api = BotAPI(token)
    me = await asyncio.to_thread(api.call, "getMe")
    console.print(f"[green]Bot @{me.get('username')} is running.[/green] "
                  f"Admins: {sorted(get_admin_ids()) or 'NONE - send /myid to the bot'}")
    try:
        await asyncio.to_thread(api.call, "setMyCommands", {"commands": [
            {"command": c, "description": d} for c, d in [
                ("start", "Welcome and guide"), ("status", "Config and last run"),
                ("log", "Latest full run log"),
                ("run", "test | confirm"),
                ("dryrun", "Scan only"), ("stop", "Stop running collector"),
                ("channels", "List source channels"),
                ("addchannel", "Add source channel"), ("delchannel", "Remove source channel"),
                ("target", "Show main target"), ("caption", "Show/set caption"),
                ("proxy", "Show/set proxy"), ("statechat", "Show/set state group"),
                ("dedupe", "Duplicate filter days"), ("sync", "pull | push"),
                ("admins", "List bot admins"), ("addadmin", "Add admin by numeric id"),
                ("deladmin", "Remove admin by numeric id"),
                ("myid", "Your ids"), ("help", "All commands")]]})
    except Exception:
        pass
    offset = int(_load_local_config().get("bot_update_offset", 0) or 0)
    while True:
        try:
            updates = await asyncio.to_thread(
                api.call, "getUpdates",
                {"offset": offset, "timeout": 30, "allowed_updates": ["message"]}, 40)
        except Exception as e:
            if "conflict" in str(e).lower() or "409" in str(e):
                console.print("[yellow]Another MCFTC instance is already running the bot; "
                              "this instance will not poll.[/yellow]")
                return "conflict"
            console.print(f"[yellow]Bot polling error: {e}; retrying in 5s[/yellow]")
            await asyncio.sleep(5); continue
        for update in updates or []:
            offset = max(offset, int(update.get("update_id", 0)) + 1)
            cfg = _load_local_config(); cfg["bot_update_offset"] = offset
            _save_local_config(cfg)
            msg = update.get("message") or {}
            text = msg.get("text") or ""
            if not text.startswith("/"):
                continue
            try:
                await handle_bot_command(api, msg["chat"]["id"],
                                         (msg.get("from") or {}).get("id"), text)
            except Exception as e:
                console.print(f"[red]Bot command error: {e}[/red]")



def _format_run_report(stats: dict) -> str:
    def fmt_time(ts):
        try:
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
        except Exception:
            return "?"
    dur = stats.get("duration_sec")
    dur_text = (f"{dur // 60}m {dur % 60}s" if isinstance(dur, int) else "?")
    total = stats.get("channels") or 0
    ok, failed = stats.get("ok_channels", 0), stats.get("failed_channels", 0)
    incomplete = stats.get("incomplete_channels") or []
    lines = [("🛑 MCFTC run stopped by request" if stats.get("stopped")
              else "✅ MCFTC run finished")
             + (" (dry run)" if stats.get("dry_run") else ""),
             f"target: {stats.get('target')}   device: {stats.get('device', '?')}",
             f"started: {fmt_time(stats.get('started_at'))}   duration: {dur_text}",
             f"channels: {total} total | {ok} ok | {failed} problem",
             f"messages checked: {stats.get('messages_checked', 0)} | "
             f"audio found: {stats.get('audio_found', 0)}",
             f"sent: {stats.get('sent', 0)}"
             + (f" | would send: {stats.get('would_send', 0)}" if stats.get("dry_run") else "")
             + f" | duplicates skipped: {stats.get('duplicates_skipped', 0)}",
             f"incomplete/failed messages: {stats.get('send_failures', 0)}"]
    if incomplete:
        lines.append(f"⚠️ incomplete channels ({len(incomplete)}): "
                     + ", ".join(incomplete[:20])
                     + (" …" if len(incomplete) > 20 else ""))
        lines.append("Their offsets did not pass the failed message; "
                     "they will retry next run.")
    if stats.get("capped"):
        lines.append("⚠️ max-send cap reached; remainder stays for next run")
    if stats.get("conflicts"):
        lines.append(f"⚠️ state conflicts: {stats['conflicts']}")
    errors = stats.get("errors") or []
    if errors:
        lines.append(f"⚠️ problem channels ({len(errors)}):")
        lines.extend(f"• {e}" for e in errors[:30])
        if len(errors) > 30:
            lines.append(f"… and {len(errors) - 30} more")
    if stats.get("reset_channels"):
        lines.append("⚠️ backlog guard (offset too old, last 10 only):")
        lines += [f"• {d}" for d in stats["reset_channels"]]
    if stats.get("protected_skipped"):
        lines.append(f"protected messages skipped: {stats['protected_skipped']}")
    if stats.get("flood_wait"):
        lines.append(f"⏳ flood wait {stats['flood_wait']}s: run ended early, "
                     f"remaining channels stay for the next run")
    dup_detail = stats.get("duplicates_detail") or []
    if dup_detail:
        lines.append(f"🔁 duplicates skipped ({len(dup_detail)}):")
        lines.extend(f"• {d}" for d in dup_detail[:30])
        if len(dup_detail) > 30:
            lines.append(f"… and {len(dup_detail) - 30} more")
    if not errors and not incomplete:
        lines.append("No problem channels. 🎵")
    return "\n".join(lines)

def _notify_admins(text: str, document=None):
    """Send a report/alert to bot admins. No polling needed, so cron and
    manual runs can report too. Silently does nothing without token/admins."""
    token = get_bot_token()
    admins = get_admin_ids()
    if not token or not admins:
        return
    api = BotAPI(token)
    for admin_id in admins:
        try:
            api.send(admin_id, text)
            if document and Path(document).exists():
                api.send_document(admin_id, document, caption="Full run log")
        except Exception as e:
            console.print(f"[yellow]Could not notify admin {admin_id}: {e}[/yellow]")

async def run_serve(token: str | None = None, interval_hours: float | None = None,
                    schedule_target: str | None = None, run_on_start: bool = False):
    """All-in-one portable mode: bot polling + collector every N hours in a
    single process. Move it to any host and run:  python mcftc.py --serve
    Do NOT also enable an external cron for the same collector."""
    if interval_hours is None:
        try:
            interval_hours = float(os.environ.get("MCFTC_INTERVAL_HOURS", "3") or 3)
        except ValueError:
            interval_hours = 3.0
    schedule_target = schedule_target or os.environ.get("MCFTC_SCHEDULE_TARGET", "").strip() or None
    console.print(f"[green]Serve mode:[/green] bot + collector every {interval_hours}h, "
                  f"scheduled target: {schedule_target or _load_target() or '(main target)'}")
    if schedule_target == TEST_TARGET:
        console.print("[yellow]Scheduled target is the test channel: offsets will not be "
                      "consumed, so the same messages may be sent again each cycle.[/yellow]")
    bot_task = asyncio.create_task(run_bot(token))
    next_run = time.monotonic() if run_on_start else time.monotonic() + interval_hours * 3600
    try:
        while True:
            if bot_task.done():
                result = bot_task.result() if not bot_task.cancelled() else None
                if result == "conflict":
                    console.print("[yellow]Another instance owns the bot; stopping serve "
                                  "mode here to avoid duplicate scheduled runs.[/yellow]")
                    return
                console.print("[yellow]Bot stopped unexpectedly; restarting it in 10s.[/yellow]")
                await asyncio.sleep(10)
                bot_task = asyncio.create_task(run_bot(token))
                continue
            wait = next_run - time.monotonic()
            if wait > 0:
                await asyncio.sleep(min(wait, 30))
                continue
            next_run = time.monotonic() + interval_hours * 3600
            if LOCK_FILE.exists():
                console.print("[yellow]Scheduled run skipped: a run is already in progress.[/yellow]")
                continue
            try:
                await run_collector(target_override=schedule_target)
            except Exception as e:
                console.print(f"[red]Scheduled run failed: {e}[/red]")  # admins already notified
    finally:
        bot_task.cancel()

# ---------------------------------------------------------------------------
# Manual menu extras + CLI entry point
# ---------------------------------------------------------------------------

def dedupe_menu():
    current = _dedupe_days()
    console.print(f"[bold]Duplicate filter:[/bold] "
                  f"{'off' if current == 0 else f'last {current:g} days'}")
    console.print("[dim]Songs with exactly the same file size and duration as one "
                  "sent in this period are skipped. 0 = off. Enter = no change.[/dim]")
    raw = Prompt.ask("New period in days (0-365)", default="").strip()
    if not raw:
        console.print("[yellow]No change.[/yellow]")
        return
    try:
        days = float(raw)
        set_dedupe_days(days)
    except ValueError:
        console.print("[red]Invalid number. Use e.g. 7, or 0 to turn off.[/red]")
        return
    console.print(f"[green]Duplicate filter set to "
                  f"{'off' if days == 0 else f'last {days:g} days'}.[/green]")

async def state_sync_menu():
    chat = get_state_chat()
    console.print(f"[bold]State group:[/bold] {chat or '(not set)'}  "
                  f"mode={get_state_mode(state_chat=chat)}")
    console.print("[dim]Create a PRIVATE Telegram group, add only yourself (and your bot). "
                  "State files (not secrets) will be stored there as documents.[/dim]")
    action = Prompt.ask("Action: [s]et group, [p]ull, [u]push, [l]ocal mode, Enter=cancel",
                        default="")
    action = action.strip().lower()
    if action == "s":
        value = Prompt.ask("State group id (-100...), @username or t.me link", default="").strip()
        if value:
            cfg = _load_local_config()
            cfg["state_chat"] = value; cfg["state_mode"] = "telegram"
            _save_local_config(cfg)
            console.print("[green]State group saved. Next: push from your main device "
                          "for the first upload, pull on other devices.[/green]")
    elif action == "p":
        console.print(str(await sync_state("pull", chat)))
    elif action == "u":
        console.print(str(await sync_state("push", chat)))
    elif action == "l":
        cfg = _load_local_config(); cfg["state_mode"] = "local"; _save_local_config(cfg)
        console.print("[green]Local-only mode. State group setting kept for later.[/green]")

async def maybe_push_after_edit():
    chat = get_state_chat()
    if get_state_mode(state_chat=chat) == "telegram" and chat:
        if Prompt.ask("Push this change to the Telegram state group now?",
                      choices=["y", "n"], default="y") == "y":
            console.print(str(await sync_state("push", chat)))

def offline_check() -> int:
    chat = get_state_chat()
    print(f"data dir: {CFG}\n  essential (must have): {ESSENTIAL_DIR}\n  backup (state cache): {BACKUP_DIR}")
    print(f"login (creds+session): {bool(_load_creds() and _load_session())}")
    print(f"channels: {len(_load_channels())}  offsets: {len(_load_offsets())}")
    print(f"main target set: {bool(_load_target())}  test target: {TEST_TARGET}")
    print(f"state mode: {get_state_mode(state_chat=chat)}  state group set: {bool(chat)}")
    print(f"bot token set: {bool(get_bot_token())}  "
          f"admin ids: {sorted(get_admin_ids())}")
    print("No Telegram connection was made.")
    return 0

async def main():
    # Bot auto-starts with the manual script when a token is configured, so
    # manual use and bot control always come together. If another instance
    # (e.g. your server) already owns the bot, this one simply does not poll.
    bot_task = None
    env_token = get_bot_token()
    if env_token and os.environ.get("MCFTC_BOT_AUTOSTART", "1") != "0":
        bot_task = asyncio.create_task(run_bot(env_token))
        console.print("[cyan]Telegram bot auto-started in the background.[/cyan]")
    elif not env_token:
        console.print("[dim]Bot not auto-started (no bot token saved). "
                      "Use menu option 8 once to enter and save it.[/dim]")
    try:
      while True:
        show_menu()
        choice = ""
        try:
            choice = await asyncio.to_thread(
                Prompt.ask, "Choose an option", default="0",
                choices=["1", "2", "3", "4", "5", "6", "7", "8", "9", "0"])
            if choice == "0":
                break
            elif choice == "1":
                console.print(f"[bold]Main target: {_load_target() or '(not set)'}[/bold]")
                console.print("  [1] Run to MAIN target\n"
                              f"  [2] Test run to {TEST_TARGET} (offsets not consumed)\n"
                              "  [3] Dry run (send nothing)\n"
                              "  [Enter] Cancel")
                sub = await asyncio.to_thread(
                    Prompt.ask, "Run type", default="",
                    choices=["1", "2", "3", ""])
                if sub == "1":
                    sure = await asyncio.to_thread(
                        Prompt.ask,
                        f"Send to MAIN target {_load_target()}?",
                        choices=["y", "n"], default="n")
                    if sure == "y":
                        stats = await run_collector()
                        console.print(str(stats))
                    else:
                        console.print("[yellow]Cancelled. Nothing sent.[/yellow]")
                elif sub == "2":
                    stats = await run_collector(target_override=TEST_TARGET)
                    console.print(str(stats))
                elif sub == "3":
                    stats = await run_collector(target_override=TEST_TARGET,
                                                dry_run=True)
                    console.print(str(stats))
            elif choice == "2":
                await telegram_login_logout()
            elif choice == "3":
                await asyncio.to_thread(edit_channels); await maybe_push_after_edit()
            elif choice == "4":
                await asyncio.to_thread(edit_target_chat); await maybe_push_after_edit()
            elif choice == "5":
                await asyncio.to_thread(manage_proxy)
            elif choice == "6":
                await asyncio.to_thread(edit_caption_template); await maybe_push_after_edit()
            elif choice == "7":
                await state_sync_menu()
            elif choice == "9":
                await asyncio.to_thread(dedupe_menu); await maybe_push_after_edit()
            elif choice == "8":
                if bot_task is not None and not bot_task.done():
                    console.print("[green]Bot is running in the background.[/green]")
                    sub = await asyncio.to_thread(
                        Prompt.ask, "[1] Keep running  [2] Stop bot  "
                        "[3] Stop and delete saved token  [Enter] Back",
                        default="", choices=["1", "2", "3", ""])
                    if sub in ("2", "3"):
                        bot_task.cancel(); bot_task = None
                        console.print("[yellow]Bot stopped.[/yellow]")
                        if sub == "3":
                            _delete_bot_token()
                            console.print("[yellow]Saved bot token deleted.[/yellow]")
                    continue
                token = get_bot_token()
                if not token:
                    import getpass
                    token = (await asyncio.to_thread(
                        getpass.getpass,
                        "Bot token (hidden, saved encrypted on this device): ")).strip()
                    if not token:
                        console.print("[yellow]No token entered.[/yellow]")
                        continue
                    _save_bot_token(token)
                    console.print("[green]Bot token saved (encrypted, "
                                  "essential/bot_token.enc).[/green]")
                bot_task = asyncio.create_task(run_bot(token))
                console.print("[cyan]Bot started in the background. "
                              "Menu stays available.[/cyan]")
        except (KeyboardInterrupt, asyncio.CancelledError):
            if choice == "1":
                console.print("[yellow]Run stopped. Back to menu.[/yellow]")
                continue
            break
        except Exception as e:
            console.print(f"[red]Error: {e}[/red]")
    finally:
        if bot_task is not None:
            bot_task.cancel()

def cli() -> int:
    parser = argparse.ArgumentParser(prog="mcftc.py", description="Music Collector from Telegram Channel")
    parser.add_argument("--run", action="store_true", help="run collector once (cron mode)")
    parser.add_argument("--dry-run", action="store_true", help="scan only, send nothing")
    parser.add_argument("--bot", action="store_true", help="run Telegram bot control only")
    parser.add_argument("--serve", action="store_true",
                        help="all-in-one: bot + collector scheduler in one process (portable)")
    parser.add_argument("--interval-hours", type=float,
                        help="serve scheduler interval (default 3, or MCFTC_INTERVAL_HOURS)")
    parser.add_argument("--schedule-target",
                        help="serve scheduler target (default: main target; your test channel for testing)")
    parser.add_argument("--run-on-start", action="store_true",
                        help="serve: run collector immediately at startup")
    parser.add_argument("--max-send", type=int,
                        help="optional per-run send cap (default unlimited)")
    parser.add_argument("--sync", choices=["pull", "push"], help="sync state with Telegram group")
    parser.add_argument("--check", action="store_true", help="offline config check, no connection")
    parser.add_argument("--stop", action="store_true",
                        help="gracefully stop a collector running on this device")
    parser.add_argument("--target", help="target override, e.g. your_test_channel (offsets not consumed)")
    parser.add_argument("--limit-channels", type=int, help="only scan first N channels (testing)")
    parser.add_argument("--state", choices=["local", "telegram"], help="state backend")
    parser.add_argument("--state-chat", help="state group id/@username/link")
    parser.add_argument("--advance-offsets", action="store_true",
                        help="with --target: also consume offsets (explicit, dangerous for tests)")
    args = parser.parse_args()

    if args.check:
        return offline_check()
    if args.stop:
        request_stop("cli --stop")
        print("Stop requested. The running collector will finish the current "
              "message, save offsets, push state and report.")
        return 0
    try:
        if args.serve:
            asyncio.run(run_serve(interval_hours=args.interval_hours,
                                  schedule_target=args.schedule_target,
                                  run_on_start=args.run_on_start))
            return 0
        if args.bot:
            asyncio.run(run_bot())
            return 0
        if args.sync:
            asyncio.run(sync_state(args.sync, get_state_chat(args.state_chat)))
            return 0
        if args.run or args.dry_run:
            stats = asyncio.run(run_collector(
                target_override=args.target, dry_run=args.dry_run,
                state_mode=args.state, state_chat=args.state_chat,
                limit_channels=args.limit_channels,
                advance_offsets=True if args.advance_offsets else None,
                max_send=args.max_send))
            return 0 if stats["send_failures"] == 0 else 1
        asyncio.run(main())  # original manual menu
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(cli())
