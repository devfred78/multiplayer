# Deploying the `multiplayer` server with Docker on a Synology NAS running DSM 7.1

This guide describes **every step, from installing the package to commissioning
the service**, required to run the `multiplayer` game server in a Docker
container on a Synology NAS running **DSM 7.1**.

> **Important — package version**: on DSM 7.1, use the **Docker** package
> installed from the **Package Center**. **Container Manager** is only
> available from DSM 7.2 onwards and is therefore **not** covered by this
> procedure. If your interface shows "Container Manager", you are in a
> different situation.

> This document replaces the older guide `installation_docker_synology_DSM71.md`.

---

## Overview

```text
Client (PC, laptop, another machine on the LAN)
        │  TCP 65432 — encrypted (TLS) or plaintext
        ▼
NAS IP : 65432  ── port forwarding ──▶  Docker container : 65432
                                              │
                                              ▼
                                      GameServer (Python)
                                              │
                              /app/data/server_data.db (SQLite)
                                              │
                    /volume1/docker/multiplayer/data (NAS folder)
```

| Item | Default value | Note |
|---|---|---|
| Main TCP port | `65432` | Carries TLS when `--use-tls` is set, otherwise plaintext |
| Unencrypted TCP port | `65433` | `--unencrypted-port` option |
| UDP discovery port | `65434` | Only when `--discoverable` is enabled |
| Persistent data | `/app/data/server_data.db` | Mounted from `/volume1/docker/multiplayer/data` |
| Certificates | `/app/certs` | Mounted from `/volume1/docker/multiplayer/certs` (optional) |
| Intel/AMD image | `ghcr.io/devfred78/multiplayer-server-amd64:latest` | `linux/amd64` |
| ARM 64-bit image | `ghcr.io/devfred78/multiplayer-server-arm64:latest` | `linux/arm64` |
| Container name | `multiplayer-server` | Recommended for clear commands |

**Order of operations:** install Docker → enable SSH → identify the
architecture → download the image → prepare the folders → create the
container in the interface → verify → (optional) TLS and discovery → update.

---

## 1. Prerequisites

- A Synology NAS running **DSM 7.1**, with an **administrator** account.
- The **Docker** package installed from the Package Center (§ 2).
- The **SSH** service enabled (§ 3) and an SSH client on your computer
  (PowerShell, macOS/Linux Terminal, PuTTY, etc.).
- The Docker image published in **GitHub Container Registry (GHCR)** by the
  `.github/workflows/docker.yml` workflow. If the GHCR package is **private**,
  you also need a GitHub personal access token (PAT) with the
  `read:packages` permission.
- A `multiplayer` client on the local network for the final test (§ 10).
- Optional: a TLS certificate and its private key if you want to encrypt
  connections (§ 12).

By default the server listens on `0.0.0.0`, which means **all IPv4 interfaces
of the container**. Do not restrict it to `127.0.0.1`, otherwise no client
outside the container will be able to reach it.

---

## 2. Install the Docker package from the Package Center

1. Log in to the DSM interface with your administrator account.
2. Open the **Package Center**.
3. In the search bar, type **Docker**.
4. Select **Docker** and click **Install**. If the package is already
   installed, click **Open** (or **Update** if a newer version is offered).
5. Confirm the installation and wait for it to finish.
6. The **Docker** application appears in the DSM main menu.

**Check:** open the **Docker** application; the **Image**, **Container**,
**Registry** and **Network** tabs should be accessible.

> Do not confuse **Docker** (DSM 7.1, this procedure) with
> **Container Manager** (DSM 7.2 and later). The menus described below
> correspond to the **Docker** package interface on DSM 7.1.

---

## 3. Enable the SSH service

The DSM 7.1 graphical interface cannot search GHCR directly. The image must
be downloaded from the command line, which is why SSH needs to be enabled.

1. Open **Control Panel** > **Terminal & SNMP**.
2. Check **Enable SSH service** (port `22` by default).
3. Click **Apply**.
4. Best practice: restrict SSH access to administrator accounts and, if the
   NAS is reachable from the Internet, change the default port and disable
   password login in favour of a key.

---

## 4. SSH connection and administrator privileges

From your computer:

```bash
ssh YOUR_ADMIN@NAS_IP
```

Example: `ssh fred@192.168.1.20`.

Once logged in, authenticate your `sudo` session:

```bash
sudo -v
```

