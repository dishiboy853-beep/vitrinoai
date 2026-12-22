"""Server resurslari va "yengil rejim" qarori."""
from __future__ import annotations

import os
import platform
import shutil
import sys
from typing import Any

import psutil

from ..config import settings
from ..core import get_setting

LIGHT_MODE_RAM_GB = 12.0


def ram_total_gb() -> float:
    return psutil.virtual_memory().total / (1024 ** 3)


def light_mode() -> bool:
    forced = get_setting("light_mode_forced")
    if forced is not None:
        return bool(forced)
    return ram_total_gb() < LIGHT_MODE_RAM_GB


def snapshot() -> dict[str, Any]:
    vm = psutil.virtual_memory()
    data_dir = settings().data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    du = shutil.disk_usage(data_dir)
    try:
        load = os.getloadavg()
    except (AttributeError, OSError):
        load = None
    proc = psutil.Process()
    return {
        "cpu_percent": psutil.cpu_percent(interval=0.2),
        "cpu_count": psutil.cpu_count(logical=True),
        "load_avg": list(load) if load else None,
        "ram_total_gb": round(vm.total / 1024 ** 3, 2),
        "ram_used_gb": round((vm.total - vm.available) / 1024 ** 3, 2),
        "ram_percent": vm.percent,
        "disk_total_gb": round(du.total / 1024 ** 3, 1),
        "disk_free_gb": round(du.free / 1024 ** 3, 1),
        "disk_percent": round((du.used / du.total) * 100, 1),
        "process_rss_mb": round(proc.memory_info().rss / 1024 ** 2, 1),
        "light_mode": light_mode(),
        "light_mode_forced": get_setting("light_mode_forced"),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
    }
