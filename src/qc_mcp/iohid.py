"""Direct IOKit IOHIDManager transport (ctypes), replicating how Cortex Control
talks to the Quad Cortex. Avoids hidapi's report-buffer quirks and lets us
control open options + input-report callbacks exactly like the app."""
from __future__ import annotations
import ctypes
import ctypes.util
import struct
import threading
import time

from .backend import QC_VID, device_ids, not_found_error

CF = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
IOKit = ctypes.CDLL(ctypes.util.find_library("IOKit"))

VoidP = ctypes.c_void_p
CFIndex = ctypes.c_long

# CoreFoundation
CF.CFRetain.argtypes = [VoidP]
CF.CFRetain.restype = VoidP
CF.CFRelease.argtypes = [VoidP]
CF.CFStringCreateWithCString.restype = VoidP
CF.CFStringCreateWithCString.argtypes = [VoidP, ctypes.c_char_p, ctypes.c_uint32]
CF.CFNumberCreate.restype = VoidP
CF.CFNumberCreate.argtypes = [VoidP, ctypes.c_int, VoidP]
CF.CFNumberGetValue.restype = ctypes.c_bool
CF.CFNumberGetValue.argtypes = [VoidP, ctypes.c_int, VoidP]
CF.CFDictionaryCreate.restype = VoidP
CF.CFDictionaryCreate.argtypes = [VoidP, VoidP, VoidP, CFIndex, VoidP, VoidP]
CF.CFSetGetCount.restype = CFIndex
CF.CFSetGetCount.argtypes = [VoidP]
CF.CFSetGetValues.argtypes = [VoidP, VoidP]
CF.CFRunLoopGetCurrent.restype = VoidP
CF.CFRunLoopRunInMode.restype = ctypes.c_int32
CF.CFRunLoopRunInMode.argtypes = [VoidP, ctypes.c_double, ctypes.c_bool]

kCFStringEncodingUTF8 = 0x08000100
kCFNumberSInt32Type = 3
kCFTypeDictionaryKeyCallBacks = VoidP.in_dll(CF, "kCFTypeDictionaryKeyCallBacks")
kCFTypeDictionaryValueCallBacks = VoidP.in_dll(CF, "kCFTypeDictionaryValueCallBacks")
kCFRunLoopDefaultMode = VoidP.in_dll(CF, "kCFRunLoopDefaultMode")
kCFRunLoopRunFinished = 1

# IOKit HID
IOKit.IOHIDManagerCreate.restype = VoidP
IOKit.IOHIDManagerCreate.argtypes = [VoidP, ctypes.c_uint32]
IOKit.IOHIDManagerSetDeviceMatching.argtypes = [VoidP, VoidP]
IOKit.IOHIDManagerOpen.restype = ctypes.c_int
IOKit.IOHIDManagerOpen.argtypes = [VoidP, ctypes.c_uint32]
IOKit.IOHIDManagerClose.restype = ctypes.c_int
IOKit.IOHIDManagerClose.argtypes = [VoidP, ctypes.c_uint32]
IOKit.IOHIDManagerCopyDevices.restype = VoidP
IOKit.IOHIDManagerCopyDevices.argtypes = [VoidP]
IOKit.IOHIDDeviceGetProperty.restype = VoidP
IOKit.IOHIDDeviceGetProperty.argtypes = [VoidP, VoidP]
IOKit.IOHIDDeviceOpen.restype = ctypes.c_int
IOKit.IOHIDDeviceOpen.argtypes = [VoidP, ctypes.c_uint32]
IOKit.IOHIDDeviceClose.restype = ctypes.c_int
IOKit.IOHIDDeviceClose.argtypes = [VoidP, ctypes.c_uint32]
IOKit.IOHIDDeviceSetReport.restype = ctypes.c_int
IOKit.IOHIDDeviceSetReport.argtypes = [VoidP, ctypes.c_int, CFIndex,
                                       ctypes.c_char_p, CFIndex]
