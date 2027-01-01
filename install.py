#!/usr/bin/env python3
"""Install the catalogue as a per-user LaunchAgent on macOS."""
import argparse
import ipaddress
import os
import plistlib
import re
import subprocess
import sys
import time
import urllib.request
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = Path.home() / "Library/Application Support/HomeLibrary"
LABEL = "local.homelibrary.web"


def output(*command):
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def detect_lan():
    """Address and prefix of the home network. A VPN may own the default route, so try en* ports too."""
    route = re.search(r"interface: (en\d+)", output("/sbin/route", "-n", "get", "default"))
    ports = ([route[1]] if route else []) + re.findall(r"\ben\d+\b", output("/sbin/ifconfig", "-l"))
    for port in dict.fromkeys(ports):
        address = output("/usr/sbin/ipconfig", "getifaddr", port)
        mask = output("/usr/sbin/ipconfig", "getoption", port, "subnet_mask")
        if address and mask:
            return f"{address}/{ipaddress.IPv4Network('0.0.0.0/' + mask).prefixlen}"
    return ""


def env_hosts(path):
    """Names from LIBRARY_HOSTS in .env. They are private, so they stay out of the repository and the docs."""
    if not path.exists():
        return []
    for line in path.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "LIBRARY_HOSTS":
            return [h.strip() for h in value.strip().strip("\"'").split(",") if h.strip()]
    return []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lan", help="private IPv4 address with prefix, e.g. 192.168.0.10/24 (default: detected)")
    parser.add_argument("--host", action="append", default=[], help="host name, e.g. my-mac.local (repeatable; default: detected, plus LIBRARY_HOSTS from .env)")
    parser.add_argument("--port", type=int, default=3001)
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("Run this on the Mac")
    if sys.version_info < (3, 10):
        parser.error("Python 3.10 or newer is required")
    args.lan = args.lan or detect_lan()
    if not args.lan:
        parser.error("Could not detect the home network. Pass --lan")
    if not args.host:
        name = output("/usr/sbin/scutil", "--get", "LocalHostName")
        args.host = list(dict.fromkeys([*([f"{name}.local"] if name else []), *env_hosts(ROOT / ".env")]))
    print("Network:", args.lan, "Names:", ", ".join(args.host) or "none")
    if "/" not in args.lan:
        parser.error("Add the network prefix, for example /24")
    if not 1024 <= args.port <= 65535:
        parser.error("Choose a port from 1024 to 65535")
    try:
        lan = ipaddress.IPv4Interface(args.lan)
    except ValueError as error:
        parser.error(str(error))
    if not lan.network.is_private or not 8 <= lan.network.prefixlen <= 30:
        parser.error("Use a private home subnet")
    os.umask(0o077)
    STATE.mkdir(parents=True, exist_ok=True)
    python = STATE / "venv/bin/python"
    if not python.exists():
        venv.create(STATE / "venv", with_pip=True, symlinks=True)
    subprocess.run([str(python), "-m", "pip", "install", "-q", "-r", str(ROOT / "requirements.txt")], check=True)
    plist = Path.home() / f"Library/LaunchAgents/{LABEL}.plist"
    plist.parent.mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    previous = plist.read_bytes() if plist.exists() else None

    def start(content):
        subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], stderr=subprocess.DEVNULL, check=False)
        time.sleep(1)  # bootout returns before the old listener closes
        plist.write_bytes(content)
        return subprocess.run(["launchctl", "bootstrap", domain, str(plist)], check=False).returncode == 0

    def ready():
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for _ in range(20):
            try:
                with direct.open(f"http://{lan.ip}:{args.port}/api/facets", timeout=2):
                    return True
            except OSError:
                time.sleep(0.5)
        return False

    content = plistlib.dumps(dict(
        Label=LABEL, ProgramArguments=[str(python), "-m", "library.app"], WorkingDirectory=str(ROOT),
        EnvironmentVariables=dict(LIBRARY_LAN_IP=str(lan.ip), LIBRARY_SUBNET=str(lan.network),
                                  LIBRARY_HOSTS=",".join(args.host), LIBRARY_PORT=str(args.port),
                                  LIBRARY_DATA=str(STATE / "data")),
        KeepAlive=True, RunAtLoad=True, Umask=0o077, StandardErrorPath=str(STATE / "web.log"),
        StandardOutPath=str(STATE / "web.log")))
    if not (start(content) and ready()):
        if previous:
            start(previous)
        sys.exit(f"The service did not start. See {STATE / 'web.log'}."
                 + (" The previous configuration was restored." if previous else ""))
    for host in [*args.host, str(lan.ip)]:
        print(f"Open http://{host}:{args.port}/")


if __name__ == "__main__":
    main()
