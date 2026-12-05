"""Bounded input report buffering shared by the direct HID backends."""
from collections import deque
import threading
import time

from .protocol import FLAG_FIRST

# Match the bridge queue's headroom. Directory dumps stream thousands of
# reports, but callers drain each batch while the transfer is in progress.
_RX_CAP = 20_000


class HIDReportBuffer:
    def __init__(self):
        self._reports = deque(maxlen=_RX_CAP)
        self._lock = threading.Lock()
        self._needs_start = False

    def append(self, report_id, data):
        with self._lock:
            if len(self._reports) == self._reports.maxlen:
                self._needs_start = True
            self._reports.append((report_id, data))

    def read_reports(self, timeout):
        if timeout:
            time.sleep(timeout)
        with self._lock:
            if self._needs_start:
                # After eviction, the next report must start a message. The
                # consumer may still hold a fragment from a previous drain.
                while self._reports:
                    data = self._reports[0][1]
                    if len(data) >= 3 and data[2] & FLAG_FIRST:
                        self._needs_start = False
                        break
                    self._reports.popleft()
            out = list(self._reports)
            self._reports.clear()
        return out