IOKit.IOHIDDeviceScheduleWithRunLoop.argtypes = [VoidP, VoidP, VoidP]
IOKit.IOHIDDeviceUnscheduleFromRunLoop.argtypes = [VoidP, VoidP, VoidP]
IOKit.IOHIDDeviceRegisterInputReportCallback.argtypes = [
    VoidP, ctypes.c_char_p, CFIndex, VoidP, VoidP]

kIOHIDReportTypeOutput = 1
kIOHIDOptionsTypeNone = 0
kIOHIDOptionsTypeSeizeDevice = 1

INPUT_CB = ctypes.CFUNCTYPE(None, VoidP, ctypes.c_int, VoidP, ctypes.c_int,
                            ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint8),
                            CFIndex)


def _cfstr(s):
    return CF.CFStringCreateWithCString(None, s.encode(), kCFStringEncodingUTF8)


def _cfnum(n):
    v = ctypes.c_int32(n)
    return CF.CFNumberCreate(None, kCFNumberSInt32Type, ctypes.byref(v))


def _dev_int(dev, key):
    """Read an integer property off an IOHIDDevice (None if it has none)."""
    k = _cfstr(key)
    try:
        ref = IOKit.IOHIDDeviceGetProperty(dev, k)
        if not ref:
            return None
        out = ctypes.c_int32()
        if not CF.CFNumberGetValue(ref, kCFNumberSInt32Type, ctypes.byref(out)):
            return None
        return out.value
    finally:
        CF.CFRelease(k)


