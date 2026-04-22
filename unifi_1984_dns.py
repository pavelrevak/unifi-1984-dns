#!/usr/bin/env python3
"""Update 1984hosting DNS records based on WAN IP from UniFi controller.

Reads WAN IP from UniFi, compares with cached value, updates DNS only on change.
Runs as a long-lived daemon, checking at the interval set in DNS config.

UniFi config (~/.config/unifi/config.json):
{
    "host": "unifi.example.com",
    "api_key": "your-api-key",
    "site": "Lubotice"
}

1984 config (~/.config/1984/config.json):
{
    "interval_minutes": 10,
    "accounts": [
        {
            "api_key": "your-1984-api-key",
            "domains": ["example.sk", "other.sk"]
        }
    ]
}
"""

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import time

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

UNIFI_CONFIG = os.path.expanduser("~/.config/unifi/config.json")
DNS_CONFIG = os.path.expanduser("~/.config/1984/config.json")
CACHE_FILE = os.path.expanduser("~/.cache/unifi_1984_dns/last_ip")
REQUEST_TIMEOUT = 10
API_1984_URL = "https://api.1984.is/1.0/freedns/"

log = logging.getLogger("unifi-1984-dns")

# Last known good Retry-After value from server, used as base for backoff
_last_retry_after: int = 1


def load_config(path):
    with open(path) as f:
        return json.load(f)


