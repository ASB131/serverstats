# serverstats

Read-only LAN dashboard for a Linux host. It shows live CPU, memory, temperatures, disks, processes, network connections, and Docker containers, plus 24 hours of history in PostgreSQL.

## Start on this PC

1. Copy `.env.example` to `.env` if needed.
2. Set `POSTGRES_DATA_PATH` to the folder where history should live.
3. Run:

```powershell
docker compose up -d --build
```

4. Open [http://localhost:9090](http://localhost:9090)

On Docker Desktop this shows the Linux VM that Docker uses. That is expected. The same compose file on the Ubuntu server will show the real host.

## Ubuntu server

GitHub Actions builds the dashboard image to `ghcr.io/asb131/serverstats:latest`.

Install Docker, copy `docker-compose.yml` and `.env.example` to the server, then:

```bash
cp .env.example .env
# edit POSTGRES_DATA_PATH, preferably on an SSD
docker compose pull
docker compose up -d
```

If the GitHub package is private, log in first:

```bash
echo YOUR_GITHUB_TOKEN | docker login ghcr.io -u ASB131 --password-stdin
```

Open `http://<server-lan-ip>:9090`.

The dashboard container reads host `/proc`, `/sys`, `/`, and the Docker socket. It does not change the system. It uses host PID mode plus read-only process inspection so connection lists can include process names. History older than 24 hours is deleted automatically.

Disk used/free space is refreshed every 60 seconds only while someone has the page open, so idle HDDs are not queried in the background. Live read/write rates come from kernel counters and do not need to wake disks.
