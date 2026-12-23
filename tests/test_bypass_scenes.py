"""Per-scene bypass: the message sequence, pinned offline (no device needed).

Captured from Cortex Control's own right-click "Assign to Scenes" on a block's
bypass button, on a QC running CorOS 4.1.0:

    Grid UPDATE preset{chains{row:0, models{column:4,
                              params{index:7, scene_mode:true}}}}      assign
    Grid UPDATE preset{chains{row:0, models{column:4,
                              params{index:7, scene_mode:false}}}}     unassign

`index: 7` on a block whose read returns SEVEN param slots — the bypass control
sits one past the last readable param, and never appears in a read. A 23-slot
delay emits `index: 23`. The index was hardcoded to 4 before this, which is a
real param on anything but a 4-slot block (VOLUME on a Neural Capture, TONE CUT
on UK C30 TopBoost, LOW PASS on Tape Delay) — and that, not anything about
trails, is why per-scene bypass "silently no-op'd on delays".

Verified on hardware across six block types: amp (7 slots), reverb (7), capture
(7), cabsim (22), delay (23), IR loader (25). The cabsim is why the index must
come from the DEVICE read and not the catalog: ModelRepo declares 2 params for
model 12013, the device reports 22.
"""
import os
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from qc_mcp import protocol as P       # noqa: E402
from qc_mcp.transport import QuadCortex, QCError   # noqa: E402


class _Recorder:
    """A QuadCortex that records what it would send, and walks scenes instantly."""
    def __init__(self, by_column, start_scene=0):
        self.sent = []
        self.scenes = []
        self.by_column = by_column          # {column: param slots}; absent = empty slot
        self.active = start_scene           # the scene the player is on

    def set_scene(self, scene):
        self.scenes.append(scene)
        self.active = scene

    def read_scene(self, command, **_):
        assert command == "Scene", command
        return P.message_class("Scene")(selected_scene=self.active)

    def _preset(self):
        bp = P.message_class("Grid")().preset
        ch = bp.chains.add()
        for col in range(max(self.by_column) + 1):
            m = ch.models.add()
            n = self.by_column.get(col)
            if n is None:
                continue                    # hash stays 0: nothing on that square
            m.hash = 1011
            for i in range(n):
                m.params.add().index = i
        flags = bp.bypass.add()
        for col in range(len(ch.models)):
            cb = flags.colBypass.add()
            for _ in range(8):
                cb.sceneBypass.add()
        return bp


def _qc(by_column=None, start_scene=0):
    qc = QuadCortex.__new__(QuadCortex)          # no device, no handshake
    qc._io_lock = threading.RLock()
    rec = _Recorder(by_column or {0: 7}, start_scene)
    qc._request_id = 0
    qc.next_request_id = lambda: 1
    bp = rec._preset()

    def send(cmd, msg):
        rec.sent.append((cmd, msg))
        if msg.preset.bypass:
            cb = msg.preset.bypass[0].colBypass[0]
            bp.bypass[0].colBypass[cb.column].sceneBypass[rec.active].bypass = cb.sceneBypass[0].bypass
        elif msg.preset.chains:
            model = msg.preset.chains[0].models[0]
            bp.bypass[0].colBypass[model.column].sceneMode = model.params[0].scene_mode

    qc.send = send
    qc.get_current_preset = lambda *a, **k: bp
    qc.set_scene = rec.set_scene
    qc.get_setlist_position = lambda: {"folder_key": "f", "position": 0}
    qc.read_state = rec.read_scene
    qc._await_scene = lambda s, **k: True
    return qc, rec


def _grids(rec):
    return [m for c, m in rec.sent if c == "Grid"]


def test_bypass_param_index_is_one_past_the_last_readable_param():
    """A read gives N slots; the bypass lives at N. Hardcoding 4 wrote to a real
    knob on every block that does not happen to have four params."""
    for slots in (7, 22, 23, 25):    # amp/capture, cabsim, delay, IR loader
        qc, _ = _qc({0: slots})
        assert qc.bypass_param_index(0, 0) == slots, slots


