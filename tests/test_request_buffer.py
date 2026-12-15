"""Offline tests for QuadCortex.request()'s reply buffer and _await_scene's retry.

`request()` consumes its reply from the shared `_pending` buffer and must leave
everything else exactly once. It used to rebuild the buffer as
`keep + [t for t in _pending if t is not (cmd, obj, raw, pb)]` — a fresh tuple is
never `is` an element, so the WHOLE buffer was re-appended after `keep` and it
doubled on every reply. Scene-by-scene writes (two requests per scene) then
slowed to a halt on a QC Mini: 1.4 s, 12 s, then over five minutes per param.
Runs against the shared fake device. No device needed.
"""
import os
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from qc_mcp import protocol as P  # noqa: E402
from qc_mcp import transport as T  # noqa: E402
from fakedevice import FakeQuadCortex  # noqa: E402

SCENE = P.NAME_TO_CMD["Scene"]
GRID = P.NAME_TO_CMD["Grid"]


def _qc():
    """A QuadCortex with no device: only _await_scene's retry tests use it,
    and they replace read_state, so nothing reaches a transport."""
    qc = T.QuadCortex.__new__(T.QuadCortex)
    qc._io_lock = threading.RLock()
    return qc


def _device():
    fake = FakeQuadCortex()
    qc = T.QuadCortex(io=fake)
    qc.open()
    return fake, qc


def _scene_read(qc):
    return P.message_class("Scene")(action=P.ACTION["READ"], request_id=qc.next_request_id())


def _push_echoes(fake, ids):
    """Unrelated frames (Grid echoes) that are not the reply anybody waits for."""
    for n in ids:
        fake.push("Grid", action=P.ACTION["UPDATE"], request_id=n)


def _buffered_ids(qc):
    return [(cmd, obj.request_id) for cmd, obj, _raw, _pb in qc._pending]


def test_reply_is_consumed_and_the_rest_kept_once():
    fake, qc = _device()
    _push_echoes(fake, range(1, 3))

    def answer(m):                                    # the reply lands mid-buffer
        fake.reply(m, selected_scene=3)
        _push_echoes(fake, range(3, 6))
    fake.on("Scene", answer)
    _cmd, obj, _raw = qc.request("Scene", _scene_read(qc), timeout_ms=500)
    assert obj.selected_scene == 3
    assert _buffered_ids(qc) == [(GRID, n) for n in range(1, 6)], _buffered_ids(qc)


def test_buffer_does_not_grow_over_many_requests():
    fake, qc = _device()
    _push_echoes(fake, range(1, 4))                  # stale frames already queued
    fake.on("Scene", lambda m: fake.reply(m, selected_scene=0))
    for _ in range(20):
        qc.request("Scene", _scene_read(qc), timeout_ms=500)
    assert len(qc._pending) == 3, len(qc._pending)   # was 3 * 2**20 before the fix


def test_await_scene_retries_a_slow_read_instead_of_raising():
    qc = _qc()
    calls = []

    def read_state(cmd, timeout_ms=600, strict=False):
        calls.append(cmd)
        if len(calls) < 3:
            raise T.QCError("no response to Scene within %dms" % timeout_ms)
        return P.message_class("Scene")(selected_scene=2)
    qc.read_state = read_state
    assert qc._await_scene(2, timeout_s=2.0) is True
    assert len(calls) == 3, calls


def test_await_scene_gives_up_with_false_not_an_exception():
    qc = _qc()

    def read_state(cmd, timeout_ms=600, strict=False):
        raise T.QCError("no response")
    qc.read_state = read_state
    assert qc._await_scene(1, timeout_s=0.3) is False

def test_a_push_of_the_same_kind_is_left_for_the_listener():
    """A frame of the kind we wait for, sent by the device on its own (request_id 0) while the
    request is pending, is not our reply: it stays in the buffer for whoever follows the device."""
    fake, qc = _device()

    def answer(m):
        fake.push("Scene", action=P.ACTION["UPDATE"], selected_scene=5)
        fake.reply(m, selected_scene=3)
    fake.on("Scene", answer)
    _cmd, obj, _raw = qc.request("Scene", _scene_read(qc), timeout_ms=500)
    assert obj.selected_scene == 3
    assert [(c, o.selected_scene) for c, o, _r, _p in qc._pending] == [(SCENE, 5)]


def test_a_push_used_as_the_fallback_reply_is_not_left_too():
    """No frame with our id: the device's own frame of that kind is the fallback reply, and then
    it is not also left in the buffer."""
    fake, qc = _device()
    fake.push("Scene", action=P.ACTION["UPDATE"], selected_scene=5)
    _cmd, obj, _raw = qc.request("Scene", _scene_read(qc), timeout_ms=200)
    assert obj.selected_scene == 5
    assert qc._pending == []


if __name__ == "__main__":
    fns = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    ok = 0
    for name, fn in fns:
        try:
            fn()
            print("  ok   %s" % name)
            ok += 1
        except AssertionError as e:
            print("  FAIL %s: %s" % (name, e))
        except Exception as e:
            print("  ERR  %s: %s: %s" % (name, type(e).__name__, e))
    print("%d/%d passed" % (ok, len(fns)))
    sys.exit(0 if ok == len(fns) else 1)
