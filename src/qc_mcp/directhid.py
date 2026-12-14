"""Bound the standalone direct client's waits on native HID calls."""

from concurrent.futures import Future, TimeoutError
from queue import Queue
from threading import Thread


class DirectHID:
    # Windows and Linux already give a single output report up to two seconds.
    TIMEOUT = 2.5

    def __init__(self, hid):
        self._hid = hid
        self.BENIGN_WRITE_CODES = getattr(hid, "BENIGN_WRITE_CODES", frozenset({0}))
        self._calls = Queue()
        self._closing = None
        Thread(target=self._run, name="qc-direct-hid", daemon=True).start()

    def _run(self):
        while True:
            future, call, args, kwargs = self._calls.get()
            closing = future is self._closing
            if future.set_running_or_notify_cancel():
                try:
                    result = call(*args, **kwargs)
                except Exception as exc:
                    future.set_exception(exc)
                else:
                    future.set_result(result)
                    if closing:
                        return

    def _call(self, call, *args, **kwargs):
        future = Future()
        self._calls.put((future, call, args, kwargs))
        try:
            return future.result(timeout=self.TIMEOUT)
        except TimeoutError:
            future.cancel()
            raise TimeoutError(f"native HID {call.__name__} timed out") from None

    def open(self):
        return self._call(self._hid.open)

    @property
    def device_id(self):
        return getattr(self._hid, "device_id", None)

    def set_report(self, report_id, data, include_id=False):
        return self._call(self._hid.set_report, report_id, data, include_id=include_id)

    def read_reports(self, timeout=0.1):
        # All three direct backends read on their own thread. This method only
        # waits for the specified interval and drains the captured reports.
        return self._hid.read_reports(timeout)

    @property
    def released(self):
        return (self._closing is not None and self._closing.done()
                and self._closing.exception() is None)

    def close(self):
        # Keep a close pending behind a native call that outlived its caller.
        # The handle can only be released once that call has returned.
        if self._closing is None or (self._closing.done() and not self.released):
            self._closing = Future()
            self._calls.put((self._closing, self._hid.close, (), {}))
        self._closing.result(timeout=self.TIMEOUT)
