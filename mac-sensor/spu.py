"""Read the motion sensor inside Apple Silicon MacBooks (accelerometer + gyroscope).

The sensor is an undocumented IMU behind AppleSPUHIDDevice in the IOKit registry
(vendor usage page 0xFF00: usage 3 = accelerometer, usage 9 = gyroscope).
Each 22-byte HID report holds little-endian int32 x, y, z at byte offset 6 in Q16
(raw / 65536 = g for the accelerometer, deg/s for the gyroscope).

The access path follows olvvier/apple-silicon-accelerometer (MIT) and the
kt-imu helper in ds-kimi/keytremor (MIT). There is no public API for this,
so a macOS update can break it at any time.

Run `python3 spu.py` to check whether your Mac can read the sensor.
"""

from __future__ import annotations

import collections
import ctypes
import ctypes.util
import os
import struct
import threading
import time

PAGE_VENDOR = 0xFF00
USAGE_ACCEL = 3
USAGE_GYRO = 9
REPORT_LEN = 22
DATA_OFF = 6
SCALE = 65536.0
REPORT_INTERVAL_US = 1000
REPORT_BUF_SZ = 4096

CF_UTF8 = 0x08000100
CF_SINT32 = 3
CF_SINT64 = 4

# CoreGraphics event types, for ignoring spikes caused by the keyboard or trackpad
_CG_STATE_HID = 1
_CG_KEY_DOWN = 10
_CG_LEFT_DOWN = 1
_CG_RIGHT_DOWN = 3
_CG_OTHER_DOWN = 25

_REPORT_CB = ctypes.CFUNCTYPE(
    None, ctypes.c_void_p, ctypes.c_int32, ctypes.c_void_p, ctypes.c_int32,
    ctypes.c_uint32, ctypes.c_void_p, ctypes.c_long, ctypes.c_uint64)


class _Libs:
    """IOKit / CoreFoundation bindings, loaded on first use."""

    _inst = None

    @classmethod
    def get(cls) -> "_Libs":
        if cls._inst is None:
            cls._inst = cls()
        return cls._inst

    def __init__(self) -> None:
        io = ctypes.cdll.LoadLibrary(ctypes.util.find_library("IOKit"))
        cf = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreFoundation"))
        libc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("c"))
        self.io, self.cf, self.libc = io, cf, libc

        u32, vp = ctypes.c_uint32, ctypes.c_void_p
        io.IOServiceMatching.restype = vp
        io.IOServiceMatching.argtypes = [ctypes.c_char_p]
        io.IOServiceGetMatchingServices.restype = ctypes.c_int32
        io.IOServiceGetMatchingServices.argtypes = [u32, vp, ctypes.POINTER(u32)]
        io.IOIteratorNext.restype = u32
        io.IOIteratorNext.argtypes = [u32]
        io.IOObjectRelease.restype = ctypes.c_int32
        io.IOObjectRelease.argtypes = [u32]
        io.IORegistryEntryCreateCFProperty.restype = vp
        io.IORegistryEntryCreateCFProperty.argtypes = [u32, vp, vp, u32]
        io.IORegistryEntrySetCFProperty.restype = ctypes.c_int32
        io.IORegistryEntrySetCFProperty.argtypes = [u32, vp, vp]
        io.IOHIDDeviceCreate.restype = vp
        io.IOHIDDeviceCreate.argtypes = [vp, u32]
        io.IOHIDDeviceOpen.restype = ctypes.c_int32
        io.IOHIDDeviceOpen.argtypes = [vp, u32]
        io.IOHIDDeviceClose.restype = ctypes.c_int32
        io.IOHIDDeviceClose.argtypes = [vp, u32]
        io.IOHIDDeviceRegisterInputReportWithTimeStampCallback.restype = None
        io.IOHIDDeviceRegisterInputReportWithTimeStampCallback.argtypes = [
            vp, vp, ctypes.c_long, vp, vp]
        io.IOHIDDeviceScheduleWithRunLoop.restype = None
        io.IOHIDDeviceScheduleWithRunLoop.argtypes = [vp, vp, vp]

        cf.CFStringCreateWithCString.restype = vp
        cf.CFStringCreateWithCString.argtypes = [vp, ctypes.c_char_p, u32]
        cf.CFNumberCreate.restype = vp
        cf.CFNumberCreate.argtypes = [vp, ctypes.c_int, vp]
        cf.CFNumberGetValue.restype = ctypes.c_bool
        cf.CFNumberGetValue.argtypes = [vp, ctypes.c_int, vp]
        cf.CFGetTypeID.restype = ctypes.c_ulong
        cf.CFGetTypeID.argtypes = [vp]
        cf.CFNumberGetTypeID.restype = ctypes.c_ulong
        cf.CFNumberGetTypeID.argtypes = []
        cf.CFRelease.restype = None
        cf.CFRelease.argtypes = [vp]
        cf.CFRunLoopGetCurrent.restype = vp
        cf.CFRunLoopGetCurrent.argtypes = []
        cf.CFRunLoopRunInMode.restype = ctypes.c_int32
        cf.CFRunLoopRunInMode.argtypes = [vp, ctypes.c_double, ctypes.c_bool]
        self.kCFAllocatorDefault = vp.in_dll(cf, "kCFAllocatorDefault")
        self.kCFRunLoopDefaultMode = vp.in_dll(cf, "kCFRunLoopDefaultMode")
        self.num_type = cf.CFNumberGetTypeID()

        class _TB(ctypes.Structure):
            _fields_ = [("numer", u32), ("denom", u32)]

        libc.mach_timebase_info.restype = ctypes.c_int
        libc.mach_timebase_info.argtypes = [ctypes.POINTER(_TB)]
        libc.mach_absolute_time.restype = ctypes.c_uint64
        libc.mach_absolute_time.argtypes = []
        tb = _TB()
        libc.mach_timebase_info(ctypes.byref(tb))
        self.tick_s = tb.numer / tb.denom * 1e-9

        self.cg = None
        path = ctypes.util.find_library("CoreGraphics")
        if path:
            try:
                cg = ctypes.cdll.LoadLibrary(path)
                cg.CGEventSourceSecondsSinceLastEventType.restype = ctypes.c_double
                cg.CGEventSourceSecondsSinceLastEventType.argtypes = [ctypes.c_int32, u32]
                self.cg = cg
            except (OSError, AttributeError):
                self.cg = None

    def cfstr(self, s: str):
        return self.cf.CFStringCreateWithCString(None, s.encode(), CF_UTF8)

    def cfnum32(self, v: int):
        val = ctypes.c_int32(v)
        return self.cf.CFNumberCreate(None, CF_SINT32, ctypes.byref(val))

    def prop_int(self, svc: int, key: str):
        k = self.cfstr(key)
        ref = self.io.IORegistryEntryCreateCFProperty(svc, k, None, 0)
        self.cf.CFRelease(k)
        if not ref:
            return None
        out = None
        if self.cf.CFGetTypeID(ref) == self.num_type:
            v = ctypes.c_int64()
            if self.cf.CFNumberGetValue(ref, CF_SINT64, ctypes.byref(v)):
                out = v.value
        self.cf.CFRelease(ref)
        return out

    def services(self, name: bytes) -> list:
        it = ctypes.c_uint32()
        if self.io.IOServiceGetMatchingServices(0, self.io.IOServiceMatching(name), ctypes.byref(it)) != 0:
            return []
        out = []
        while True:
            s = self.io.IOIteratorNext(it.value)
            if not s:
                break
            out.append(s)
        self.io.IOObjectRelease(it.value)
        return out

    def now(self) -> float:
        return self.libc.mach_absolute_time() * self.tick_s


