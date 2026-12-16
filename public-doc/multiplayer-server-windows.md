# Installing and operating the `multiplayer` server on a Windows server

This guide describes **every step, from installing Python to commissioning the
service**, required to run the `multiplayer` game server directly on a Windows
server (outside of any Docker container).

> This guide is the equivalent of the Synology guides
> (`docker-synology-dsm7.1.md` and `docker-synology-dsm7.2.md`) and the Debian
> guide (`multiplayer-server-debian.md`) for a native installation.

---

## Overview

```text
Client (PC, laptop, another machine on the network)
        │  TCP 65432 — encrypted (TLS) or plaintext
        ▼
Server IP : 65432  ── Windows Firewall ──▶  GameServer (Python)
                                                  │
                         C:\multiplayer\data\server_data.db
```

The project is a Python library (`multiplayer`, version 3.3.0) that requires
**Python 3.10 or newer** and the `bcrypt` and `msgpack` dependencies. The
launch script provided by the repository is `scripts\run_server.py`; it
accepts the same options used in the Docker and Debian guides.

| Item | Recommended value | Note |
|---|---|---|
| Main TCP port | `65432` | Carries TLS when `--use-tls` is set, otherwise plaintext |
| Unencrypted TCP port | `65433` | `--unencrypted-port` option (not set by default outside Docker) |
| UDP discovery port | `65434` | Only when `--discoverable` is enabled |
| Persistent data | `C:\multiplayer\data\server_data.db` | Outside the code directory |
| Certificates | `C:\multiplayer\certs` | Read-only for the service account |
| Code directory | `C:\multiplayer\app` | Repository clone |
| Virtual environment | `C:\multiplayer\venv` | Isolates Python dependencies |
| Logs | `C:\multiplayer\logs` | Service standard output and errors |
| Windows service | `MultiplayerServer` | Automatic start and restart |

**Order of operations:** install Python → create folders → install the
project in a virtual environment → test manually → open the firewall → create
the Windows service → verify → (optional) TLS and discovery → update.

---

## 1. Prerequisites

- Windows 10/11 or Windows Server 2019/2022, with an administrator account
  for the firewall and service creation.
- Python **3.10+** installed from https://www.python.org/downloads/ (check
  **Add python.exe to PATH** during installation).
- Internet access to download Python dependencies.
- `Git for Windows` if you use the cloning method (§ 4.1).
- NSSM (*Non-Sucking Service Manager*) to run the server as a Windows service
  (§ 7). Alternative: Task Scheduler.
- A `multiplayer` client on the network for the final test (§ 8).
- Optional: a TLS certificate and its private key (§ 10).

The server must listen on `0.0.0.0` (all IPv4 interfaces). Restricting it to
`127.0.0.1` would prevent any connection from another machine.

---

## 2. Install and verify Python

Download Python 3.12 (or any 3.10+ version) from python.org and run the
installer, checking **Add python.exe to PATH**.

Verify in PowerShell:

```powershell
python --version
py --version
```

Both commands should return a version of at least 3.10. If `python` is not
recognised, use the `py` launcher instead (for example `py -3.12`).

---

## 3. Create the folders

From PowerShell:

```powershell
New-Item -ItemType Directory -Force -Path C:\multiplayer\app
New-Item -ItemType Directory -Force -Path C:\multiplayer\data
New-Item -ItemType Directory -Force -Path C:\multiplayer\certs
New-Item -ItemType Directory -Force -Path C:\multiplayer\logs
```

Rules to follow:

- the `data` folder must remain **read/write accessible** to the account
  running the service;
- **never** put the private key in `data`: use `C:\multiplayer\certs` instead;
- if the service runs as `LocalSystem`, it can read these folders; if you use
  a dedicated account, grant it the necessary permissions.

---

## 4. Install the project

### 4.1 Main method: from source (full CLI)

The repository contains `scripts\run_server.py`, which exposes all the
options used in this guide.

```powershell
git clone https://github.com/devfred78/multiplayer.git C:\multiplayer\app
py -3.12 -m venv C:\multiplayer\venv
& C:\multiplayer\venv\Scripts\python.exe -m pip install --upgrade pip
& C:\multiplayer\venv\Scripts\python.exe -m pip install C:\multiplayer\app
```

The last command installs the `multiplayer` package and its dependencies
(`bcrypt`, `msgpack`) into the virtual environment.