def test_missing_block_is_an_error_not_a_guess():
    """Better to refuse than to write a bypass flag at a guessed index."""
    qc, _ = _qc({0: 7})
    try:
        qc.bypass_param_index(0, 5)
    except QCError:
        return
    raise AssertionError("expected QCError for an empty grid position")


def test_per_scene_bypass_assigns_then_writes_each_scene():
    qc, rec = _qc({4: 7})
    pattern = [True, False, True, False, False, True, True, False]
    qc.set_block_bypass(0, 4, scenes=pattern)

    grids = _grids(rec)
    assign = grids[0]
    p = assign.preset.chains[0].models[0].params[0]
    assert assign.preset.chains[0].row == 0
    assert assign.preset.chains[0].models[0].column == 4
    assert (p.index, p.scene_mode) == (7, True), (p.index, p.scene_mode)
    assert not p.param_values, "the assign carries no value"

    writes = grids[1:]
    assert len(writes) == 8, len(writes)
    for want, g in zip(pattern, writes):
        cb = g.preset.bypass[0].colBypass[0]
        assert g.preset.bypass[0].row == 0 and cb.column == 4
        assert len(cb.sceneBypass) == 1, "the app sends ONE flag, for the active scene"
        assert cb.sceneBypass[0].bypass is want
        assert not cb.sceneMode, "sceneMode is not writable — the param assign does it"

    # each scene made active before its write, and the starting scene restored
    assert rec.scenes == [0, 1, 2, 3, 4, 5, 6, 7, 0], rec.scenes


def test_scene_walks_return_to_the_scene_the_player_was_on():
    """Every scene walk used to end on a hardcoded scene A. A player on scene E
    was moved to A without being told, and the next recording ran on the wrong
    scene (QC Mini, 2026-12-15)."""
    walks = {
        "set_block_bypass": lambda qc: qc.set_block_bypass(0, 4, scenes=[True] * 8),
        "set_param_scenes": lambda qc: qc.set_param_scenes(0, 4, 1, [0.5] * 8),
        "set_assigned_param_scenes":
            lambda qc: qc.set_assigned_param_scenes(0, 4, 1, {2: 0.5}),
    }
    for name, walk in walks.items():
        qc, rec = _qc({4: 7}, start_scene=4)
        walk(qc)
        assert rec.active == 4, f"{name} left the unit on scene {'ABCDEFGH'[rec.active]}, not E"


def test_scene_walk_refuses_when_the_active_scene_is_unreadable():
    """No way back means no walk: nothing is written."""
    qc, rec = _qc({4: 7})
    qc.read_state = lambda *a, **k: None
    try:
        qc.set_block_bypass(0, 4, scenes=[True, False])
    except QCError:
        assert not rec.sent and not rec.scenes, (rec.sent, rec.scenes)
        return
    raise AssertionError("expected QCError when the active scene cannot be read")


def test_a_failed_walk_still_returns_to_the_players_scene():
    """A scene switch that is not confirmed raises, but the unit goes back to
    the scene it was on rather than staying wherever the walk stopped."""
    walks = {
        "set_block_bypass": lambda qc: qc.set_block_bypass(0, 4, scenes=[True] * 8),
        "set_param_scenes": lambda qc: qc.set_param_scenes(0, 4, 1, [0.5] * 8),
    }
    for name, walk in walks.items():
        qc, rec = _qc({4: 7}, start_scene=4)
        qc._await_scene = lambda s, **k: s != 2      # scene C never confirms
        try:
            walk(qc)
        except QCError:
            assert rec.active == 4, f"{name} stopped on scene {'ABCDEFGH'[rec.active]}"
            continue
        raise AssertionError(f"{name} should raise when a scene is not confirmed")


def test_a_walk_does_not_switch_scenes_on_a_preset_it_no_longer_owns():
    """If the active preset changed mid-walk, the scene is not touched again."""
    qc, rec = _qc({4: 7}, start_scene=4)
    calls = {"n": 0, "switches_when_lost": None}

    def position():
        calls["n"] += 1
        if calls["n"] <= 3:
            return {"folder_key": "f", "position": 0}
        if calls["switches_when_lost"] is None:
            calls["switches_when_lost"] = len(rec.scenes)
        return {"folder_key": "f", "position": 1}
    qc.get_setlist_position = position
    try:
        qc.set_param_scenes(0, 4, 1, [0.5] * 8, expected={"folder_key": "f", "position": 0})
    except QCError:
        assert len(rec.scenes) == calls["switches_when_lost"], rec.scenes
        return
    raise AssertionError("expected QCError when the preset changed")