This command keeps administrator privileges for the timeout configured on
the DSM: you will not need to re-enter your password for every `sudo` command.
Run `sudo -v` again if the timeout expires.

For a longer session, you can also open a root shell:

```bash
sudo -i
```

The following commands can then be run without the `sudo` prefix. Use `exit`
to return to your normal user account.

---

## 5. Identify the NAS architecture

Still in SSH:

```bash
uname -m
```

Choose the image that matches the result:

| `uname -m` result | Architecture | Image to download |
|---|---|---|
| `x86_64` | 64-bit Intel/AMD (`linux/amd64`) | `multiplayer-server-amd64` |
| `aarch64` or `arm64` | 64-bit ARM (`linux/arm64`) | `multiplayer-server-arm64` |

Most consumer Synology NAS models use `x86_64`; some entry-level models use
64-bit ARM. If in doubt, trust the output of `uname -m` rather than the model
name.

---

## 6. Understanding the images and tags

The images are built and published by the GitHub Actions workflow
`docker.yml` in `ghcr.io`:

- one job builds the **amd64** image, another builds the **arm64** image;
- the `latest` tag is published when a release (`v…` tag) is the most recent
  one;
- a version tag such as `v2.0.0` produces `multiplayer-server-amd64:v2.0.0`
  and `multiplayer-server-arm64:v2.0.0`;
- the workflow can also be triggered manually with a specific tag.

The full image names are therefore:

```text
ghcr.io/devfred78/multiplayer-server-amd64:<tag>
ghcr.io/devfred78/multiplayer-server-arm64:<tag>
```

---

## 7. Download the image to the NAS

### 7.1 Public GHCR package

On an Intel/AMD NAS:

```bash
sudo docker pull ghcr.io/devfred78/multiplayer-server-amd64:latest
```

On a 64-bit ARM NAS:

```bash
sudo docker pull ghcr.io/devfred78/multiplayer-server-arm64:latest
```

For a specific version, replace `latest` with the desired tag, for example
`:v2.0.0`.

### 7.2 Private GHCR package

First authenticate with GHCR using a GitHub token that has the
`read:packages` permission:

```bash
echo "YOUR_GITHUB_TOKEN" | sudo docker login ghcr.io -u YOUR_GITHUB_USERNAME --password-stdin
```

Then run the `docker pull` command matching your architecture.

### 7.3 Verification

```bash
sudo docker images | grep multiplayer
```

The image should appear with the expected tag. It is then visible in the
DSM **Docker** application, on the **Image** tab. If it does not appear,
refresh the tab by closing and reopening the application.

---

## 8. Prepare the persistent folders

A recreated or updated container loses everything in its own filesystem.
Server data must therefore be stored on the NAS, in a folder mounted into the
container.

Create the data folder:

```bash
sudo mkdir -p /volume1/docker/multiplayer/data
```

If you plan to use TLS, also create the certificates folder:

```bash
sudo mkdir -p /volume1/docker/multiplayer/certs
```

> Adjust `/volume1` if your shares are on another volume (for example
> `/volume2`).

Rules to follow:

- the `data` folder must be **read/write accessible** to the container;
- **never** put the private key in `data`; store it in `certs` instead;
- the `certs` folder will be mounted **read-only**;
- restrict access to `certs` to NAS administrators only.

---

## 9. Create the container in the DSM 7.1 Docker interface

### 9.1 Start the wizard

1. Open the **Docker** application, then the **Image** tab.
2. Select the downloaded image, for example
   `devfred78/multiplayer-server-amd64:latest`, then click **Launch**.

### 9.2 Network

3. In the network list, choose **bridge** and click **Next**.

`bridge` mode with port forwarding is the most suitable: only the chosen
port is exposed on the NAS. `host` mode can help with multicast, but it gives
the container direct visibility of the NAS network; use it only for a
specific need.

### 9.3 General settings

4. In the **Container name** field, enter `multiplayer-server`.
5. Check **Enable automatic restart** so the server restarts after a NAS
   reboot or an unexpected stop.
6. Click **Next**.

### 9.4 Port settings

7. Add the following mappings:

   | NAS local port | Container port | Protocol | Purpose |
   |---:|---:|---|---|
   | `65432` | `65432` | TCP | Main connection (TLS or plaintext) |
   | `65433` | `65433` | TCP | Unencrypted connections |
   | `65434` | `65434` | UDP | Network discovery (optional, § 13) |

   The `65434/UDP` line can be omitted if multicast discovery is not enabled.
   Both TCP ports are used by the image's default configuration.