To activate the virtual environment in the current session (optional):

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
C:\multiplayer\venv\Scripts\Activate.ps1
```

Check the available options:

```powershell
& C:\multiplayer\venv\Scripts\python.exe C:\multiplayer\app\scripts\run_server.py --help
```

### 4.2 Alternative: from PyPI, without Git

```powershell
py -3.12 -m venv C:\multiplayer\venv
& C:\multiplayer\venv\Scripts\python.exe -m pip install --upgrade pip
& C:\multiplayer\venv\Scripts\python.exe -m pip install multiplayer
```

In this case `scripts\run_server.py` is not present. Create
`C:\multiplayer\app\server.py` using the `GameServer` API:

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
        name="Windows Server",
        persistence_mode=SaveFormat.SQLITE,
        persistence_path=Path(r"C:\multiplayer\data\server_data.db"),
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
way by changing the script path in the service.

---

## 5. Open the ports in the Windows Firewall

From an **administrator** PowerShell:

```powershell
New-NetFirewallRule -DisplayName "Multiplayer 65432 TCP" -Direction Inbound -Protocol TCP -LocalPort 65432 -Action Allow
New-NetFirewallRule -DisplayName "Multiplayer 65433 TCP" -Direction Inbound -Protocol TCP -LocalPort 65433 -Action Allow
New-NetFirewallRule -DisplayName "Multiplayer 65434 UDP" -Direction Inbound -Protocol UDP -LocalPort 65434 -Action Allow
```

Verification:

```powershell
Get-NetFirewallRule -DisplayName "Multiplayer*" | Select-Object DisplayName,Enabled,Direction,Action
```

Graphical equivalent: **Windows Defender Firewall** > **Inbound Rules** >
**New Rule** > **Port**, then specify `65432` (TCP), `65433` (TCP) and
`65434` (UDP).

The UDP rule is only needed when multicast discovery is enabled (§ 11). If
the server is behind a router, also forward the chosen external port to
`SERVER_IP:65432`.

---

## 6. Test the server manually

Before creating the service:

```powershell
& C:\multiplayer\venv\Scripts\python.exe C:\multiplayer\app\scripts\run_server.py `
  --host 0.0.0.0 `
  --port 65432 `
  --unencrypted-port 65433 `
  --persistence-mode sqlite `
  --persistence-path C:\multiplayer\data\server_data.db `
  --persistence-periodicity 60
```

The output should show:

```text
Server started on 0.0.0.0:65432
Connected clients: 0
```

`Ctrl+C` stops the server cleanly. Fix any error (missing module, port in
use, invalid path) before continuing.

> As on Debian and unlike the Docker image, the `run_server.py` script does
> **not** enable port `65433` by default: specify `--unencrypted-port 65433`
> explicitly to get it.

---

## 7. Create the Windows service with NSSM

NSSM (*Non-Sucking Service Manager*) runs any program as a Windows service,
with automatic restart and log capture. Download it from https://nssm.cc/ and
place `nssm.exe` in a folder on the `PATH`, for example `C:\Tools`.

### 7.1 Create the service

From an **administrator** PowerShell:

```powershell
nssm install MultiplayerServer
```

The GUI opens. Fill in:

| Field | Value |
|---|---|
| **Application Path** | `C:\multiplayer\venv\Scripts\python.exe` |
| **Startup directory** | `C:\multiplayer\app` |
| **Arguments** | (see below) |

Arguments to paste into the **Arguments** field (a single line):

```text
--host 0.0.0.0 --port 65432 --unencrypted-port 65433 --persistence-mode sqlite --persistence-path C:\multiplayer\data\server_data.db --persistence-periodicity 60
```

Click **Install service**.

### 7.2 Logs and automatic startup

Still as administrator:

```powershell
nssm set MultiplayerServer AppStdout C:\multiplayer\logs\stdout.log
nssm set MultiplayerServer AppStderr C:\multiplayer\logs\stderr.log
nssm set MultiplayerServer AppRotateFiles 1
nssm set MultiplayerServer AppRotateBytes 10485760
nssm set MultiplayerServer Start SERVICE_AUTO_START
nssm start MultiplayerServer
```

The `stdout.log` and `stderr.log` files contain the same information as
`docker logs` in the Synology guides.

### 7.3 Alternative: Task Scheduler

If NSSM is not available, create a task triggered at startup (trigger **At
startup**, action **Start a program**):

```powershell
$argument = '"C:\multiplayer\app\scripts\run_server.py" --host 0.0.0.0 --port 65432 --unencrypted-port 65433 --persistence-mode sqlite --persistence-path C:\multiplayer\data\server_data.db --persistence-periodicity 60'
$action = New-ScheduledTaskAction -Execute "C:\multiplayer\venv\Scripts\python.exe" -Argument $argument -WorkingDirectory "C:\multiplayer\app"
$trigger = New-ScheduledTaskTrigger -AtStartup
Register-ScheduledTask -TaskName "MultiplayerServer" -Action $action -Trigger $trigger -User "SYSTEM" -RunLevel Highest
Start-ScheduledTask -TaskName "MultiplayerServer"
```

This solution does not capture logs to a file: NSSM remains preferable for
operation.

---

## 8. Commissioning and verification

### 8.1 Service state

```powershell
Get-Service MultiplayerServer
```

The status should be `Running` and the start type `Automatic`.

### 8.2 Logs

```powershell
Get-Content C:\multiplayer\logs\stdout.log -Wait
Get-Content C:\multiplayer\logs\stderr.log -Tail 50
```

Expect `Server started on 0.0.0.0:65432` and `Connected clients: 0`. `Ctrl+C`
exits the log follow without stopping the service.

### 8.3 Listening port

```powershell
Get-NetTCPConnection -LocalPort 65432 -State Listen
Test-NetConnection -ComputerName 127.0.0.1 -Port 65432
```

`TcpTestSucceeded` should be `True`.

### 8.4 Client test

On a computer on the network, with the `multiplayer` package installed:

```python
from multiplayer.client import GameClient

