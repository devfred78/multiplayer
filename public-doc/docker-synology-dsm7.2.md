# Deploying the `multiplayer` server with Container Manager on a Synology NAS running DSM 7.2

This guide describes **every step, from installing the package to
commissioning the service**, required to run the `multiplayer` game server in
a container on a Synology NAS running **DSM 7.2**.

> **Important — package version**: on DSM 7.2, use the **Container Manager**
> package installed from the **Package Center**. It replaces the **Docker**
> package from DSM 7.1, which no longer exists on DSM 7.2. This guide is the
> equivalent of `docker-synology-dsm7.1.md`, adapted to the interface and
> features of Container Manager, in particular **Docker Compose projects**.

---

## Overview

```text
Client (PC, laptop, another machine on the LAN)
        │  TCP 65432 — encrypted (TLS) or plaintext
        ▼
NAS IP : 65432  ── port forwarding ──▶  container : 65432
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
| Project name | `multiplayer` | Only for the Docker Compose method |

**Order of operations:** install Container Manager → enable SSH → identify
the architecture → download the image → prepare the folders → create the
project (or the container) → verify → (optional) TLS and discovery → update.

---

## 1. Prerequisites

- A Synology NAS running **DSM 7.2**, with an **administrator** account.
- The **Container Manager** package installed from the Package Center (§ 2).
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

## 2. Install Container Manager from the Package Center

1. Log in to the DSM interface with your administrator account.
2. Open the **Package Center**.
3. In the search bar, type **Container Manager**.
4. Select **Container Manager** and click **Install**. If the package is
   already installed, click **Open** (or **Update**).
5. Confirm the installation and wait for it to finish.
6. The **Container Manager** application appears in the main menu.

The available tabs are **Project**, **Container**, **Image**, **Registry**,
**Network** and **System**.

**Check:** open Container Manager; the **Project** tab must be present. This
is the main difference from the **Docker** package on DSM 7.1, which did not
offer Docker Compose projects.

---

## 3. Enable the SSH service

Container Manager can search for images in public registries, but **does not
support GHCR's token-based authentication** (see § 7). The image must
therefore be downloaded from the command line.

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

### 7.1 Why use SSH

Adding `https://ghcr.io` as a registry in Container Manager's **Registry**
tab frequently fails with the message "*Registry returned bad result*":
Container Manager does not support the token authentication mechanism used
by GHCR. The reliable method is to use the Docker command line, then reopen
Container Manager: the downloaded image appears on the **Image** tab.

### 7.2 Download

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

If the GHCR package is **private**, first authenticate with a GitHub token
that has the `read:packages` permission:

```bash
echo "YOUR_GITHUB_TOKEN" | sudo docker login ghcr.io -u YOUR_GITHUB_USERNAME --password-stdin
```

Then run the `docker pull` command matching your architecture again.

### 7.3 Verification

```bash
sudo docker images | grep multiplayer
```

The image should appear with the expected tag. In Container Manager, open
the **Image** tab (or close and reopen the application if the list is not
refreshed): the image `devfred78/multiplayer-server-amd64:latest` should be
present.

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
> `/volume2`). The `/volume1/docker/multiplayer` folder will also serve as
> the project's **working path** in Container Manager.

Rules to follow:

- the `data` folder must be **read/write accessible** to the container;
- **never** put the private key in `data`; store it in `certs` instead;
- the `certs` folder will be mounted **read-only**;
- restrict access to `certs` to NAS administrators only.

---

## 9. Create the deployment in Container Manager

Two methods are possible. The **Project method** is recommended: it is
specific to Container Manager and makes updates and configuration changes
much easier.

### 9.1 Recommended method: create a Docker Compose project

1. Open **Container Manager**, then the **Project** tab.
2. Click **Create**.
3. In the general settings:
   - **Project name**: `multiplayer`;
   - **Path**: `/volume1/docker/multiplayer`;
   - **Source**: choose to create the `docker-compose.yml` with the built-in
     editor (or upload the file prepared below).
4. Do **not** enable the web portal offered by Web Station: the server uses a
   custom TCP protocol, not an HTTP service.