8. Click **Next**.

If a local port is already in use, choose another NAS port, for example
`50000:65432`; clients will then need to use `NAS_IP:50000`.

### 9.5 Volume settings

9. Add the following mappings:

   | NAS local folder | Container mount path | Access |
   |---|---|---|
   | `/volume1/docker/multiplayer/data` | `/app/data` | Read/write |
   | `/volume1/docker/multiplayer/certs` | `/app/certs` | Read-only |

   The `certs` line is only needed if you enable TLS (§ 12).

10. Click **Next**.

### 9.6 Custom command

11. For a basic installation, **leave the field empty**. The image already
    contains a default command equivalent to:

    ```text
    python scripts/run_server.py --host 0.0.0.0 --port 65432 --unencrypted-port 65433 --persistence-mode sqlite --persistence-path /app/data/server_data.db
    ```

    The image's `ENTRYPOINT` is `python scripts/run_server.py`; the arguments
    above are the `CMD`.

    If you use DSM's **Command** field, enter **only the arguments** (the
    entrypoint is preserved) and **repeat every option from the default
    command**, because a custom command replaces the entire `CMD`. For
    example, to enable periodic saving:

    ```text
    --host 0.0.0.0 --port 65432 --unencrypted-port 65433 --persistence-mode sqlite --persistence-path /app/data/server_data.db --persistence-periodicity 60
    ```

    > Depending on the DSM 7.1 interface version, the "Command" field may
    > replace the entrypoint rather than just the `CMD`. If the container
    > starts with a "file not found" type error, prefix the line with
    > `python scripts/run_server.py`.

### 9.7 Finalisation

12. Check the summary: `bridge` network, name `multiplayer-server`, automatic
    restart enabled, ports and volumes matching the tables above.
13. Check **Run this container when the wizard is finished**.
14. Click **Done**.

The `multiplayer-server` container should appear as **Active** in the
**Container** tab of the Docker application.

---

## 10. Commissioning and verification

### 10.1 Check the container

In Docker > **Container**, the status should be **Active** (green). In SSH:

```bash
sudo docker ps --filter name=multiplayer-server
```

The **PORTS** column should show the mappings `0.0.0.0:65432->65432/tcp`,
`0.0.0.0:65433->65433/tcp` and, if applicable, `65434/udp`.

### 10.2 Check the logs

```bash
sudo docker logs -f multiplayer-server
```

Expect lines similar to:

```text
Server started on 0.0.0.0:65432
Connected clients: 0
```

The client counter updates continuously. `Ctrl+C` exits the log follow
without stopping the container.

### 10.3 Check that the NAS is listening

```bash
sudo netstat -tlnp | grep 65432
```

The port should be in the `LISTEN` state. If `netstat` is unavailable, use
`sudo ss -tlnp` or test directly with a client (§ 10.4).

### 10.4 Test from a client on the local network

On a computer on the same network, with the `multiplayer` package installed:

```python
from multiplayer.client import GameClient

# Replace 192.168.1.20 with the NAS IP address.
client = GameClient(host="192.168.1.20", port=65432)  # use_tls=True if TLS is enabled
try:
    client.connect()
    print("Connected, revision:", client.server_revision)
    player = client.create_player("TestSyno")
    print("Player created:", player.name)
finally:
    client.disconnect()
```

The container log should show `Connected clients: 1` while the client is
connected.

### 10.5 Success criteria

The server is considered **commissioned** when:

- the container is active and configured to restart automatically;
- the logs report listening on `0.0.0.0:65432` without errors;
- a LAN client connects and creates a player;
- the file `/volume1/docker/multiplayer/data/server_data.db` appears on the
  NAS (SQLite persistence is correctly mounted).

---

## 11. Data persistence

The default configuration uses a **SQLite** database stored at
`/app/data/server_data.db`, therefore on the NAS thanks to the mount to
`/volume1/docker/multiplayer/data`.

Two save mechanisms exist:

- on a **clean** server shutdown (stopping the script with `Ctrl+C`);
- periodically, when `--persistence-periodicity N` is supplied with `N > 0`
  (N seconds between saves).

The default value of `--persistence-periodicity` is `0`. However, a stop
from the DSM interface or a `docker stop` sends a `SIGTERM` signal that the
launch script does not intercept: the "on shutdown" save may therefore not
take place. **It is recommended to add
`--persistence-periodicity 60`** to the custom command to guarantee a save
at least once a minute.