# Replace 192.168.1.40 with the Windows server IP address.
client = GameClient(host="192.168.1.40", port=65432)  # use_tls=True if TLS is enabled
try:
    client.connect()
    print("Connected, revision:", client.server_revision)
    player = client.create_player("TestWindows")
    print("Player created:", player.name)
finally:
    client.disconnect()
```

The log should show `Connected clients: 1` while the client is connected.

### 8.5 Success criteria

The server is **commissioned** when:

- the `MultiplayerServer` service is `Running` with automatic startup;
- the logs report listening on `0.0.0.0:65432` without errors;
- a network client connects and creates a player;
- `C:\multiplayer\data\server_data.db` exists on the server.

---

## 9. Data persistence

The configuration uses a **SQLite** database at
`C:\multiplayer\data\server_data.db`, outside the code directory: a
repository update therefore never erases any data.

Two save mechanisms exist:

- on a **clean** server shutdown (`Ctrl+C` during the manual test);
- periodically with `--persistence-periodicity N` (N seconds between saves).

A stop via `Stop-Service` sends a signal that the script does not intercept:
the "on shutdown" save is therefore not guaranteed. The
`--persistence-periodicity 60` setting guarantees a save at least once a
minute.

To verify:

1. connect a client and create a player;
2. `Restart-Service MultiplayerServer`;
3. reconnect the client: the player should still be present.

---

## 10. (Optional) Enable TLS

### 10.1 Prepare the full chain

The server loads the certificate with `ssl.SSLContext.load_cert_chain()`: the
file must contain **the domain certificate followed by its intermediate
chain**. From PowerShell:

```powershell
Get-Content C:\multiplayer\certs\cert.pem, C:\multiplayer\certs\chain.pem |
  Set-Content C:\multiplayer\certs\fullchain.pem -Encoding ascii
