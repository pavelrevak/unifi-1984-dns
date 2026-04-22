# unifi-1984-dns

Python daemon that reads the WAN IP from a UniFi controller and updates [1984hosting](https://www.1984hosting.com/) FreeDNS records whenever the IP changes.

## How it works

1. Queries the UniFi Network API for the WAN IP of the configured site
2. Compares with the cached IP (`~/.cache/unifi_1984_dns/last_ip`)
3. If the IP changed (or `--force` is used), calls the 1984hosting FreeDNS API for each configured domain
4. Caches the new IP on success
5. Sleeps for `interval_minutes` and repeats

## Requirements

- Python 3.9+
- `requests` library
- UniFi controller with API key access
- 1984hosting account with FreeDNS domains

## Installation

```bash
pip install -e .
unifi-1984-dns --install
```

The `--install` command:
- Creates config files from examples if they don't exist
- Writes `~/.config/systemd/user/unifi-1984-dns.service`
- Runs `systemctl --user daemon-reload`

## Configuration

### UniFi (`~/.config/unifi/config.json`)

```json
{
    "host": "unifi.example.com",
    "api_key": "your-api-key-here",
    "site": "Lubotice"
}
```

`site` can be the site name or description. Defaults to `"default"`.

### 1984hosting (`~/.config/1984/config.json`)

```json
{
    "interval_minutes": 10,
    "accounts": [
        {
            "api_key": "your-1984hosting-api-key",
            "domains": [
                "my-domain.net",
                "another-domain.com"
            ]
        }
    ]
}
```

Multiple accounts are supported (one `api_key` + `domains` object per account).

## Usage

```bash
# Install systemd service
unifi-1984-dns --install

# Start and enable
systemctl --user enable --now unifi-1984-dns.service

# Status / logs
systemctl --user status unifi-1984-dns.service
journalctl --user -u unifi-1984-dns.service -f

# Single check and exit
unifi-1984-dns --once

# Single check, show what would happen, no API calls
unifi-1984-dns --once --dry-run

# Force update even if IP has not changed
unifi-1984-dns --once --force

# Remove the service
unifi-1984-dns --uninstall
```

## File locations

| File | Purpose |
|------|---------|
| `~/.config/unifi/config.json` | UniFi API credentials and site |
| `~/.config/1984/config.json` | 1984hosting API keys, domains, interval |
| `~/.cache/unifi_1984_dns/last_ip` | Cached last known WAN IP |
| `~/.config/systemd/user/unifi-1984-dns.service` | systemd user service unit |

## License

MIT