class IOHIDTransport:
    #: IOHIDDeviceSetReport returns a benign 0xe0005000 on this device (the
    #: official app ignores it too) and the data is still sent. Anything else is
    #: a real failure — see transport.send().
    BENIGN_WRITE_CODES = frozenset({0, 0xe0005000})

    def __init__(self, vid=QC_VID, pid=None, report_size=128, seize=False):
        self.vid = vid
        #: product ids to accept - the whole family unless the caller pinned one
        self.pids = device_ids(pid)
        #: which one we actually opened; filled in by open()
        self.pid = None
        self.report_size = report_size
        self.seize = seize
        self.mgr = None
        self.dev = None
        self._in_buf = (ctypes.c_uint8 * (report_size + 1))()
        self._cb_ref = None
        self._rx_lock = threading.Lock()
        self._rx = []   # list of (report_id, data) captured by the reader thread
        self._thread = None
        self._ready = threading.Event()
        self._stop = threading.Event()

    def open(self):
        self.mgr = IOKit.IOHIDManagerCreate(None, 0)
        # Match on the vendor alone and pick the product afterwards: a matching
        # dictionary can only demand one ProductID, and the family has several.
        keys = (VoidP * 1)(_cfstr("VendorID"))
        vals = (VoidP * 1)(_cfnum(self.vid))
        match = CF.CFDictionaryCreate(
            None, ctypes.cast(keys, VoidP), ctypes.cast(vals, VoidP), 1,
            ctypes.byref(kCFTypeDictionaryKeyCallBacks),
            ctypes.byref(kCFTypeDictionaryValueCallBacks))
        IOKit.IOHIDManagerSetDeviceMatching(self.mgr, match)
        CF.CFRelease(match)
        CF.CFRelease(keys[0])
        CF.CFRelease(vals[0])
        if IOKit.IOHIDManagerOpen(self.mgr, 0) != 0:
            raise RuntimeError("IOHIDManagerOpen failed")
        devset = IOKit.IOHIDManagerCopyDevices(self.mgr)
        if not devset:
            raise RuntimeError(not_found_error(self.vid, self.pids))
        try:
            n = CF.CFSetGetCount(devset)
            arr = (VoidP * n)()
            CF.CFSetGetValues(devset, ctypes.cast(arr, VoidP))
            # The vendor id also matches unrelated USB audio hardware. Pick
            # our device by PID order, like winhid and the launcher probe.
            ours = [(p, d) for p, d in ((_dev_int(d, "ProductID"), d) for d in arr)
                    if p in self.pids]
            if not ours:
                raise RuntimeError(not_found_error(self.vid, self.pids))
            pid, dev = min(ours, key=lambda t: self.pids.index(t[0]))
            opts = kIOHIDOptionsTypeSeizeDevice if self.seize else kIOHIDOptionsTypeNone
            r = IOKit.IOHIDDeviceOpen(dev, opts)
            if r != 0:
                raise RuntimeError(f"IOHIDDeviceOpen failed 0x{r & 0xffffffff:08x}")
            self.pid, self.dev = pid, CF.CFRetain(dev)
        finally:
            CF.CFRelease(devset)

        def _cb(context, result, sender, rtype, report_id, report_ptr, length):
            data = bytes(bytearray(report_ptr[i] for i in range(length)))
            with self._rx_lock:
                self._rx.append((report_id, data))
        self._cb_ref = INPUT_CB(_cb)

        # Dedicated reader thread runs a CFRunLoop so input reports are never
        # dropped during large device streams.
        self._ready.clear()
        self._stop.clear()

        def _reader():
            runloop = CF.CFRunLoopGetCurrent()
            # buffer must hold the full input report INCLUDING the report-id
            # byte (129 = report id + 128 data); a short buffer truncates chunks.
            IOKit.IOHIDDeviceRegisterInputReportCallback(
                self.dev, ctypes.cast(self._in_buf, ctypes.c_char_p),
                self.report_size + 1, self._cb_ref, None)
            IOKit.IOHIDDeviceScheduleWithRunLoop(
                self.dev, runloop, kCFRunLoopDefaultMode)
            self._ready.set()
            try:
                while not self._stop.is_set():
                    result = CF.CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.2, False)
                    if result == kCFRunLoopRunFinished:
                        break
            finally:
                IOKit.IOHIDDeviceUnscheduleFromRunLoop(
                    self.dev, runloop, kCFRunLoopDefaultMode)
        self._thread = threading.Thread(target=_reader, daemon=True)
        self._thread.start()
        if not self._ready.wait(2.0):
            raise RuntimeError("IOHID input reader did not start")
        return self

    def set_report(self, report_id, data, include_id=False):
        """data = the chunk bytes [chunkLen][flags][payload] (report_size long).

        Refuses a closed device the way the Windows backend does. This is not
        defensive noise: `close()` sets `self.dev = None`, ctypes then passes
        NULL straight to IOHIDDeviceSetReport, and the process dies with
        `EXC_BAD_ACCESS (SIGSEGV) KERN_INVALID_ADDRESS at 0x18` — no traceback,
        no catchable exception, the daemon simply vanishes. It happened on every
        disconnect once close() started sending a Connection frame of its own.
        """
        if self.dev is None:
            raise RuntimeError("write on a closed device")
        buf = bytes(data)
        if include_id:
            buf = bytes([report_id]) + buf
        r = IOKit.IOHIDDeviceSetReport(self.dev, kIOHIDReportTypeOutput,
                                       report_id, buf, len(buf))
        return r & 0xffffffff  # IOReturn is signed, but BENIGN_WRITE_CODES uses hex status bits.

    def read_reports(self, timeout=0.1):
        """Return (and clear) reports captured by the reader thread. `timeout`
        lets callers wait a little for more data to arrive."""
        if timeout:
            time.sleep(timeout)
        with self._rx_lock:
            out = self._rx[:]
            self._rx.clear()
        return out

    def close(self):
        # Stop the reader and WAIT for it, like the Windows backend does: it
        # touches self.dev, so releasing the device under a live thread is the
        # same NULL dereference by another route.
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.5)
            if self._thread.is_alive():
                raise RuntimeError("IOHID input reader is still stopping")
            self._thread = None
        if self.dev:
            opts = kIOHIDOptionsTypeSeizeDevice if self.seize else kIOHIDOptionsTypeNone
            IOKit.IOHIDDeviceClose(self.dev, opts)
            CF.CFRelease(self.dev)
            self.dev = None
        if self.mgr:
            IOKit.IOHIDManagerClose(self.mgr, 0)
            CF.CFRelease(self.mgr)
            self.mgr = None