def now() -> float:
    """Current time on the same clock as the sensor timestamps (seconds)."""
    return _Libs.get().now()


def seconds_since_input() -> float:
    """Seconds since the last key press or click/trackpad tap (public API, no permission).

    Used to ignore vibrations that come from typing or clicking.
    Returns a large number if unavailable.
    """
    cg = _Libs.get().cg
    if cg is None:
        return 1e9
    f = cg.CGEventSourceSecondsSinceLastEventType
    return min(f(_CG_STATE_HID, t) for t in (_CG_KEY_DOWN, _CG_LEFT_DOWN, _CG_RIGHT_DOWN, _CG_OTHER_DOWN))


def list_devices() -> list:
    """[(usage_page, usage)] for every AppleSPUHIDDevice. No root needed."""
    L = _Libs.get()
    out = []
    for s in L.services(b"AppleSPUHIDDevice"):
        out.append((L.prop_int(s, "PrimaryUsagePage"), L.prop_int(s, "PrimaryUsage")))
        L.io.IOObjectRelease(s)
    return out


def hex32(kr: int) -> str:
    return "0x%08x" % (kr & 0xFFFFFFFF)


class MotionSensor:
    """Streams accelerometer and gyroscope samples on a background thread.

    Samples land in `self.accel` and `self.gyro` (deques of (t, x, y, z)),
    t in seconds (mach_absolute_time), accel in g, gyro in deg/s.
    Call `drain()` to take everything collected so far.
    """

    def __init__(self, gyro: bool = True) -> None:
        self.want_gyro = gyro
        self.accel: collections.deque = collections.deque(maxlen=20000)
        self.gyro: collections.deque = collections.deque(maxlen=20000)
        self.status: dict = {}
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread = None
        self._keep = []

    # -- lifecycle -------------------------------------------------------
    def start(self, timeout: float = 3.0) -> dict:
        self._thread = threading.Thread(target=self._run, name="spu-reader", daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        if not self.status.get("accel_open"):
            raise RuntimeError(
                "could not open the motion sensor: %s" % self.status.get("accel_error", "unknown"))
        return self.status

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()

    def drain(self):
        """Return (accel_rows, gyro_rows) collected since the last call."""
        a, g = [], []
        q = self.accel
        while q:
            a.append(q.popleft())
        q = self.gyro
        while q:
            g.append(q.popleft())
        return a, g

    # -- reader thread ---------------------------------------------------
    def _wake_drivers(self) -> list:
        L = _Libs.get()
        results = []
        for svc in L.services(b"AppleSPUHIDDriver"):
            for k, v in (("SensorPropertyReportingState", 1),
                         ("SensorPropertyPowerState", 1),
                         ("ReportInterval", REPORT_INTERVAL_US)):
                ks, vs = L.cfstr(k), L.cfnum32(v)
                results.append(L.io.IORegistryEntrySetCFProperty(svc, ks, vs))
                L.cf.CFRelease(ks)
                L.cf.CFRelease(vs)
            L.io.IOObjectRelease(svc)
        return results

    def _make_cb(self, sink: collections.deque):
        L = _Libs.get()
        tick = L.tick_s
        mach_now = L.libc.mach_absolute_time
        unpack = struct.Struct("<iii").unpack_from
        string_at = ctypes.string_at
        append = sink.append

        def cb(ctx, result, sender, rtype, rid, report, length, ts):
            if length != REPORT_LEN or not report:
                return
            try:
                x, y, z = unpack(string_at(report, REPORT_LEN), DATA_OFF)
                t = (ts or mach_now()) * tick
                append((t, x / SCALE, y / SCALE, z / SCALE))
            except Exception:
                pass

        return _REPORT_CB(cb)

    def _open(self, svc: int, cb) -> tuple:
        L = _Libs.get()
        dev = L.io.IOHIDDeviceCreate(L.kCFAllocatorDefault, svc)
        if not dev:
            return False, "IOHIDDeviceCreate failed"
        kr = L.io.IOHIDDeviceOpen(dev, 0)
        if kr != 0:
            return False, "IOHIDDeviceOpen %s" % hex32(kr)
        buf = (ctypes.c_uint8 * REPORT_BUF_SZ)()
        self._keep += [buf, cb, dev]
        L.io.IOHIDDeviceRegisterInputReportWithTimeStampCallback(
            dev, ctypes.addressof(buf), REPORT_BUF_SZ, ctypes.cast(cb, ctypes.c_void_p), None)
        L.io.IOHIDDeviceScheduleWithRunLoop(dev, L.cf.CFRunLoopGetCurrent(), L.kCFRunLoopDefaultMode)
        return True, ""

    def _run(self) -> None:
        try:
            L = _Libs.get()
            wake = self._wake_drivers()
            self.status["uid"] = os.geteuid()
            self.status["wake"] = [hex32(k) for k in wake]
            targets = {USAGE_ACCEL: ("accel", self.accel)}
            if self.want_gyro:
                targets[USAGE_GYRO] = ("gyro", self.gyro)
            for svc in L.services(b"AppleSPUHIDDevice"):
                page = L.prop_int(svc, "PrimaryUsagePage")
                usage = L.prop_int(svc, "PrimaryUsage")
                if page == PAGE_VENDOR and usage in targets and not self.status.get(targets[usage][0] + "_open"):
                    name, sink = targets[usage]
                    ok, err = self._open(svc, self._make_cb(sink))
                    self.status[name + "_open"] = ok
                    if not ok:
                        self.status[name + "_error"] = err
                L.io.IOObjectRelease(svc)
            for name in ("accel", "gyro") if self.want_gyro else ("accel",):
                if name + "_open" not in self.status:
                    self.status[name + "_open"] = False
                    self.status[name + "_error"] = "device not found"
        except Exception as e:  # report instead of dying silently
            self.status["accel_open"] = False
            self.status["accel_error"] = repr(e)
            self._ready.set()
            return
        self._ready.set()
        mode = L.kCFRunLoopDefaultMode
        while not self._stop.is_set():
            L.cf.CFRunLoopRunInMode(mode, 0.25, False)


def _probe(seconds: float = 2.0) -> int:
    print("uid:", os.geteuid())
    devs = list_devices()
    print("SPU devices:", ", ".join("page=0x%04x usage=%s" % (p or 0, u) for p, u in devs) or "none")
    s = MotionSensor(gyro=True)
    try:
        st = s.start()
    except RuntimeError as e:
        print("OPEN FAILED:", e)
        print("status:", s.status)
        return 2
    print("status:", st)
    time.sleep(seconds)
    a, g = s.drain()
    s.stop()
    for name, rows in (("accel", a), ("gyro", g)):
        if len(rows) < 2:
            print("%s: %d samples" % (name, len(rows)))
            continue
        span = rows[-1][0] - rows[0][0]
        rate = (len(rows) - 1) / span if span > 0 else 0
        mx = sum(r[1] for r in rows) / len(rows)
        my = sum(r[2] for r in rows) / len(rows)
        mz = sum(r[3] for r in rows) / len(rows)
        print("%s: %d samples, %.0f Hz, mean=(%.3f, %.3f, %.3f)" % (name, len(rows), rate, mx, my, mz))
    print("since last key/click: %.2f s" % seconds_since_input())
    return 0


if __name__ == "__main__":
    raise SystemExit(_probe())
