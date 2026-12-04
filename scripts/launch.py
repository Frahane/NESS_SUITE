#!/usr/bin/env python3
"""NESS Suite launcher: start / stop / status.

Called by start.bat / stop.bat (Windows) and start.sh / stop.sh (Linux, macOS).
Standard library only; needs Python 3.10+.

First start:
  * creates .venv and installs requirements.txt (again only when it changes)
  * writes .env from .env.example with HTTP and SMTP bound to 127.0.0.1
Every start:
  * checks the HTTP port before launching (in use, or reserved by Windows)
  * runs app.py from .venv, then opens http://127.0.0.1:<port>/console

  python scripts/launch.py start [--background] [--no-browser]
  python scripts/launch.py stop
  python scripts/launch.py status
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WIN = os.name == "nt"
VENV = ROOT / ".venv"
VPY = VENV / ("Scripts/python.exe" if WIN else "bin/python")
REQ = ROOT / "requirements.txt"
STAMP = VENV / ".requirements.sha256"
ENV = ROOT / ".env"
ENV_EXAMPLE = ROOT / ".env.example"
PIDFILE = ROOT / "ness-suite.pid"
LOGFILE = ROOT / "ness-suite.log"
MIN_PY = (3, 10)
NOWIN = 0x08000000 if WIN else 0  # CREATE_NO_WINDOW for helper commands


def say(msg: str) -> None:
    print(f"[ness] {msg}", flush=True)


def die(msg: str, code: int = 1) -> int:
    print(f"[ness] {msg}", file=sys.stderr, flush=True)
    return code


# ── .env (same precedence as config.py: environment first, then .env) ─────

def env_value(key: str, default: str) -> str:
    val = os.environ.get(key)
    if val:
        return val
    found = None
    if ENV.is_file():
        pat = re.compile(r"^\s*(?:export\s+)?" + re.escape(key) + r"\s*=\s*(.*)$")
        for line in ENV.read_text(encoding="utf-8", errors="replace").splitlines():
            m = pat.match(line)
            if not m:
                continue
            v = m.group(1).strip()
            if v[:1] in ("'", '"') and v[-1:] == v[:1] and len(v) > 1:
                v = v[1:-1]
            else:
                v = re.split(r"\s+#", v, maxsplit=1)[0].strip()
            found = v or found
    return found or default


def bind_addr() -> tuple[str, int]:
    host = env_value("HTTP_HOST", "0.0.0.0")
    try:
        port = int(env_value("HTTP_PORT", "5000"))
    except ValueError:
        port = 5000
    return host, port


def browse_host(host: str) -> str:
    if host in ("", "0.0.0.0", "::", "localhost"):
        return "127.0.0.1"
    return f"[{host}]" if ":" in host else host


def ensure_env() -> None:
    if ENV.exists() or not ENV_EXAMPLE.is_file():
        return
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    note = "# Set by the start script: this machine only. Use 0.0.0.0 to serve your LAN.\n"
    text = re.sub(r"(?m)^HTTP_HOST=.*$", lambda _m: note + "HTTP_HOST=127.0.0.1", text, count=1)
    text = re.sub(r"(?m)^SMTP_HOST=.*$", lambda _m: "SMTP_HOST=127.0.0.1", text, count=1)
    old_umask = os.umask(0o077)
    try:
        ENV.write_text(text, encoding="utf-8")
    finally:
        os.umask(old_umask)
    if not WIN:
        try:
            os.chmod(ENV, 0o600)
        except OSError as exc:
            return die(f"could not secure .env permissions: {exc}")
    say("wrote .env from .env.example (HTTP and SMTP on 127.0.0.1 only; mode 0600)")


# ── .venv ────────────────────────────────────────────────────────────────

def _venv_runs() -> bool:
    if not VPY.exists():
        return False
    try:
        return subprocess.run([str(VPY), "-c", "import sys"], capture_output=True,
                              timeout=30, creationflags=NOWIN).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _deps_ok() -> bool:
    """Check only dependencies required for the base application runtime.

    xPub derivation and browser Web Push are optional capabilities. Their
    dependencies are checked separately and must never prevent unrelated suite
    products from starting.
    """
    check = (
        "import importlib.util,sys; "
        "mods=('flask','werkzeug','aiosmtpd','dotenv','cryptography','waitress'); "
        "missing=[m for m in mods if importlib.util.find_spec(m) is None]; "
        "sys.exit(1 if missing else 0)"
    )
    try:
        return subprocess.run([str(VPY), "-c", check], capture_output=True,
                              timeout=60, creationflags=NOWIN).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _optional_module_present(module: str) -> bool:
    check = "import importlib.util,sys; sys.exit(0 if importlib.util.find_spec(%r) else 1)" % module
    try:
        return subprocess.run([str(VPY), "-c", check], capture_output=True,
                              timeout=20, creationflags=NOWIN).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _xpub_backend_ready() -> bool:
    try:
        result = subprocess.run(
            [str(VPY), str(ROOT / "scripts" / "configure_xpub_backend.py"), "--check-only"],
            capture_output=True, text=True, timeout=20, creationflags=NOWIN,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def warn_optional_capabilities() -> None:
    """Report optional capability gaps to the operator terminal only."""
    xpub_enabled = env_value("NCH_XPUB_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}
    if xpub_enabled and not _xpub_backend_ready():
        say('operator warning: the built-in xPub runtime could not be loaded; check the Python source installation.')
    try:
        from webpush_runtime import webpush_runtime_status
        push_status = webpush_runtime_status()
    except Exception:
        push_status = {"enabled": False, "ready": False, "reason": "runtime_check_failed"}
    if push_status.get("enabled") and not push_status.get("ready"):
        say("operator warning: browser Web Push is enabled but not ready; "
            "run scripts/check_webpush_runtime.py and install requirements-webpush-termux.txt when needed")


def ensure_venv() -> int:
    if not _venv_runs():
        fresh = not VENV.exists()
        say("creating .venv ..." if fresh else ".venv is broken, rebuilding it ...")
        cmd = [sys.executable, "-m", "venv", str(VENV)] + ([] if fresh else ["--clear"])
        if subprocess.run(cmd).returncode != 0 or not _venv_runs():
            hint = "" if WIN else " (Debian/Ubuntu: sudo apt install python3-venv)"
            return die("could not create .venv" + hint)
        STAMP.unlink(missing_ok=True)
    want = hashlib.sha256(REQ.read_bytes()).hexdigest() if REQ.is_file() else ""
    have = STAMP.read_text().strip() if STAMP.is_file() else ""
    if want and want != have:
        say("installing requirements.txt into .venv (first start needs internet) ...")
        rc = subprocess.run([str(VPY), "-m", "pip", "install", "--disable-pip-version-check",
                             "-q", "-r", str(REQ)]).returncode
        if rc == 0:
            STAMP.write_text(want)
        elif _deps_ok():
            say("pip failed; the packages already in .venv are enough, carrying on")
        else:
            return die("pip install failed: check the internet connection and run start again")
    return 0


# ── processes and ports ──────────────────────────────────────────────────

def alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if WIN:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = wintypes.DWORD()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def read_pid() -> tuple[int, int]:
    try:
        pid, port = PIDFILE.read_text().split()[:2]
        return int(pid), int(port)
    except (OSError, ValueError):
        return 0, 0


def http_up(base: str) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(base + "/", timeout=2):
            return True
    except urllib.error.HTTPError:
        return True
    except (OSError, ValueError):
        return False


def try_bind(host: str, port: int) -> OSError | None:
    fam = socket.AF_INET6 if ":" in host else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_STREAM)
    try:
        if not WIN:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host or "0.0.0.0", port))
        return None
    except OSError as exc:
        return exc
    finally:
        s.close()


def _run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15,
                              creationflags=NOWIN, errors="replace").stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def win_port_owner(port: int) -> str:
    for line in _run(["netstat", "-ano", "-p", "TCP"]).splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[3] == "LISTENING" and parts[1].endswith(f":{port}"):
            pid = parts[4]
            row = _run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"]).strip()
            name = row.split('","')[0].strip('"') if row.startswith('"') else "?"
            return f"PID {pid} ({name})"
    return ""


def win_reserved(port: int) -> tuple[int, int] | None:
    out = _run(["netsh", "interface", "ipv4", "show", "excludedportrange", "protocol=tcp"])
    for line in out.splitlines():
        m = re.match(r"^\s*(\d+)\s+(\d+)\s*(\*?)\s*$", line)
        if m and not m.group(3) and int(m.group(1)) <= port <= int(m.group(2)):
            return int(m.group(1)), int(m.group(2))
    return None


def port_problem(host: str, port: int) -> str:
    exc = try_bind(host, port)
    if exc is None:
        return ""
    code = getattr(exc, "winerror", None) or exc.errno
    if code in (errno.EADDRINUSE, 10048):
        who = win_port_owner(port) if WIN else ""
        return (f"port {port} is already in use{' by ' + who if who else ''}.\n"
                f"       Stop that program, or set another HTTP_PORT in .env.")
    if WIN and code in (errno.EACCES, 10013):
        rng = win_reserved(port)
        if rng:
            return (f"port {port} is reserved by Windows (excluded range {rng[0]}-{rng[1]}; "
                    f"WinNAT / Hyper-V take these at boot).\n"
                    f"       Reserve it for the suite from an admin command prompt:\n"
                    f"         net stop winnat\n"
                    f"         netsh int ipv4 add excludedportrange protocol=tcp startport={port} numberofports=1 store=persistent\n"
                    f"         net start winnat\n"
                    f"       or set another HTTP_PORT in .env.")
    return f"cannot bind {host}:{port}: {exc}"


# ── commands ─────────────────────────────────────────────────────────────

def open_browser(url: str) -> None:
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return  # headless: never let webbrowser pick a text browser in this terminal
    try:
        webbrowser.open(url)
    except Exception:
        pass


def wait_up(base: str, proc: subprocess.Popen, timeout: float = 60) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            return False
        if http_up(base):
            return True
        time.sleep(0.5)
    return False


def cmd_start(args) -> int:
    if sys.version_info < MIN_PY:
        return die("Python %d.%d or newer is required" % MIN_PY)
    ensure_env()
    host, port = bind_addr()
    base = f"http://{browse_host(host)}:{port}"
    console = base + "/console"

    pid, pport = read_pid()
    if pid and alive(pid) and pport == port and http_up(base):
        say(f"already running (PID {pid}) -> {console}")
        if not args.no_browser:
            open_browser(console)
        return 0
    PIDFILE.unlink(missing_ok=True)

    problem = port_problem(host, port)
    if problem:
        return die(problem)

    rc = ensure_venv()
    if rc:
        return rc
    warn_optional_capabilities()

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    say(f"starting NESS Suite on {host}:{port} ...")

    if args.background:
        env["PYTHONIOENCODING"] = "utf-8"
        log = open(LOGFILE, "ab")
        kw = {"creationflags": 0x00000008 | 0x00000200 | NOWIN} if WIN else {"start_new_session": True}
        proc = subprocess.Popen([str(VPY), str(ROOT / "app.py")], cwd=str(ROOT), env=env,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **kw)
        log.close()
        PIDFILE.write_text(f"{proc.pid} {port}\n")
        if not wait_up(base, proc):
            PIDFILE.unlink(missing_ok=True)
            return die(f"the suite did not come up; see {LOGFILE.name}")
        say(f"running in the background (PID {proc.pid}) -> {console}")
        say(f"log: {LOGFILE.name} . stop with stop.bat / ./stop.sh")
        if not args.no_browser:
            open_browser(console)
        return 0

    proc = subprocess.Popen([str(VPY), str(ROOT / "app.py")], cwd=str(ROOT), env=env)
    PIDFILE.write_text(f"{proc.pid} {port}\n")

    def _announce():
        if wait_up(base, proc):
            say(f"ready -> {console}   (Ctrl+C or stop.bat / ./stop.sh to stop)")
            if not args.no_browser:
                open_browser(console)

    threading.Thread(target=_announce, daemon=True).start()
    try:
        rc = proc.wait()
    except KeyboardInterrupt:
        try:
            rc = proc.wait(timeout=10)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            proc.kill()
            rc = proc.wait()
        say("stopped")
        PIDFILE.unlink(missing_ok=True)
        return 0
    if not PIDFILE.exists():  # stop script removed it before stopping us
        say("stopped")
        return 0
    PIDFILE.unlink(missing_ok=True)
    return rc


def cmd_stop(_args) -> int:
    pid, _port = read_pid()
    if not pid or not alive(pid):
        PIDFILE.unlink(missing_ok=True)
        say("not running")
        return 0
    PIDFILE.unlink(missing_ok=True)
    if WIN:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=NOWIN)
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    end = time.time() + 10
    while alive(pid) and time.time() < end:
        time.sleep(0.25)
    if alive(pid) and not WIN:
        os.kill(pid, signal.SIGKILL)
        time.sleep(0.5)
    if alive(pid):
        return die(f"PID {pid} is still running")
    say(f"stopped (PID {pid})")
    return 0


def cmd_status(_args) -> int:
    host, port = bind_addr()
    base = f"http://{browse_host(host)}:{port}"
    pid, pport = read_pid()
    if pid and alive(pid):
        state = "answering" if http_up(f"http://{browse_host(host)}:{pport}") else "starting"
        say(f"running (PID {pid}, port {pport}, {state}) -> {base}/console")
        return 0
    say(f"not running (would start on {host}:{port})")
    return 3


def main() -> int:
    ap = argparse.ArgumentParser(prog="launch.py", description="NESS Suite start / stop / status")
    sub = ap.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("start", help="start the suite (foreground unless --background)")
    st.add_argument("--background", action="store_true", help="run detached, log to ness-suite.log")
    st.add_argument("--no-browser", action="store_true", help="do not open the console in a browser")
    sub.add_parser("stop", help="stop a suite started by start.bat / start.sh")
    sub.add_parser("status", help="show whether the suite is running")
    args = ap.parse_args()
    return {"start": cmd_start, "stop": cmd_stop, "status": cmd_status}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
