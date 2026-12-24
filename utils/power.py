import ctypes

from ctypes import wintypes


class PowerThrottling(ctypes.Structure):
    _fields_ = [
        ("version", wintypes.DWORD),
        ("control_mask", wintypes.DWORD),
        ("state_mask", wintypes.DWORD),
    ]


def leave_efficiency_mode() -> None:
    """Windows can run a process without a window in front in its efficiency mode, and a name card
    then takes nearly twice as long to draw. A Windows too old to know the setting refuses the call
    and changes nothing."""
    process_power_throttling, execution_speed = 4, 1
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.SetProcessInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    # Naming the speed in the control mask but not in the state mask turns the throttling off.
    wanted = PowerThrottling(version=1, control_mask=execution_speed, state_mask=0)
    kernel32.SetProcessInformation(
        kernel32.GetCurrentProcess(),
        process_power_throttling,
        ctypes.byref(wanted),
        ctypes.sizeof(wanted),
    )