```

The order is mandatory: domain certificate first, intermediates after. Never
mix RSA and ECC material. Put the private key (`privkey.pem`) in the same
folder.

### 10.2 Modify the service arguments

Replace the arguments with a line that includes the TLS options:

```text
--host 0.0.0.0 --port 65432 --unencrypted-port 65433 --persistence-mode sqlite --persistence-path C:\multiplayer\data\server_data.db --persistence-periodicity 60 --use-tls --tls-cert-path C:\multiplayer\certs\fullchain.pem --tls-key-path C:\multiplayer\certs\privkey.pem
```

then:

```powershell
nssm set MultiplayerServer AppParameters "--host 0.0.0.0 --port 65432 --unencrypted-port 65433 --persistence-mode sqlite --persistence-path C:\multiplayer\data\server_data.db --persistence-periodicity 60 --use-tls --tls-cert-path C:\multiplayer\certs\fullchain.pem --tls-key-path C:\multiplayer\certs\privkey.pem"
Restart-Service MultiplayerServer
```

TCP port `65432` now carries TLS; port `65433` remains unencrypted. On the
client side, use `use_tls=True` and a host name matching the certificate
(`--tls-domain` is `localhost` by default).

The `--tls-self-signed` option exists for isolated tests, but it requires the
`cryptography` package and produces a certificate clients do not trust: it
is not recommended for production.

---

## 11. (Optional) Enable multicast discovery

Discovery is disabled by default. To enable it:

1. add `--discoverable` to the service arguments;
2. keep the UDP `65434` firewall rule (§ 5);
3. restart the service.

The default group is `239.255.0.1` and the UDP port is `65434`; they can be
changed with `--multicast-group` and `--multicast-port`. On a network with
several adapters or filtering Wi-Fi, discovery may remain ineffective:
configure the server IP address directly on the clients instead.

---

## 12. Update the server

```powershell
Stop-Service MultiplayerServer
git -C C:\multiplayer\app pull
& C:\multiplayer\venv\Scripts\python.exe -m pip install -U C:\multiplayer\app
Start-Service MultiplayerServer
Get-Content C:\multiplayer\logs\stdout.log -Wait
```

With the PyPI variant (§ 4.2), use
`& C:\multiplayer\venv\Scripts\python.exe -m pip install -U multiplayer`.

Data is preserved because it lives in `C:\multiplayer\data`, outside the
repository.

---

## 13. Change the configuration

With NSSM, change the arguments and restart:

```powershell
nssm set MultiplayerServer AppParameters "<new arguments>"
Restart-Service MultiplayerServer
```

With Task Scheduler, edit the action of the `MultiplayerServer` task, then
restart it. For a data path change, update `--persistence-path` and check the
folder permissions.

---

## 14. Diagnosis and troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| `python` not recognised | Python missing from `PATH` | Reinstall with **Add python.exe to PATH** checked, or use `py` |
| Python version < 3.10 | Old installation | Install Python 3.10+ from python.org |
| `ModuleNotFoundError: bcrypt` / `msgpack` | Dependencies not installed | Re-run `pip install C:\multiplayer\app` in the correct venv |
| `Permission denied` on `server_data.db` | Insufficient service account rights | Grant the account write access to `C:\multiplayer\data` |
| `Address already in use` | Another program uses the port | Change the port or identify the process with `Get-NetTCPConnection` |
| Service will not start | Wrong path or arguments | Check `nssm get MultiplayerServer AppParameters` and `stderr.log` |
| Connection refused from a client | Firewall, stopped service or wrong IP | Check `Get-NetFirewallRule`, `Get-Service` and the address used |
| `Server started on 127.0.0.1:65432` | Misconfigured `--host` | Use `--host 0.0.0.0` |
| TLS error at startup | Missing chain or unreadable key | Check `fullchain.pem` and the key path |
| Data lost after an update | Wrong `--persistence-path` | Check the path and the `data` folder permissions |
| Multicast discovery ineffective | UDP firewall or filtering network | Allow `65434/udp`, check `--discoverable` |
| Server does not restart after reboot | Service set to manual start | `nssm set MultiplayerServer Start SERVICE_AUTO_START` |

Useful commands:

```powershell
Get-Service MultiplayerServer
Restart-Service MultiplayerServer
Get-Content C:\multiplayer\logs\stdout.log -Wait
Get-NetTCPConnection -LocalPort 65432 -State Listen
Get-NetFirewallRule -DisplayName "Multiplayer*"
```

---

## 15. Commissioning checklist

- [ ] Python 3.10+ installed and verified.
- [ ] `app`, `data`, `certs` and `logs` folders created.
- [ ] Python dependencies installed in a virtual environment.
- [ ] TCP ports `65432` and `65433` open; UDP `65434` if discovery is used.
- [ ] Server tested manually without errors.
- [ ] `MultiplayerServer` service installed, `Running` and set to automatic startup.
- [ ] `stdout.log` / `stderr.log` configured if NSSM is used.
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

## Appendix B — PowerShell command summary

```powershell
# Installation
py -3.12 -m venv C:\multiplayer\venv
& C:\multiplayer\venv\Scripts\python.exe -m pip install --upgrade pip
git clone https://github.com/devfred78/multiplayer.git C:\multiplayer\app
& C:\multiplayer\venv\Scripts\python.exe -m pip install C:\multiplayer\app

# Firewall (administrator PowerShell)
New-NetFirewallRule -DisplayName "Multiplayer 65432 TCP" -Direction Inbound -Protocol TCP -LocalPort 65432 -Action Allow
New-NetFirewallRule -DisplayName "Multiplayer 65433 TCP" -Direction Inbound -Protocol TCP -LocalPort 65433 -Action Allow
New-NetFirewallRule -DisplayName "Multiplayer 65434 UDP" -Direction Inbound -Protocol UDP -LocalPort 65434 -Action Allow

# NSSM service
nssm install MultiplayerServer
nssm set MultiplayerServer AppStdout C:\multiplayer\logs\stdout.log
nssm set MultiplayerServer AppStderr C:\multiplayer\logs\stderr.log
nssm set MultiplayerServer Start SERVICE_AUTO_START
nssm start MultiplayerServer

# Checks
Get-Service MultiplayerServer
Get-Content C:\multiplayer\logs\stdout.log -Wait
Get-NetTCPConnection -LocalPort 65432 -State Listen
```