To verify persistence:

1. connect a client and create a player;
2. stop and restart the container from the Docker interface;
3. reconnect the client: the player should still be present.

As long as `/volume1/docker/multiplayer/data` remains mounted at `/app/data`,
data survives container recreation and image updates. The permanent identifier
of the server (`instance_id`, announced to clients) is stored in the same save
file: it stays the same as long as the volume is kept. If the volume is lost or
the data are restored on a new installation, pass the former identifier with
`--instance-id`.

---

## 12. (Optional) Enable TLS with a mounted certificate

### 12.1 Export the certificate from DSM 7.1

1. In the DSM, open **Control Panel** > **Security** > **Certificate**.
2. Select the relevant certificate, click **Action** > **Export**, then
   download the certificate and the private key.
3. A DSM export typically contains two families of files:
   - **RSA**: `RSA-cert.pem`, `RSA-chain.pem`, `RSA-privkey.pem`;
   - **ECC**: `ECC-cert.pem`, `ECC-chain.pem`, `ECC-privkey.pem`;
   - and generic copies: `cert.pem`, `chain.pem`, `privkey.pem`
     (usually RSA).

### 12.2 Prepare the full chain

The server loads the certificate with `ssl.SSLContext.load_cert_chain()`: it
expects a certificate file containing **the domain certificate followed by
its intermediate chain**. Since Synology supplies these elements separately,
create a `fullchain.pem` in the `certs` folder mounted on the NAS:

```bash
cd /volume1/docker/multiplayer/certs
sudo sh -c 'cat cert.pem chain.pem > fullchain.pem'
```

Explicit RSA variant:

```bash
sudo sh -c 'cat RSA-cert.pem RSA-chain.pem > fullchain.pem'
```

ECC variant (never mix RSA and ECC):

```bash
sudo sh -c 'cat ECC-cert.pem ECC-chain.pem > fullchain.pem'
```

The order is mandatory: domain certificate **first**, intermediates after.
Always use the chain matching the certificate algorithm.

### 12.3 Mount the certificates and provide the command

1. In the Docker wizard (§ 9.5), add the mount
   `/volume1/docker/multiplayer/certs` → `/app/certs` as **read-only**.
2. In the **Command** field (§ 9.6), enter **all** the arguments, for example
   with an RSA certificate:

   ```text
   --host 0.0.0.0 --port 65432 --unencrypted-port 65433 --persistence-mode sqlite --persistence-path /app/data/server_data.db --persistence-periodicity 60 --use-tls --tls-cert-path /app/certs/fullchain.pem --tls-key-path /app/certs/privkey.pem
   ```

   With ECC, replace `privkey.pem` with `ECC-privkey.pem` and
   `fullchain.pem` with the file concatenated from `ECC-cert.pem`.

3. TCP port `65432` now carries TLS; the port mapping stays unchanged. Port
   `65433` continues to serve plaintext connections.
4. On the client side, use:

   ```python
   GameClient(host="your.domain.name", port=65432, use_tls=True)
   ```

   The host name must match the certificate, otherwise validation will fail.

For an isolated test environment, the `--tls-self-signed` option exists, but
it requires the Python `cryptography` package (not included in the image's
minimal dependencies) and generates a certificate that clients do not trust:
it is not recommended for commissioning.

---

## 13. (Optional) Enable network discovery (multicast)

Discovery is **disabled by default**. To enable it:

1. Add `--discoverable` to the custom command (in addition to the other
   arguments, since the command replaces the `CMD`).
2. Map **UDP port `65434`** to `65434` in the Docker interface (§ 9.4).
3. Make sure the DSM firewall allows inbound UDP on `65434` and outbound
   replies.

The default multicast group is `239.255.0.1` and the UDP port is `65434`.
These values can be changed with `--multicast-group` and `--multicast-port`.

> Multicast often works poorly with Docker's `bridge` network and depends on
> the local network configuration (guest Wi-Fi, client isolation, IGMP
> snooping, etc.). For a first installation, configure the NAS IP address
> directly on the clients and enable discovery only afterwards. If multicast
> remains unavailable, try the container's `host` network mode.

---

## 14. Command-line equivalents (SSH)

Everything above can also be done directly in SSH. These commands produce
the same result as the graphical wizard.

### 14.1 Standard configuration, without TLS