5. Paste the following content into the editor (adjust the image if your NAS
   uses ARM and the volume path if needed):

   ```yaml
   services:
     multiplayer:
       image: ghcr.io/devfred78/multiplayer-server-amd64:latest
       container_name: multiplayer-server
       restart: unless-stopped
       ports:
         - "65432:65432/tcp"
         - "65433:65433/tcp"
         # - "65434:65434/udp"   # multicast discovery, see § 13
       volumes:
         - /volume1/docker/multiplayer/data:/app/data
         # - /volume1/docker/multiplayer/certs:/app/certs:ro  # TLS, see § 12
       command:
         - --host
         - 0.0.0.0
         - --port
         - "65432"
         - --unencrypted-port
         - "65433"
         - --persistence-mode
         - sqlite
         - --persistence-path
         - /app/data/server_data.db
         - --persistence-periodicity
         - "60"
   ```

6. Check the summary, then click **Done**.
7. The wizard offers to start the project immediately: accept. Otherwise,
   select the `multiplayer` project, click **Action** > **Build**, then
   **Start**.

### 9.2 Understanding the `docker-compose.yml` file

| Line | Role |
|---|---|
| `image:` | Image downloaded in § 7; an image already present locally is reused |
| `container_name:` | Readable name `multiplayer-server`, identical to the DSM 7.1 guide |
| `restart: unless-stopped` | Equivalent of "Enable automatic restart" |
| `ports:` | Publishes `65432/TCP` and `65433/TCP` on the NAS; `65434/UDP` is optional |
| `volumes:` | Keeps data persistent outside the container; `certs` is read-only |
| `command:` | Replaces the image's `CMD`; **every option must be repeated** |

The command above matches the image's default arguments, plus
`--persistence-periodicity 60` (see § 11). The image's entrypoint remains
`python scripts/run_server.py`: do not add `python` at the beginning of
`command:`.

If a local port is already in use, change only the NAS port, for example
`"50000:65432/tcp"`; clients will then need to use `NAS_IP:50000`.

### 9.3 Alternative method: create a container from the Container tab

If you prefer not to use Docker Compose:

1. Open **Container Manager** > **Image**.
2. Select `devfred78/multiplayer-server-amd64:latest`, then click **Run** /
   **Launch**.
3. In the **general settings**, name the container `multiplayer-server`.
4. In the **advanced settings**, configure:
   - **Network**: `bridge`;
   - **Ports**: `65432→65432/TCP`, `65433→65433/TCP` and, if needed,
     `65434→65434/UDP`;
   - **Local folder / mount path**:
     `/volume1/docker/multiplayer/data` → `/app/data` (read/write), and
     `/volume1/docker/multiplayer/certs` → `/app/certs` (read-only) if TLS is
     used;
   - **Command**: leave empty for the basic configuration, or enter all the
     arguments listed in § 9.1 as a single line;
   - do not enable execution with high privilege: it is not required.
5. After creation, select the container > **Action** > **Settings** and
   enable **Automatic restart**.
6. Click **Start**.

The `multiplayer-server` container should appear as **Active** in the
**Container** tab.

---

## 10. Commissioning and verification

### 10.1 Check the container

In Container Manager > **Container**, the status should be **Active** (green).
With the Project method, the `multiplayer` project should also be active on
the **Project** tab, and the **Details > Containers** tab should list
`multiplayer-server`.

In SSH:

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
from Container Manager or a `docker stop` sends a `SIGTERM` signal that the
launch script does not intercept: the "on shutdown" save may therefore not
take place. This is why `--persistence-periodicity 60` is included in the
Compose file in § 9.1: it guarantees a save at least once a minute.

To verify persistence:

1. connect a client and create a player;
2. stop and restart the container (or the project) from Container Manager;
3. reconnect the client: the player should still be present.

As long as `/volume1/docker/multiplayer/data` remains mounted at `/app/data`,
data survives container recreation and image updates. The permanent identifier
of the server (`instance_id`, announced to clients) is stored in the same save
file: it stays the same as long as the volume is kept. If the volume is lost or
the data are restored on a new installation, pass the former identifier with
`--instance-id`.

