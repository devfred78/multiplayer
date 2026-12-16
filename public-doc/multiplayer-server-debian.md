# Installing and operating the `multiplayer` server on a Debian Linux server

This guide describes **every step, from installing Python to commissioning the
service**, required to run the `multiplayer` game server directly on a Debian
server (outside of any Docker container).

> This guide is the equivalent of the Synology guides
> (`docker-synology-dsm7.1.md` and `docker-synology-dsm7.2.md`) for a native
> installation.

---

## Overview

```text
Client (PC, laptop, another machine on the network)
        │  TCP 65432 — encrypted (TLS) or plaintext
        ▼
Server IP : 65432  ── firewall ──▶  GameServer (Python)
                                         │
                     /var/lib/multiplayer/data/server_data.db
```

The project is a Python library (`multiplayer`, version 3.3.0) that requires
**Python 3.10 or newer** and the `bcrypt` and `msgpack` dependencies. The
launch script provided by the repository is `scripts/run_server.py`; it
accepts the same options used in the Docker guides.

| Item | Recommended value | Note |
|---|---|---|
| Main TCP port | `65432` | Carries TLS when `--use-tls` is set, otherwise plaintext |
| Unencrypted TCP port | `65433` | `--unencrypted-port` option (not set by default outside Docker) |
| UDP discovery port | `65434` | Only when `--discoverable` is enabled |
| Persistent data | `/var/lib/multiplayer/data/server_data.db` | Outside the code directory |
| Certificates | `/etc/multiplayer/certs` | Read-only for the service account |
| Code directory | `/opt/multiplayer/app` | Repository clone |
| Virtual environment | `/opt/multiplayer/venv` | Isolates Python dependencies |
| systemd service | `multiplayer.service` | Automatic start and restart |

**Order of operations:** check Python → install system packages → create the
account and folders → install the project in a virtual environment → test
manually → create the systemd service → verify → (optional) TLS and
discovery → update.

---

## 1. Prerequisites

- A Debian 12 ("Bookworm") or newer server, with `root` access or an account
  with `sudo`.
- Internet access to download packages and Python dependencies.
- Python **3.10+** (Debian 12 ships Python 3.11, which is suitable).
- A `multiplayer` client on the network for the final test (§ 9).
- Optional: a TLS certificate and its private key (§ 11).

The server must listen on `0.0.0.0` (all IPv4 interfaces) to be reachable
from other machines. Restricting it to `127.0.0.1` would prevent any remote
connection.

---

## 2. Install Python and system tools

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git curl
```

Check the version:

```bash
python3 --version
```

It must be at least `3.10`. On Debian 11 ("Bullseye"), Python 3.9 is provided
by default: use a newer Python instead, for example with `uv`:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
uv python install 3.12
```

and replace `python3 -m venv` with `uv venv --python 3.12` below.

---

## 3. Create the service account and folders

Running under a dedicated account without a shell or administrator
privileges limits the impact of a potential vulnerability.

```bash
sudo useradd --system --home-dir /var/lib/multiplayer --shell /usr/sbin/nologin multiplayer
sudo mkdir -p /opt/multiplayer /var/lib/multiplayer/data /etc/multiplayer/certs
sudo chown -R multiplayer:multiplayer /var/lib/multiplayer
sudo chmod 750 /etc/multiplayer/certs
```

Rules to follow:

- the `data` folder must be **read/write accessible** to the `multiplayer`
  account;
- **never** put the private key in `data`: use `/etc/multiplayer/certs`
  instead;
- the certificates folder should remain readable only by administrators and
  the service account.

---

## 4. Install the project

### 4.1 Main method: from source (full CLI)

The repository contains `scripts/run_server.py`, which exposes all the
options used in this guide. Clone it into `/opt/multiplayer/app`:

```bash
sudo git clone https://github.com/devfred78/multiplayer.git /opt/multiplayer/app
sudo python3 -m venv /opt/multiplayer/venv
sudo /opt/multiplayer/venv/bin/pip install --upgrade pip
sudo /opt/multiplayer/venv/bin/pip install /opt/multiplayer/app
```

The last command installs the `multiplayer` package and its dependencies
(`bcrypt`, `msgpack`) into the virtual environment.

Check the available options:

```bash
sudo /opt/multiplayer/venv/bin/python /opt/multiplayer/app/scripts/run_server.py --help
```