```bash
sudo docker run -d \
  --name multiplayer-server \
  --restart unless-stopped \
  -p 65432:65432/tcp \
  -p 65433:65433/tcp \
  -v /volume1/docker/multiplayer/data:/app/data \
  ghcr.io/devfred78/multiplayer-server-amd64:latest
```

### 14.2 Configuration with periodic saving (recommended)

```bash
sudo docker run -d \
  --name multiplayer-server \
  --restart unless-stopped \
  -p 65432:65432/tcp \
  -p 65433:65433/tcp \
  -v /volume1/docker/multiplayer/data:/app/data \
  ghcr.io/devfred78/multiplayer-server-amd64:latest \
  --host 0.0.0.0 \
  --port 65432 \
  --unencrypted-port 65433 \
  --persistence-mode sqlite \
  --persistence-path /app/data/server_data.db \
  --persistence-periodicity 60
```

### 14.3 Configuration with TLS

```bash
sudo docker run -d \
  --name multiplayer-server \
  --restart unless-stopped \
  -p 65432:65432/tcp \
  -p 65433:65433/tcp \
  -v /volume1/docker/multiplayer/data:/app/data \
  -v /volume1/docker/multiplayer/certs:/app/certs:ro \
  ghcr.io/devfred78/multiplayer-server-amd64:latest \
  --host 0.0.0.0 \
  --port 65432 \
  --unencrypted-port 65433 \
  --persistence-mode sqlite \
  --persistence-path /app/data/server_data.db \
  --persistence-periodicity 60 \
  --use-tls \
  --tls-cert-path /app/certs/fullchain.pem \
  --tls-key-path /app/certs/privkey.pem
```

On an ARM NAS, replace `multiplayer-server-amd64` with
`multiplayer-server-arm64`. If a container with the same name already exists,
remove it first (§ 16).

---

## 15. Update the server

### 15.1 On GitHub

- **Automatic**: each new release (a tag beginning with `v`) triggers the
  `docker.yml` workflow and publishes an image with the version tag and,
  when it is the most recent one, the `latest` tag.
- **Manual**: the *Build Synology Docker images* workflow can be triggered
  manually (`workflow_dispatch`) with `image_tag` = `latest` or an existing
  `v…` tag.

### 15.2 Download the new image to the NAS

```bash
sudo docker pull ghcr.io/devfred78/multiplayer-server-amd64:latest
```

(or the `arm64` image, or a specific version tag). If the package is private,
run `docker login` again if needed.

### 15.3 Recreate the container from the DSM 7.1 interface

1. Go to the **Container** tab.
2. Right-click `multiplayer-server` > **Action** > **Stop**.
3. Right-click again > **Action** > **Reset**. The container is recreated
   from the new image while keeping the port and volume mappings.
4. Right-click once more > **Action** > **Start**.
5. Check the logs (§ 10.2) and repeat the client test (§ 10.4).

### 15.4 Recreate the container via SSH

```bash
sudo docker stop multiplayer-server
sudo docker rm multiplayer-server
```

Then run the appropriate `docker run` command again (§ 14). Data remains
intact because `/volume1/docker/multiplayer/data` is mounted at `/app/data`.

> **Caution:** do not use `docker rm` without stopping the container first,
> and do not delete the NAS folders when recreating it.

### 15.5 Automated update with the local helper scripts

The repository provides local scripts that automate the SSH update workflow
described above (pull image, stop container, remove container, recreate it with
the same settings while keeping mounted NAS data folders).

Files:

- `scripts/update_nas_server.bat` �?" Windows launcher (runs the Python script
  through `uv`).
- `scripts/update_nas_server_linux.sh` �?" Linux launcher (runs the Python script
  through `uv`).
- `scripts/update_nas_server_macos.sh` �?" macOS launcher (runs the Python script
  through `uv`).
- `scripts/update_nas_server.py` �?" Python script that performs the SSH/Docker
  operations.
- `scripts/nas_config.example.json` �?" example private configuration file.
- `scripts/nas_config.json` �?" your real private configuration file (local
  only, ignored by git, **never commit/push it**).

#### Configuration

1. Copy the example file:

   ```powershell
   Copy-Item scripts\nas_config.example.json scripts\nas_config.json
   ```

