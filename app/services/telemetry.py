import ctypes
import os
import shutil
import time

import httpx

import config

backend_inflight: dict[str, int] = {url: 0 for url in config.BACKEND_URLS}
backend_unhealthy_until: dict[str, float] = {}
backend_status: dict[str, dict] = {
    url: {"url": url, "healthy": True, "latency_ms": None, "last_error": None}
    for url in config.BACKEND_URLS
}

if os.name == "nt":
    from ctypes import wintypes

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]


def _data_dir() -> str:
    return os.environ.get("DATA_DIR", str(config.DATA_DIR))


def backend_headers() -> dict[str, str]:
    if config.ENGINE_MODE == "vllm" and config.VLLM_API_KEY:
        return {"Authorization": f"Bearer {config.VLLM_API_KEY}"}
    return {}


def select_backend() -> str:
    now = time.time()
    healthy = [u for u in config.BACKEND_URLS if backend_unhealthy_until.get(u, 0.0) <= now]
    candidates = healthy if healthy else config.BACKEND_URLS
    return min(candidates, key=lambda u: backend_inflight.get(u, 0))


def ordered_backends() -> list[str]:
    now = time.time()
    healthy = sorted(
        [u for u in config.BACKEND_URLS if backend_unhealthy_until.get(u, 0.0) <= now],
        key=lambda u: backend_inflight.get(u, 0),
    )
    unhealthy = [u for u in config.BACKEND_URLS if u not in healthy]
    return healthy + unhealthy


def mark_backend_unhealthy(url: str, reason: str | None = None) -> None:
    if len(config.BACKEND_URLS) > 1:
        backend_unhealthy_until[url] = time.time() + 10.0
    if url in backend_status:
        backend_status[url]["healthy"] = False
        backend_status[url]["last_error"] = reason[:160] if reason else "Unreachable"


def mark_backend_healthy(url: str, latency_ms: int | None = None) -> None:
    backend_unhealthy_until.pop(url, None)
    if url in backend_status:
        backend_status[url]["healthy"] = True
        backend_status[url]["last_error"] = None
        if latency_ms is not None:
            backend_status[url]["latency_ms"] = latency_ms


async def probe_backends(http_client: httpx.AsyncClient) -> None:
    probe_path = "/v1/models" if config.ENGINE_MODE == "vllm" else "/api/tags"
    for url in config.BACKEND_URLS:
        started = time.perf_counter()
        try:
            resp = await http_client.get(f"{url}{probe_path}", headers=backend_headers(), timeout=4.0)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            if resp.status_code < 500:
                mark_backend_healthy(url, latency_ms=elapsed_ms)
            else:
                mark_backend_unhealthy(url, f"HTTP {resp.status_code}")
        except Exception as exc:
            mark_backend_unhealthy(url, str(exc))


def get_backend_cluster_snapshot() -> list[dict]:
    now = time.time()
    out: list[dict] = []
    for idx, url in enumerate(config.BACKEND_URLS, start=1):
        st = backend_status.get(url, {})
        unhealthy = backend_unhealthy_until.get(url, 0.0) > now
        out.append(
            {
                "node": f"Node {idx}",
                "url": url,
                "healthy": not unhealthy and bool(st.get("healthy", True)),
                "inflight": backend_inflight.get(url, 0),
                "latency_ms": st.get("latency_ms"),
                "last_error": st.get("last_error"),
            }
        )
    return out


def read_cpu_times() -> tuple[int, int]:
    if os.name == "nt":
        try:
            idle_ft, kernel_ft, user_ft = _FILETIME(), _FILETIME(), _FILETIME()
            if ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle_ft), ctypes.byref(kernel_ft), ctypes.byref(user_ft)):
                idle = (idle_ft.dwHighDateTime << 32) | idle_ft.dwLowDateTime
                kernel = (kernel_ft.dwHighDateTime << 32) | kernel_ft.dwLowDateTime
                user = (user_ft.dwHighDateTime << 32) | user_ft.dwLowDateTime
                return kernel + user, idle
        except Exception:
            pass
        return 0, 0
    try:
        with open("/proc/stat", "r", encoding="utf-8") as f:
            parts = f.readline().split()
        if parts and parts[0] == "cpu":
            vals = [int(x) for x in parts[1:9]]
            return sum(vals), vals[3] + (vals[4] if len(vals) > 4 else 0)
    except Exception:
        pass
    return 0, 0


def read_memory_stats() -> tuple[float, float, float]:
    if os.name == "nt":
        try:
            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                total_gb = round(stat.ullTotalPhys / (1024**3), 2)
                avail_gb = stat.ullAvailPhys / (1024**3)
                return total_gb, round((stat.ullTotalPhys / (1024**3)) - avail_gb, 2), float(stat.dwMemoryLoad)
        except Exception:
            pass
        return 0.0, 0.0, 0.0
    mem_total_kb, mem_avail_kb = 0, 0
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    mem_total_kb = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    mem_avail_kb = int(line.split()[1])
    except Exception:
        pass
    total_gb = round(mem_total_kb / (1024**2), 2) if mem_total_kb else 0.0
    used_gb = round((mem_total_kb - mem_avail_kb) / (1024**2), 2) if mem_total_kb else 0.0
    pct = round(((mem_total_kb - mem_avail_kb) / mem_total_kb) * 100, 1) if mem_total_kb else 0.0
    return total_gb, used_gb, pct


def read_disk_snapshot() -> dict:
    disk = shutil.disk_usage(_data_dir())
    return {
        "total_gb": round(disk.total / (1024**3), 2),
        "free_gb": round(disk.free / (1024**3), 2),
        "percent": round(((disk.total - disk.free) / disk.total) * 100, 1) if disk.total else 0.0,
    }


def read_system_metrics(cpu_percent: float | None = None, disk_cache: dict | None = None) -> dict:
    ram_total_gb, ram_used_gb, ram_pct = read_memory_stats()
    d = disk_cache if disk_cache is not None else read_disk_snapshot()
    try:
        load_1m = round(os.getloadavg()[0], 2)
    except Exception:
        load_1m = 0.0
    healthy_count = sum(1 for item in get_backend_cluster_snapshot() if item["healthy"])
    metrics = {
        "cpu_cores": os.cpu_count() or 1,
        "cpu_load_1m": load_1m,
        "ram_total_gb": ram_total_gb,
        "ram_used_gb": ram_used_gb,
        "ram_percent": ram_pct,
        "disk_total_gb": d["total_gb"],
        "disk_free_gb": d["free_gb"],
        "disk_percent": d["percent"],
        "engine_mode": config.ENGINE_MODE,
        "backend_nodes": len(config.BACKEND_URLS),
        "healthy_nodes": healthy_count,
    }
    if cpu_percent is not None:
        metrics["cpu_percent"] = cpu_percent
    return metrics
