import os


HOST_PROC = os.environ.get("HOST_PROC", "/host/proc")
HOST_SYS = os.environ.get("HOST_SYS", "/host/sys")
HOST_ROOT = os.environ.get("HOST_ROOT", "/rootfs")
DOCKER_SOCK = os.environ.get("DOCKER_SOCK", "/var/run/docker.sock")
DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://dashboard:dashboard@postgres:5432/dashboard",
)
HISTORY_HOURS = int(os.environ.get("HISTORY_HOURS", "24"))
SPEEDTEST_HISTORY_HOURS = int(os.environ.get("SPEEDTEST_HISTORY_HOURS", "168"))
SMART_HISTORY_HOURS = int(os.environ.get("SMART_HISTORY_HOURS", "8760"))
SAMPLE_INTERVAL = float(os.environ.get("SAMPLE_INTERVAL", "1"))
IDLE_SAMPLE_INTERVAL = float(os.environ.get("IDLE_SAMPLE_INTERVAL", "15"))
IDLE_DB_SYNC_INTERVAL = float(os.environ.get("IDLE_DB_SYNC_INTERVAL", "900"))
DISK_USAGE_INTERVAL = float(os.environ.get("DISK_USAGE_INTERVAL", "60"))
DRIVE_TEMP_INTERVAL = float(os.environ.get("DRIVE_TEMP_INTERVAL", "60"))
AUTOMATION_INTERVAL = float(os.environ.get("AUTOMATION_INTERVAL", "15"))
SPEEDTEST_PATH = os.environ.get(
    "SPEEDTEST_PATH",
    "/mnt/ssd1_system/Other/Speed-test/speedtest.jsonl",
)
SMART_PATH = os.environ.get(
    "SMART_PATH",
    "/mnt/ssd1_system/Other/Smart-test",
)
HISTORY_FLUSH_SECONDS = 5