### 4.2 Alternative: from PyPI, without cloning

The package is also published on PyPI:

```bash
sudo python3 -m venv /opt/multiplayer/venv
sudo /opt/multiplayer/venv/bin/pip install --upgrade pip
sudo /opt/multiplayer/venv/bin/pip install multiplayer
```

In this case `scripts/run_server.py` is not present. Create a file
`/opt/multiplayer/app/server.py` using the `GameServer` API:

```python
import asyncio
from pathlib import Path

from multiplayer import SaveFormat
from multiplayer.server import GameServer


async def main():
    server = GameServer(
        host="0.0.0.0",
        port=65432,
        unencrypted_port=65433,
        name="Debian Server",
        persistence_mode=SaveFormat.SQLITE,
        persistence_path=Path("/var/lib/multiplayer/data/server_data.db"),
        persistence_periodicity=60,
    )
    await server.start()
    print("Server started on 0.0.0.0:65432", flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        await server.stop()


if __name__ == "__main__":
    asyncio.run(main())
```

The rest of this guide assumes method 4.1; variant 4.2 is used in the same
way by simply changing the script path in the systemd service.

---

## 5. Open the ports in the firewall

With `ufw`:

```bash
sudo ufw allow 65432/tcp comment 'Multiplayer main'
sudo ufw allow 65433/tcp comment 'Multiplayer plaintext'
sudo ufw allow 65434/udp comment 'Multiplayer discovery'
sudo ufw status
```

Both TCP rules are needed for the default configuration; the UDP rule is
only used when multicast discovery is enabled (§ 12). If you do not use
`ufw`, apply the equivalents in your firewall (nftables, firewalld or an
upstream hardware firewall).

If the server is behind a router, also forward the chosen external port to
`SERVER_IP:65432`.

---

## 6. Test the server manually

Before creating the service, run the server in the foreground to spot any
errors:

```bash
sudo -u multiplayer /opt/multiplayer/venv/bin/python \
  /opt/multiplayer/app/scripts/run_server.py \
  --host 0.0.0.0 \
  --port 65432 \
  --unencrypted-port 65433 \
  --persistence-mode sqlite \
  --persistence-path /var/lib/multiplayer/data/server_data.db \
  --persistence-periodicity 60
```

The output should show:

```text
Server started on 0.0.0.0:65432
Connected clients: 0
```

`Ctrl+C` stops the server cleanly. If an error appears (permission denied,
port in use, missing module), fix it before continuing.

> Unlike the Docker image, the `run_server.py` script does **not** enable port
> `65433` by default: specify `--unencrypted-port 65433` explicitly if you
> want that unencrypted port.

---

## 7. Create the systemd service

Create `/etc/systemd/system/multiplayer.service`:

```ini
[Unit]
Description=Multiplayer game server
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=multiplayer
Group=multiplayer
WorkingDirectory=/opt/multiplayer/app
ExecStart=/opt/multiplayer/venv/bin/python /opt/multiplayer/app/scripts/run_server.py \
  --host 0.0.0.0 \
  --port 65432 \
  --unencrypted-port 65433 \
  --persistence-mode sqlite \
  --persistence-path /var/lib/multiplayer/data/server_data.db \
  --persistence-periodicity 60
Restart=always
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

Then enable the service:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now multiplayer.service
```

`enable --now` enables start-up at boot **and** starts the service
immediately.

---

## 8. Commissioning and verification

### 8.1 Service state

```bash
sudo systemctl status multiplayer.service --no-pager
```

The state should be `active (running)`.

### 8.2 Logs

```bash
sudo journalctl -u multiplayer.service -f
```

Expect the lines `Server started on 0.0.0.0:65432` and
`Connected clients: 0`. `Ctrl+C` exits the log follow without stopping the
service.

### 8.3 Listening port

```bash
sudo ss -tlnp | grep 65432
```

The port should be in the `LISTEN` state, with the Python process running as
`multiplayer`.

### 8.4 Client test

On a computer on the network, with the `multiplayer` package installed:

```python
from multiplayer.client import GameClient

# Replace 192.168.1.30 with the Debian server IP address.
client = GameClient(host="192.168.1.30", port=65432)  # use_tls=True if TLS is enabled
try:
    client.connect()
    print("Connected, revision:", client.server_revision)
    player = client.create_player("TestDebian")
    print("Player created:", player.name)
finally:
    client.disconnect()
```

