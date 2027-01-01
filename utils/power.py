import ctypes

from ctypes import wintypes
lazy from subprocess import Popen


class PowerThrottling(ctypes.Structure):
    _fields_ = [
        ("version", wintypes.DWORD),
        ("control_mask", wintypes.DWORD),
        ("state_mask", wintypes.DWORD),
    ]


def leave_efficiency_mode(process: Popen | None = None) -> None:
    """Windows can put Charlotte into efficiency mode when it is minimized, which makes everything
    run much slower. This opts out the current process, or `process` when one is given. A child
    process such as ffmpeg needs its own call because it does not inherit the setting."""
    process_power_throttling = 4
    execution_speed = 1
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    handle = int(process._handle) if process else kernel32.GetCurrentProcess()
    kernel32.SetProcessInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    # Turns the throttling off by setting the execution speed flag in the control mask but not in
    # the state mask.
    wanted = PowerThrottling(version=1, control_mask=execution_speed, state_mask=0)
    kernel32.SetProcessInformation(
        handle,
        process_power_throttling,
        ctypes.byref(wanted),
        ctypes.sizeof(wanted),
    )