---

## 12. (Optional) Enable TLS with a mounted certificate

### 12.1 Export the certificate from DSM 7.2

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

### 12.3 Add TLS to the Compose project

1. Uncomment the `certs` volume line in the `docker-compose.yml`:

   ```yaml
   volumes:
     - /volume1/docker/multiplayer/data:/app/data
     - /volume1/docker/multiplayer/certs:/app/certs:ro
   ```

2. Add the TLS options to the `command:` list:

   ```yaml
   command:
     - --host
     - 0.0.0.0
     - --port
     - "65432"
     - --unencrypted-port
     - "65433"
     - --persistence-mode
     - sqlite
     - --persistence-path
     - /app/data/server_data.db
     - --persistence-periodicity
     - "60"
     - --use-tls
     - --tls-cert-path
     - /app/certs/fullchain.pem
     - --tls-key-path
     - /app/certs/privkey.pem
   ```

   With ECC, replace `privkey.pem` with `ECC-privkey.pem`.

3. In Container Manager, select the `multiplayer` project > **Action** >
   **Details** > **YAML Configurations**, paste the new content, then redeploy
   the project (**Build** then **Start**, or
   `sudo docker compose up -d` in SSH from the project folder).

4. TCP port `65432` now carries TLS; the port mapping stays unchanged and
   port `65433` continues to serve plaintext connections.

5. On the client side, use:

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