def test_shared_and_scenes_together_are_refused():
    qc, rec = _qc({4: 7})
    try:
        qc.set_block_bypass(0, 4, scenes=[True], shared=True)
    except QCError:
        assert not rec.sent
        return
    raise AssertionError("expected QCError for scenes + shared")


def test_shared_bypass_unassigns_then_writes_one_value():
    """Undo of per-scene bypass, as Cortex Control sends it: the same param
    message with scene_mode:false, then one plain bypass for every scene."""
    qc, rec = _qc({4: 7}, start_scene=4)
    qc.set_block_bypass(0, 4, bypassed=False, shared=True)
    grids = _grids(rec)
    assert len(grids) == 2, len(grids)
    p = grids[0].preset.chains[0].models[0].params[0]
    assert (p.index, p.HasField("scene_mode"), p.scene_mode) == (7, True, False)
    assert not p.param_values
    cb = grids[1].preset.bypass[0].colBypass[0]
    assert [x.bypass for x in cb.sceneBypass] == [False]
    assert not rec.scenes, "no scene walk: the value is shared"


def test_single_scene_bypass_is_one_plain_message():
    """The common case must stay a single write without a scene walk."""
    qc, rec = _qc({2: 7}, start_scene=5)
    qc.set_block_bypass(0, 2, bypassed=True)
    grids = _grids(rec)
    assert len(grids) == 1 and not rec.scenes
    cb = grids[0].preset.bypass[0].colBypass[0]
    assert grids[0].preset.bypass[0].row == 0 and cb.column == 2
    assert [x.bypass for x in cb.sceneBypass] == [True]


def test_missing_or_pedal_controlled_block_refuses_bypass():
    from qc_mcp.server import _preset_summary
    qc, rec = _qc({1: 7})
    bp = rec._preset()
    model = bp.chains[0].models[1]
    model.params[0].expression = 1
    model.bypass_expression.add(expression=0)
    assert "scene_bypass" in _preset_summary(bp)["chains"][0]["blocks"][0]
    model.bypass_expression[0].expression = 2
    block = _preset_summary(bp)["chains"][0]["blocks"][0]
    assert block["bypass"] == "expression" and block["bypass_pedal"] == 2
    assert "scene_bypass" not in block and "bypass_scene_mode" not in block
    qc.get_current_preset = lambda: bp
    for col, reason in [(0, "no block"), (1, "expression pedal 2")]:
        for kwargs in [{}, {"scenes": [False] * 8}, {"shared": True}]:
            try:
                qc.set_block_bypass(0, col, **kwargs)
            except QCError as exc:
                assert reason in str(exc)
            else:
                raise AssertionError("expected refusal before bypass")
    assert not rec.sent and not rec.scenes


def test_device_retaining_bypass_fails_readback():
    qc, rec = _qc({0: 7}, start_scene=4)
    bp = rec._preset()
    cb = bp.bypass[0].colBypass[0]
    cb.sceneMode = True
    cb.sceneBypass[4].bypass = True
    qc.get_current_preset = lambda: bp
    for kwargs in [{"bypassed": False}, {"scenes": [False] * 8}, {"shared": True}]:
        try:
            qc.set_block_bypass(0, 0, **kwargs)
        except QCError as exc:
            assert "did not confirm bypass" in str(exc)
        else:
            raise AssertionError("the device kept its old state")
    assert rec.active == 4


def test_explicit_bypass_param_skips_the_device_read():
    qc, rec = _qc({0: 7})
    qc.get_current_preset = lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("should not read the device when the index is given"))
    qc.set_block_bypass(0, 0, scenes=[True, False], bypass_param=23)
    assert _grids(rec)[0].preset.chains[0].models[0].params[0].index == 23


if __name__ == "__main__":
    passed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"PASS {name}")
            passed += 1
    print(f"\n{passed}/{passed} passed")