The log should show `Connected clients: 1` while the client is connected.

### 8.5 Success criteria

The server is **commissioned** when:

- the systemd service is `active (running)` and enabled at boot;
- the logs report listening on `0.0.0.0:65432` without errors;
- a network client connects and creates a player;
- `/var/lib/multiplayer/data/server_data.db` exists on the server.

---

## 9. Data persistence

The configuration uses a **SQLite** database at
`/var/lib/multiplayer/data/server_data.db`, outside the code directory: a
repository update therefore never erases any data.

Two save mechanisms exist:

- on a **clean** server shutdown (`Ctrl+C` during the manual test);
- periodically with `--persistence-periodicity N` (N seconds between saves).

`systemctl stop` sends a `SIGTERM` signal that the script does not intercept:
the "on shutdown" save is therefore not guaranteed. The
`--persistence-periodicity 60` setting in the service guarantees a save at
least once a minute.

To verify:

1. connect a client and create a player;
2. `sudo systemctl restart multiplayer.service`;
3. reconnect the client: the player should still be present.

---

## 10. (Optional) Enable TLS

### 10.1 Prepare the certificates

The server loads the certificate with `ssl.SSLContext.load_cert_chain()`: the
file must contain **the domain certificate followed by its intermediate
chain**. Create `fullchain.pem` in `/etc/multiplayer/certs`:

```bash
cd /etc/multiplayer/certs
sudo sh -c 'cat cert.pem chain.pem > fullchain.pem'
sudo chown root:multiplayer fullchain.pem privkey.pem
sudo chmod 640 fullchain.pem privkey.pem
```

The order is mandatory: domain certificate first, intermediates after.
Never mix RSA and ECC material.

### 10.2 Modify the service

Add these options to the `ExecStart` line of the systemd file:

```text
--use-tls --tls-cert-path /etc/multiplayer/certs/fullchain.pem --tls-key-path /etc/multiplayer/certs/privkey.pem
```

then:

```bash
sudo systemctl daemon-reload
sudo systemctl restart multiplayer.service
```

TCP port `65432` now carries TLS; port `65433` remains unencrypted. On the
client side, use `use_tls=True` and a host name matching the certificate. The
`--tls-domain` option (`localhost` by default) can be adjusted if needed.

The `--tls-self-signed` option exists for isolated tests, but it requires the
`cryptography` package and produces a certificate clients do not trust: it
is not recommended for production.

---

## 11. (Optional) Enable multicast discovery

Discovery is disabled by default. To enable it:

1. add `--discoverable` to the `ExecStart` line;
2. keep the UDP `65434` firewall rule (§ 5);
3. reload and restart the service.

The default group is `239.255.0.1` and the UDP port is `65434`; they can be
changed with `--multicast-group` and `--multicast-port`. On a network with
several interfaces or filtering Wi-Fi, discovery may remain ineffective:
configure the server IP address directly on the clients instead.

---

## 12. Update the server

1. Stop the service:

   ```bash
   sudo systemctl stop multiplayer.service
   ```

2. Fetch the code and reinstall the package in the same virtual environment:

   ```bash
   sudo git -C /opt/multiplayer/app pull
   sudo /opt/multiplayer/venv/bin/pip install -U /opt/multiplayer/app
   ```

   With the PyPI variant (§ 4.2), use
   `sudo /opt/multiplayer/venv/bin/pip install -U multiplayer`.

3. Restart and check:

   ```bash
   sudo systemctl start multiplayer.service
   sudo journalctl -u multiplayer.service -f
   ```

Data is preserved because it lives in `/var/lib/multiplayer/data`, outside
the repository.

---

## 13. Change the configuration

Edit `/etc/systemd/system/multiplayer.service` (ports, arguments, TLS or
discovery options), then apply:

```bash
sudo systemctl daemon-reload
sudo systemctl restart multiplayer.service
```

For a data path change, update `--persistence-path` and make sure the
`multiplayer` account can write to the new folder.

---