1. Uncomment the line `"65434:65434/udp"` in the `docker-compose.yml` (or add
   the UDP mapping in the container's advanced settings).
2. Add `--discoverable` to the `command:` list, keeping all the other options.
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

### 14.1 With Docker Compose (consistent with the Container Manager project)

From the project folder:

```bash
cd /volume1/docker/multiplayer
sudo docker compose up -d
```

To recreate the container after a change to the `docker-compose.yml`, the
same command is sufficient: Compose applies the changes.

### 14.2 With `docker run`, without Compose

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

### 15.2 Download the new image

```bash
sudo docker pull ghcr.io/devfred78/multiplayer-server-amd64:latest
```

(or the `arm64` image, or a specific version tag). If the package is private,
run `docker login` again if needed.

### 15.3 Apply the new image

**With the Container Manager project:**

1. On the **Project** tab, select `multiplayer`.
2. Click **Action** > **Stop**, then **Build** and finally **Start**.
3. Check the logs (§ 10.2) and repeat the client test (§ 10.4).

The SSH equivalent is often simpler:

```bash
cd /volume1/docker/multiplayer
sudo docker compose up -d
```

Compose automatically recreates the container when the image has changed.

**With a container created without a project:**

1. **Container** tab > `multiplayer-server` > **Action** > **Stop**.
2. **Action** > **Reset** to recreate the container from the new image while
   keeping the ports and volumes.
3. **Action** > **Start**, then check the logs.

Data remains intact because `/volume1/docker/multiplayer/data` is mounted at
`/app/data`.

### 15.4 Automated update with the local helper scripts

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

This is the command-line equivalent of the DSM "Reset" action (or a
`docker compose up -d` refresh for non-project containers recreated manually),
while keeping the data stored in mounted NAS folders such as
`/volume1/docker/multiplayer/data`.

---

## 16. Change the configuration

### With a project

1. **Project** tab > `multiplayer` > **Action** > **Details** >
   **YAML Configurations**.
2. Edit the `docker-compose.yml` (ports, volumes, `command:`, image, etc.).
3. Redeploy with **Build** then **Start**, or via
   `sudo docker compose up -d` in SSH.

### With a standalone container

1. Stop the `multiplayer-server` container, then delete it **without deleting
   the mounted folders**.
2. Recreate it from the image with the new ports, volumes and arguments
   (§ 9.3 or § 14.2).
3. Re-enable automatic restart in **Action** > **Settings**, then start the
   container.

Data is preserved as long as `/volume1/docker/multiplayer/data` remains
mounted at `/app/data`.

> A project's **Clean** button corresponds to `docker compose down`: it
> removes the project's containers and networks. Your data remains on the NAS
> because these are local folder mounts, but avoid the **Delete** option,
> which also erases the project's data.

---

## 17. Diagnosis and troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| No "Container Manager" package | DSM 7.1 or earlier | Check the DSM version; this guide targets DSM 7.2 |
| "Registry returned bad result" when adding `ghcr.io` | Container Manager does not support GHCR token auth | Use `docker pull` in SSH (§ 7), then reopen the application |
| No **Project** tab | Old Docker package or a different DSM version | Install/update Container Manager from the Package Center |
| Image does not appear on the Image tab | List not refreshed or wrong tag | Re-run `docker pull`, then close and reopen Container Manager |
| `denied: requested access to the resource is denied` | Private GHCR package | Run `docker login ghcr.io` with a `read:packages` token |
| `no matching manifest` / architecture error | amd64 image on an ARM NAS (or vice versa) | Check `uname -m` and pull the matching image |
| `port is already allocated` | Another service uses the NAS port | Change the local port, for example `50000:65432` |
| Connection refused from a client | Container stopped, missing mapping, DSM firewall, wrong IP | Check `docker ps`, mappings, firewall and the IP address used |
| `Server started on 127.0.0.1:65432` | Misconfigured `--host` | Use `--host 0.0.0.0` |
| Project starts then stops | YAML syntax error or wrong project path | Check `docker compose config` and the `/volume1/docker/multiplayer` path |
| TLS error at startup | Wrong paths, unreadable key, missing chain | Check mounts, `fullchain.pem` and key read permissions |
| Client fails to validate the certificate | Host name differs from the certificate, `use_tls` missing on the client | Connect using the certificate name and `use_tls=True` |
| Data lost after recreation | `data` volume missing or mounted read-only | Check the `/volume1/docker/multiplayer/data` → `/app/data` mount |
| Multicast discovery ineffective | `bridge` network, firewall or filtering Wi-Fi | Map `65434/udp`, allow the firewall, try `host` mode |
| Container stops after a NAS reboot | `restart: unless-stopped` missing | Add the line to the Compose file or enable automatic restart |

Useful commands:

```bash
sudo docker logs multiplayer-server          # full logs
sudo docker logs -f multiplayer-server       # follow logs
sudo docker ps -a                            # all containers
sudo docker inspect multiplayer-server       # full configuration
cd /volume1/docker/multiplayer && sudo docker compose ps
cd /volume1/docker/multiplayer && sudo docker compose config
```

---

## 18. Commissioning checklist

- [ ] DSM 7.2 and the **Container Manager** package installed (not the DSM 7.1 Docker package).
- [ ] SSH enabled and administrator connection verified.
- [ ] Architecture identified (`uname -m`) and matching image downloaded via SSH.
- [ ] Image visible in Container Manager > **Image**.
- [ ] Folders `/volume1/docker/multiplayer/data` and, if needed, `certs` created.
- [ ] `multiplayer` project created with the `docker-compose.yml` (or container created manually).
- [ ] TCP ports `65432` and `65433` published; UDP `65434` if discovery is used.
- [ ] `data` volume mounted read/write at `/app/data`.
- [ ] `--persistence-periodicity 60` present in `command:`.
- [ ] Automatic restart active (`restart: unless-stopped`).
- [ ] TLS configured if needed (`fullchain.pem` + key, `certs` mount).
- [ ] Logs error-free, listening confirmed on `0.0.0.0:65432`.
- [ ] Client test successful from the local network.
- [ ] Persistence verified after a project/container restart.

---

## Appendix A — Main server arguments

These options are passed in the Compose `command:` list, in Container
Manager's **Command** field or after the image name with `docker run`. The
full list is available via `python scripts/run_server.py --help` in the
project environment.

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

# Persistent folders and project
sudo mkdir -p /volume1/docker/multiplayer/data
sudo mkdir -p /volume1/docker/multiplayer/certs

# Start the project (docker-compose.yml created in Container Manager)
cd /volume1/docker/multiplayer
sudo docker compose up -d

# Checks
sudo docker ps --filter name=multiplayer-server
sudo docker logs -f multiplayer-server
sudo docker compose ps
```
