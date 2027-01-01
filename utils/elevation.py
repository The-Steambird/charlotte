import ctypes
import subprocess
import sys

from pathlib import Path


def is_admin() -> bool:
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def relaunch_as_admin(extra: list[str]) -> bool:
    """Runs this command again as admin in its own console window. Returns False if that fails, such
    as when the UAC prompt was declined. From source, sys.executable is Python, so the script's path
    has to be the first argument."""
    args = sys.argv[1:] if getattr(sys, "frozen", False) else sys.argv
    params = subprocess.list2cmdline([*args, *extra])
    show_normal = 1
    result = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", sys.executable, params, str(Path.cwd()), show_normal
    )
    return result > 32