def get_wan_ip(unifi_cfg):
    session = requests.Session()
    session.verify = False
    session.headers["X-API-KEY"] = unifi_cfg["api_key"]
    base = f"https://{unifi_cfg['host']}"

    resp = session.get(
        f"{base}/proxy/network/api/self/sites",
        timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    site_ref = unifi_cfg.get("site", "default")
    site_name = site_ref
    for s in resp.json().get("data", []):
        if s.get("name") == site_ref or s.get("desc") == site_ref:
            site_name = s["name"]
            break

    resp = session.get(
        f"{base}/proxy/network/api/s/{site_name}/stat/health",
        timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    for subsystem in resp.json().get("data", []):
        if subsystem.get("subsystem") == "wan":
            ip = subsystem.get("wan_ip")
            if ip:
                return ip

    raise RuntimeError("WAN IP not found in UniFi health stats")


def read_cached_ip():
    try:
        with open(CACHE_FILE) as f:
            return f.read().strip()
    except FileNotFoundError:
        return None


def write_cached_ip(ip):
    os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
    with open(CACHE_FILE, "w") as f:
        f.write(ip)


def update_domain(api_key, domain, retries=3):
    global _last_retry_after
    for attempt in range(retries):
        resp = requests.get(
            API_1984_URL,
            params={"apikey": api_key, "domain": domain, "ip": ""},
            timeout=REQUEST_TIMEOUT)
        if resp.status_code == 429:
            raw = resp.headers.get("Retry-After")
            if raw is not None:
                wait = int(raw)
                _last_retry_after = wait
                log.warning(
                    "Rate limited on %s (attempt %d/%d): "
                    "server Retry-After=%ds, waiting...",
                    domain, attempt + 1, retries, wait)
            else:
                wait = _last_retry_after * (2 ** attempt)
                log.warning(
                    "Rate limited on %s (attempt %d/%d): "
                    "no Retry-After header, using backoff=%ds "
                    "(base=%ds from last known server value)",
                    domain, attempt + 1, retries, wait, _last_retry_after)
            time.sleep(wait)
            continue
        if not resp.ok:
            raise requests.HTTPError(
                f"HTTP {resp.status_code} for domain {domain}",
                response=resp)
        return resp.text.strip()
    raise RuntimeError(f"Failed to update {domain} after {retries} retries")


def run_once(unifi_cfg, dns_cfg, force=False, dry_run=False):
    """Single check-and-update cycle. Returns True if DNS was updated."""
    try:
        current_ip = get_wan_ip(unifi_cfg)
    except Exception as e:
        log.error("Failed to get WAN IP: %s", e)
        return False

    cached_ip = read_cached_ip()

    if current_ip == cached_ip and not force:
        log.debug("IP unchanged (%s)", current_ip)
        return False

    if cached_ip:
        log.info("IP changed: %s -> %s", cached_ip, current_ip)
    else:
        log.info("WAN IP: %s (no cache)", current_ip)

    accounts = dns_cfg.get("accounts", [])
    failed = []
    for account in accounts:
        api_key = account.get("api_key")
        if not api_key:
            log.error("Account missing api_key, skipping")
            continue
        for domain in account.get("domains", []):
            if dry_run:
                log.info("[dry-run] Would update %s -> %s", domain, current_ip)
                continue
            try:
                result = update_domain(api_key, domain)
                log.info("Updated %s -> %s: %s", domain, current_ip, result)
            except requests.HTTPError as e:
                log.error("Failed to update %s: %s", domain, e.args[0])
                failed.append(domain)
            except Exception as e:
                log.error("Failed to update %s: %s", domain, e)
                failed.append(domain)

    if not dry_run and not failed:
        write_cached_ip(current_ip)

    return not failed


HAVE_SYSTEMD = bool(shutil.which("systemctl"))

SYSTEMD_DIR = os.path.expanduser("~/.config/systemd/user")
SYSTEMD_SERVICE = "unifi-1984-dns.service"

SERVICE_TEMPLATE = """\
[Unit]
Description=UniFi 1984 DNS updater
After=network.target

[Service]
ExecStart={exec_path}
Restart=on-failure
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
"""


def _ensure_config(config_path, example_path):
    if os.path.exists(config_path):
        return
    os.makedirs(os.path.dirname(config_path), exist_ok=True)
    if os.path.exists(example_path):
        shutil.copy(example_path, config_path)
        os.chmod(config_path, 0o600)
        log.info("Created %s (from example, fill in credentials)", config_path)
    else:
        log.warning("No example found for %s, create it manually", config_path)


def cmd_install(exec_path):
    pkg_dir = os.path.dirname(os.path.abspath(__file__))
    _ensure_config(
        UNIFI_CONFIG,
        os.path.join(pkg_dir, "unifi-config.example.json"))
    _ensure_config(
        DNS_CONFIG,
        os.path.join(pkg_dir, "1984-config.example.json"))

    os.makedirs(SYSTEMD_DIR, exist_ok=True)
    service_path = os.path.join(SYSTEMD_DIR, SYSTEMD_SERVICE)

    new_content = SERVICE_TEMPLATE.format(exec_path=exec_path)
    existing = None
    if os.path.exists(service_path):
        with open(service_path) as f:
            existing = f.read()

    if new_content == existing:
        log.info("Service file unchanged: %s", service_path)
    else:
        with open(service_path, "w") as f:
            f.write(new_content)
        log.info("%s %s", "Updated" if existing else "Written", service_path)

    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    log.info("Service installed (not started)")

    svc = SYSTEMD_SERVICE
    print(f"""
Before starting, fill in your credentials:
  {UNIFI_CONFIG}
  {DNS_CONFIG}

Then:
  systemctl --user enable --now {svc}   # enable and start
  systemctl --user start {svc}          # start
  systemctl --user stop {svc}           # stop
  systemctl --user status {svc}         # status
  journalctl --user -u {svc} -f         # logs
""")


def cmd_uninstall():
    subprocess.run(
        ["systemctl", "--user", "disable", "--now", SYSTEMD_SERVICE],
        check=False)
    service_path = os.path.join(SYSTEMD_DIR, SYSTEMD_SERVICE)
    if os.path.exists(service_path):
        os.remove(service_path)
        log.info("Removed %s", service_path)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    log.info("Service removed")


def main():
    parser = argparse.ArgumentParser(
        description="Update 1984hosting DNS based on UniFi WAN IP")
    parser.add_argument(
        "--unifi-config", default=UNIFI_CONFIG,
        metavar="PATH", help="UniFi config (default: %(default)s)")
    parser.add_argument(
        "--dns-config", default=DNS_CONFIG,
        metavar="PATH", help="1984 DNS config (default: %(default)s)")
    parser.add_argument(
        "--force", action="store_true",
        help="Update DNS even if IP has not changed")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Show what would be done without calling 1984 API")
    parser.add_argument(
        "--once", action="store_true",
        help="Run a single check and exit (default: run as daemon)")
    if HAVE_SYSTEMD:
        parser.add_argument(
            "--install", action="store_true",
            help="Install and enable systemd user service")
        parser.add_argument(
            "--uninstall", action="store_true",
            help="Stop, disable and remove systemd user service")
        parser.add_argument(
            "--exec", dest="exec_path", default=None, metavar="PATH",
            help="Executable path for --install (default: auto-detect)")
    args = parser.parse_args()

    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        level=logging.INFO)

    if HAVE_SYSTEMD:
        if getattr(args, "install", False):
            exec_path = (getattr(args, "exec_path", None)
                         or shutil.which("unifi-1984-dns")
                         or os.path.abspath(sys.argv[0]))
            cmd_install(exec_path)
            return
        if getattr(args, "uninstall", False):
            cmd_uninstall()
            return

    try:
        unifi_cfg = load_config(args.unifi_config)
        dns_cfg = load_config(args.dns_config)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        log.error("Config error: %s", e)
        sys.exit(1)

    if not dns_cfg.get("accounts"):
        log.error("No accounts configured in DNS config")
        sys.exit(1)

    interval = dns_cfg.get("interval_minutes", 10) * 60

    if args.once:
        ok = run_once(unifi_cfg, dns_cfg, args.force, args.dry_run)
        sys.exit(0 if ok else 1)

    log.info("Starting daemon, interval: %ds", interval)
    try:
        while True:
            run_once(unifi_cfg, dns_cfg, args.force, args.dry_run)
            time.sleep(interval)
    except KeyboardInterrupt:
        log.info("Stopped")


if __name__ == "__main__":
    main()