## 14. Diagnosis and troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| `python3 --version` < 3.10 | Debian 11 or older | Install Python 3.10+ (for example with `uv python install 3.12`) |
| `ModuleNotFoundError: bcrypt` / `msgpack` | Dependencies not installed | Re-run `pip install /opt/multiplayer/app` in the correct venv |
| `Permission denied` on `server_data.db` | Wrong `data` folder ownership | `chown -R multiplayer:multiplayer /var/lib/multiplayer` |
| `Address already in use` | Another service uses the port | Change the port or stop the conflicting service (`ss -tlnp`) |
| Service in `failed` state | Error in `ExecStart` or wrong path | Check `journalctl -u multiplayer.service -xe` |
| Connection refused from a client | Firewall, stopped service or wrong IP | Check `ufw status`, `systemctl status` and the address used |
| `Server started on 127.0.0.1:65432` | Misconfigured `--host` | Use `--host 0.0.0.0` |
| TLS error at startup | Missing chain or unreadable key | Check `fullchain.pem` and the key's `640` permissions |
| Data lost after an update | Wrong `--persistence-path` | Check the path and the `data` folder permissions |
| Multicast discovery ineffective | UDP firewall or filtering network | Allow `65434/udp`, check `--discoverable` |
| Server stops after a reboot | Service not enabled | `sudo systemctl enable multiplayer.service` |

Useful commands:

```bash
sudo systemctl status multiplayer.service
sudo systemctl restart multiplayer.service
sudo journalctl -u multiplayer.service -f
sudo ss -tlnp | grep 654
sudo ufw status
```

---

## 15. Commissioning checklist

- [ ] Python 3.10+ installed and verified.
- [ ] System packages and Python dependencies installed in a venv.
- [ ] `multiplayer` account and `data` / `certs` folders created with correct permissions.
- [ ] TCP ports `65432` and `65433` open; UDP `65434` if discovery is used.
- [ ] Server tested manually without errors.
- [ ] systemd service created, enabled and `active (running)`.
- [ ] `--persistence-periodicity 60` configured.
- [ ] TLS configured if needed (`fullchain.pem` + key).
- [ ] Logs error-free, listening confirmed on `0.0.0.0:65432`.
- [ ] Client test successful from the network.
- [ ] Persistence verified after a service restart.

---

## Appendix A — Main `run_server.py` arguments

| Option | Script default | Description |
|---|---|---|
| `--host` | `0.0.0.0` | Listening address; keep `0.0.0.0` |
| `--port` | `65432` | Main TCP port |
| `--unencrypted-port` | none | Additional unencrypted TCP port (e.g. `65433`) |
| `--use-tls` / `--no-use-tls` | disabled | Enables TLS 1.3 on the main port |
| `--tls-cert-path` | — | Certificate (full chain) |
| `--tls-key-path` | — | Private key |
| `--tls-domain` | `localhost` | Domain announced / used for the certificate |
| `--password` | — | Server password |
| `--name` | empty | Human-readable server name in the logs |
| `--discoverable` / `--no-discoverable` | disabled | Enables multicast discovery |
| `--multicast-group` | `239.255.0.1` | Multicast group |
| `--multicast-port` | `65434` | UDP discovery port |
| `--persistence-mode` | none | `json` or `sqlite` (must be specified explicitly) |
| `--persistence-path` | — | Save file |
| `--persistence-periodicity` | `0` | Seconds between saves; recommended: `60` |
| `--garbage-collection-periodicity` | `900` | Seconds between cleanups of inactive players |
| `--instance-id` | generated once | Permanent identifier (UUID) of the server, stored in the save file: persistence must be enabled for it to be kept from one start to the next |

---

## Appendix B — Command summary

```bash
# Installation
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git curl
sudo useradd --system --home-dir /var/lib/multiplayer --shell /usr/sbin/nologin multiplayer
sudo mkdir -p /opt/multiplayer /var/lib/multiplayer/data /etc/multiplayer/certs
sudo chown -R multiplayer:multiplayer /var/lib/multiplayer
sudo git clone https://github.com/devfred78/multiplayer.git /opt/multiplayer/app
sudo python3 -m venv /opt/multiplayer/venv
sudo /opt/multiplayer/venv/bin/pip install -U pip
sudo /opt/multiplayer/venv/bin/pip install /opt/multiplayer/app

# Firewall
sudo ufw allow 65432/tcp
sudo ufw allow 65433/tcp
sudo ufw allow 65434/udp

# Service
sudo systemctl daemon-reload
sudo systemctl enable --now multiplayer.service
sudo systemctl status multiplayer.service --no-pager
sudo journalctl -u multiplayer.service -f
```