2. Edit `scripts/nas_config.json` and fill in the real values:

   ```json
   {
     "host": "192.168.1.20",
     "ssh_port": 22,
     "username": "admin",
     "password": "YOUR_NAS_PASSWORD"
   }
   ```

   Fields:
   - `host`: Synology NAS URL/IP address (the script also accepts `url`).
   - `ssh_port`: SSH port (usually `22`).
   - `username`: Synology administrator account used for SSH/sudo.
   - `password`: password for that account. If left empty or set to the
     placeholder, the script prompts for it interactively.

#### Prerequisites

- [`uv`](https://docs.astral.sh/uv/) available on `PATH`.
- SSH access to the Synology NAS (see �� 3).
- The NAS admin account must be able to run Docker commands with `sudo`.

#### Usage

From the repository root (or any directory):

Windows:

```bat
scripts\update_nas_server.bat
```

Linux:

```bash
./scripts/update_nas_server_linux.sh
```

macOS:

```bash
./scripts/update_nas_server_macos.sh
```

Useful options (forwarded to the Python script):

```text
--yes
--config /path/to/nas_config.json
--config /path/to/nas_config.json --yes
```

Examples:

```bat
scripts\update_nas_server.bat --yes
scripts\update_nas_server.bat --config C:\path\to\nas_config.json
```

```bash
./scripts/update_nas_server_linux.sh --yes
./scripts/update_nas_server_macos.sh --config /path/to/nas_config.json --yes
```

- `--config <path>`: use a specific private config file. Default:
  `scripts/nas_config.json` next to the Python script.
- `--yes`: skip the confirmation prompt before applying the update.

#### What the automated update does

1. Loads the private local config (never committed).
2. Connects to the NAS over SSH.
3. Finds the most recently created Docker container (`docker ps -a --latest`).
4. Reads its configuration (`docker inspect`) to preserve name, image, ports,
   bind mounts/volumes, restart policy, environment variables and command.
5. Shows the planned actions and asks for confirmation (unless `--yes` is used).
6. Pulls the latest image.
7. Stops the old container.
8. Removes the old container (mounted NAS folders are **not** deleted).
9. Recreates and starts a new container with the same settings.
10. Displays the new container status.

This is the command-line equivalent of the DSM "Reset" action, while keeping
the data stored in mounted NAS folders such as `/volume1/docker/multiplayer/data`.

---

## 16. Change startup options

To change a port, the persistence mode, enable TLS or discovery, you must
**recreate the container**: the DSM 7.1 interface does not always allow
editing the command of an existing container.

### From SSH

```bash
sudo docker stop multiplayer-server
sudo docker rm multiplayer-server
sudo docker run -d \
  --name multiplayer-server \
  --restart unless-stopped \
  -p 65432:65432/tcp \
  -p 65433:65433/tcp \
  -v /volume1/docker/multiplayer/data:/app/data \
  ghcr.io/devfred78/multiplayer-server-amd64:latest \
  --host 0.0.0.0 \
  --port 65432 \
  --unencrypted-port 65433 \
  --persistence-mode sqlite \
  --persistence-path /app/data/server_data.db \
  --persistence-periodicity 60
```

### From the graphical interface

1. Stop the `multiplayer-server` container.
2. Delete it **without deleting the mounted folders**.
3. Select the image and click **Launch**.
4. Reconfigure the `bridge` network, ports, the `/app/data` volume (and
   `/app/certs` if needed), the custom command and automatic restart.
5. Create and start the container, then check the logs.

Data is preserved as long as `/volume1/docker/multiplayer/data` remains
mounted at `/app/data`.

---

## 17. Diagnosis and troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| No "Docker" package in the Package Center | DSM 7.2+ (Container Manager) or a version that is too old | Check the DSM version; this guide targets DSM 7.1 |
| Image does not appear in Docker > Image | Image not downloaded or wrong tag | Re-run `docker pull` with the correct architecture tag, then reopen the application |
| `denied: requested access to the resource is denied` | Private GHCR package | Run `docker login ghcr.io` with a `read:packages` token |
| `no matching manifest` / architecture error | amd64 image on an ARM NAS (or vice versa) | Check `uname -m` and pull the matching image |
| `port is already allocated` | Another service uses the NAS port | Change the local port, for example `50000:65432` |
| Connection refused from a client | Container stopped, missing mapping, DSM firewall, wrong IP | Check `docker ps`, mappings, firewall and the IP address used |
| `Server started on 127.0.0.1:65432` | Misconfigured `--host` | Use `--host 0.0.0.0` |
| TLS error at startup | Wrong certificate paths, unreadable key, missing chain | Check mounts, `fullchain.pem` and key read permissions |
| Client fails to validate the certificate | Host name differs from the certificate, incomplete chain, `use_tls` missing on the client | Connect using the certificate name and `use_tls=True` |
| Data lost after recreation | `data` volume missing or mounted read-only | Check the `/volume1/docker/multiplayer/data` → `/app/data` mount is read/write |
| Multicast discovery ineffective | `bridge` network, firewall or filtering Wi-Fi | Map `65434/udp`, allow the firewall, try `host` mode |
| Container stops after a NAS reboot | Automatic restart disabled | Recreate the container with **Enable automatic restart** |

Useful commands:

```bash
sudo docker logs multiplayer-server          # full logs
sudo docker logs -f multiplayer-server       # follow logs
sudo docker ps -a                            # all containers
sudo docker inspect multiplayer-server       # full configuration
sudo docker restart multiplayer-server       # simple restart
```

---

## 18. Commissioning checklist

- [ ] DSM 7.1 and the **Docker** package installed (not Container Manager).
- [ ] SSH enabled and administrator connection verified.
- [ ] Architecture identified (`uname -m`) and matching image downloaded.
- [ ] Folders `/volume1/docker/multiplayer/data` and, if needed, `certs` created.
- [ ] `multiplayer-server` container created on the `bridge` network.
- [ ] Automatic restart enabled.
- [ ] TCP ports `65432` and `65433` mapped; UDP `65434` if discovery is used.
- [ ] `data` volume mounted read/write at `/app/data`.
- [ ] `--persistence-periodicity 60` added to the custom command.
- [ ] TLS configured if needed (`fullchain.pem` + key, `certs` mount).
- [ ] Logs error-free, listening confirmed on `0.0.0.0:65432`.
- [ ] Client test successful from the local network.
- [ ] Persistence verified after a container restart.

---

## Appendix A — Main server arguments

These options are passed after the image name (or in DSM's **Command**
field). The full list is available via `python scripts/run_server.py --help`
in the project environment.

| Option | Default | Description |
|---|---|---|
| `--host` | `0.0.0.0` | Listening address; keep `0.0.0.0` in Docker |
| `--port` | `65432` | Main TCP port |
| `--unencrypted-port` | `65433` in the image | Additional unencrypted TCP port |
| `--use-tls` / `--no-use-tls` | disabled | Enables TLS 1.3 on the main port |
| `--tls-cert-path` | — | Path to the certificate (full chain) inside the container |
| `--tls-key-path` | — | Path to the private key inside the container |
| `--tls-domain` | project default | Domain announced / used for the certificate |
| `--password` | — | Server password |
| `--name` | empty | Human-readable server name in the logs |
| `--discoverable` / `--no-discoverable` | disabled | Enables multicast discovery |
| `--multicast-group` | `239.255.0.1` | Multicast group used |
| `--multicast-port` | `65434` | UDP discovery port |
| `--persistence-mode` | `sqlite` in the image | `json` or `sqlite` |
| `--persistence-path` | `/app/data/server_data.db` in the image | Save file |
| `--persistence-periodicity` | `0` | Seconds between saves; recommended: `60` |
| `--garbage-collection-periodicity` | project default | Seconds between cleanups of inactive players |
| `--instance-id` | generated once | Permanent identifier (UUID) of the server; normally stored in the save file, so keep the `data` volume |

---

## Appendix B — SSH command summary

```bash
# Connection and privileges
ssh ADMIN@NAS_IP
sudo -v

# Architecture
uname -m

# Download (Intel/AMD; replace with arm64 if needed)
sudo docker pull ghcr.io/devfred78/multiplayer-server-amd64:latest

# Persistent folders
sudo mkdir -p /volume1/docker/multiplayer/data
sudo mkdir -p /volume1/docker/multiplayer/certs

# Create the container
sudo docker run -d \
  --name multiplayer-server \
  --restart unless-stopped \
  -p 65432:65432/tcp \
  -p 65433:65433/tcp \
  -v /volume1/docker/multiplayer/data:/app/data \
  ghcr.io/devfred78/multiplayer-server-amd64:latest \
  --host 0.0.0.0 \
  --port 65432 \
  --unencrypted-port 65433 \
  --persistence-mode sqlite \
  --persistence-path /app/data/server_data.db \
  --persistence-periodicity 60

# Checks
sudo docker ps --filter name=multiplayer-server
sudo docker logs -f multiplayer-server
```
