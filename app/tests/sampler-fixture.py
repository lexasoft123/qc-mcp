"""Only external boundaries are fake. Run through scripts/test-sampler.cjs."""
import json
import sys
import threading
import time
from copy import deepcopy
from pathlib import Path

import numpy as np

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "src"))
from qc_mcp import audio_io, autolevel, cloud_auth, cloud_sampler, cloud_session, daemon, leveling, protocol as P
from qc_mcp.transport import QuadCortex

cloud_sampler.PREVIEW_GRACE = 1
root = Path.cwd()
assert (root / "fixture-only").exists()
cloud_session.default_session_path = lambda: root / "session"
# A deterministic key only for this process-isolated fake account.
class FixtureKeyring:
    def get_password(self, service, account):
        assert service == cloud_session.SERVICE + ".saved-login"
        return "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="

    def delete_password(self, service, account):
        pass


cloud_session._native_backend = FixtureKeyring
local, remote = (f"10000000-0000-0000-0000-{i:012}" for i in (1, 2))
products = {
    key: dict(name=name, productId=key, type="preset", authorUsername="guitarist",
              compatibility=["quad"], updated="2026-02-01T12:00:00Z", downloadState=state,
              details={"default_scene": 0, "scenes": [{"name": "Chorus", "bypassed": [0]}],
                       "blocks": [{"name": "Drive", "model_id": "14000", "metadata": {"device_type": "pedal"},
                                   "position": {"row": 2, "column": 4}}],
                       "inputs": [{"text": "Input 1"}, {}, {"text": "Previous Row"}],
                       "outputs": [{"text": "Row 3"}] + [{"text": "Multiple Outputs"}] * 3,
                       "split_control_points": [{"chain": 0, "split": 7}, {"chain": 2, "split": 3, "mix": 4}]
                       if key == local else [{"chain": 0, "split": 0}, {"chain": 2, "mix": 7}]})
    for key, name, state in [(local, "Studio clean", "downloaded"), (remote, "Stage drive", "not_downloaded")]
}


def log(*values):
    with (root / "events").open("a") as out:
        print(*values, file=out)


class Cloud:
    def status(self, verify=False):
        signed = (root / "signed-in").exists()
        return dict(authenticated=signed, session_persisted=signed)

    def login(self, email, password, persist):
        assert (email, password, persist) == ("player@example.test", "fixture", True)
        (root / "signed-in").touch()
        return self.status()

    def logout(self):
        (root / "signed-in").unlink()
        return self.status()

    def search(self, category, query="", **opts):
        assert self.status()["authenticated"]
        assert opts.get("scope") != "downloaded", "Play must not scan Cloud download history"
        if category == "captures":
            return {"data": [{"productId": "fixture", "name": "Studio amp", "description": "Bright clean"}]}
        assert category == "presets"
        if query.startswith("scrolltest"):
            page = opts["page"]
            assert opts["size"] == 50
            with (root / "pages").open("a") as out:
                print(query, opts["sort"], page, file=out)
            if query == "scrolltest retry" and page == 1 and not (root / "retry").exists():
                (root / "retry").touch()
                raise cloud_auth.CloudError("Temporary failure")
            if query == "scrolltest repeat" and page == 1:
                page = 0
            if query == "scrolltest slow":
                time.sleep(1.2)
            total = 3 if "#clean" in query else 115
            rows = [dict(productId=f"20000000-0000-0000-0000-{i:012}", name=f"{query} {i}",
                         tags=["clean"] if i < 3 else ["drive"]) for i in range(page * 50, min(total, (page + 1) * 50))]
            return {"data": rows, "numberOfPages": (total + 49) // 50, "numberOfResults": total}
        return {"data": [p for p in products.values() if query.lower() in p["name"].lower()
                         and opts.get("username", p["authorUsername"]) == p["authorUsername"]], "numberOfPages": 1}

    def product(self, key):
        assert self.status()["authenticated"]
        if key.startswith("20000000-"):
            return dict(products[local], productId=key)
        with (root / "detail-reads").open("a") as out:
            print(key, file=out)
        item = products[key].copy()
        item["download_state"] = item.pop("downloadState")
        if key == remote and (root / "history").exists():
            item["download_state"] = "downloaded"
        if key == remote and (root / "pending-transfer").exists():
            item["download_state"] = "marked_as_download"
        return item

    def queue_download(self, key):
        assert key == remote
        (root / "pending-transfer").touch()
        log("queue", key)


class Device:
    _io_lock = threading.RLock()
    _is_local_pointer = staticmethod(QuadCortex._is_local_pointer)
    device_id = None
    _pending = []
    _collect = staticmethod(time.sleep)
    CAPTURE_V1, CAPTURE_V2 = QuadCortex.CAPTURE_V1, QuadCortex.CAPTURE_V2
    scene = 1

    def __init__(self):
        self.pointer = dict(folder_key="Songs", position=4, is_factory=False,
                            is_downloads=False, downloads_key="", plugin_key="")
        self.grid = P.message_class("RecallPreset")().preset
        for row in range(4):
            lane = self.grid.chains.add()
            for col in range(8):
                lane.models.add(hash=16005 if (row, col) == (3, 7) else 0)
        self.grid.chains[0].in_portid = 1
        self.grid.chains[0].out_portid = 17
        self.grid.chains[3].out_portid = 19

    def _cached_version(self):
        return P.message_class("Version")(device_serial_number="fixture")

    trim = 20 / 72  # +8 dB on the calibrated -12..60 dB range

    def set_io_port(self, kind, port, *, level):
        assert (kind, port) == ("in", 1)
        self.trim = level

    def read_message(self, name, strict=False):
        if name == "IOSettings":
            msg = P.message_class(name)()
            msg.settings.in_port.add(input_port_id=1, level=self.trim)
            return msg
        assert strict
        if name == "Version":
            return self._cached_version()
        assert name == "PresetDirty"
        edited = (root / "audition-edit").exists()
        if edited:
            self.grid.name = "Edited audition"
        return P.message_class(name)(action=P.ACTION["UPDATE"], is_dirty=edited or (root / "dirty").exists())

    def list_directory(self, strict, omit_factory_content=False, downloads_only=False, timeout_ms=None,
                       captures_only=False, quiet_ms=None):
        if captures_only:
            assert strict and not omit_factory_content
            return {"captures": [{"is_factory": True, "files": [{"key": "a" * 64}]},
                                 {"is_downloads": True, "files": []}]}
        assert strict and omit_factory_content
        if (root / "transfer-started").exists() and not (root / "hold-transfer").exists():
            (root / "pending-transfer").unlink()
            (root / "transfer-started").unlink()
            (root / remote).touch()
        gate = root / "hold-downloads"
        if (root / "restart-test").exists():
            deadline = time.monotonic() + 15
            while gate.exists():
                assert time.monotonic() < deadline, "Downloads refresh was never released"
                time.sleep(.025)
            products[local]["name"] = "Updated clean"
        files = [dict(key=k, cloud_id=k, date_ms=1700000000000 if k == local else 1769860800000, name=p["name"], author="guitarist", tags=["Clean"])
                 for k, p in products.items() if k == local or (root / k).exists()]
        return {"presets": [dict(key="cloud-0-1", is_downloads=True, files=files)],
                "captures": [] if downloads_only else [{"files": []}]}

    def read_preset_status(self, *, with_scene=True):
        return self.pointer, self.scene if with_scene else None, self.read_message("PresetDirty", strict=True)

    def get_setlist_position(self):
        return self.pointer

    def get_current_preset(self):
        return deepcopy(self.grid)

    def _active_scene(self):
        return self.scene

    def confirm_scene(self, scene):
        self.scene = scene
        log("scene", scene)

    def recall_verified(self, *args, downloads_key, **kwargs):
        if (root / "live-routing").exists():
            assert kwargs["expected_before"] == self.pointer
            (root / "audition-edit").unlink(missing_ok=True)
            self.grid.name = ""
            self.grid.chains[3].out_portid = 4 if downloads_key == remote else 19
        else:
            assert self.grid.chains[0].in_portid == 1 and self.grid.chains[3].out_portid == 19
        if not downloads_key:
            assert args == ("Songs", 4, False)
        self.pointer = dict(self.pointer, is_downloads=bool(downloads_key), downloads_key=downloads_key)
        self.scene = 0
        log("recall", downloads_key or "Songs")
        preset = self.get_current_preset()
        if downloads_key and (root / "unlisted-capture").exists():
            model = preset.chains[0].models[0]
            model.hash = self.CAPTURE_V2
            for _ in range(QuadCortex.CAPTURE_FILE_NAME_PARAM + 1):
                model.params.add()
            model.params[-1].param_values.add(string_value="b" * 64 + "Studio amp")
        return preset, self.pointer

    def set_routing(self, row, **fields):
        if (root / "live-routing").exists():
            assert row == 3 and list(fields) == ["out_portid"]
            with (root / "live-routing").open("a") as out:
                print(fields["out_portid"], file=out)
        for name, value in fields.items():
            setattr(self.grid.chains[row], name, value)

    def next_request_id(self):
        return 42

    def request(self, cmd, msg, **kwargs):
        assert cmd == "File" and msg.action == P.ACTION["DELETE"] and msg.type == 0
        assert msg.folder.is_downloads and msg.folder.key == "cloud-0-1"
        assert not msg.delete_from_library and [f.key for f in msg.folder.files] == [remote]
        assert self.pointer["downloads_key"] != remote
        (root / "history").touch()
        (root / remote).unlink()
        log("remove", remote)

    def send(self, name, msg):
        if name == "ProcessDownloadsQueue":
            assert msg.action == P.ACTION["UPDATE"] and msg.type == 0
            assert (root / "pending-transfer").exists()
            (root / "transfer-started").touch()
            log("sync", remote)
            return
        assert name == "IOMeter"

    def record(self, di, *, device_id, cancel=None, monitor=None, rate=48000,
               out_channels=(5, 6), in_channels=(5, 6)):
        assert rate == 48000 and out_channels == in_channels == (5, 6)
        assert self.grid.chains[0].in_portid == autolevel.IN_PORT_USB_5_6
        assert self.grid.chains[3].out_portid == autolevel.OUT_PORT_USB_5_6
        mono = di.reshape(len(di), -1)[:48000, 0]
        wet = np.column_stack((mono, mono)) * 0.1
        if monitor is None:
            log("measure", len(di))
            return wet, rate
        log("record", len(di))
        monitor(wet[:24000], False)
        if (root / "hold").exists():
            assert cancel.wait(10)
            log("cancel")
        else:
            monitor(wet[24000:], True)
        return wet, 48000


if sys.argv[1:3] == ["-m", "qc_mcp.cloud_auth"]:
    if (root / "restart-test").exists():
        # Use the production CloudClient and encrypted session store across app launches.
        sys.path.insert(0, str(repo / "tests"))
        from test_cloud_session import OfflineHTTP, client_at
        client, _ = client_at(root, use_environment=False)
        if (root / "offline").exists():
            client._opener = OfflineHTTP()
        sys.exit(cloud_auth.main(sys.argv[3:], client_factory=lambda: client))
    sys.exit(cloud_auth.main(sys.argv[3:], client_factory=Cloud))
assert sys.argv[1] == "--leveling"
qc = Device()
cloud_auth._client = lambda **_: Cloud()
daemon.attach = lambda _: qc
class Input:
    def __init__(self, *, callback, finished_callback, channels, **kwargs):
        assert channels == 2
        self.callback = callback
        self.finish = finished_callback

    def start(self):
        if (root / "note").exists():
            # One guitar on input 1, with the unused input at its noise floor.
            block = np.full((1024, 2), 0.089125, dtype=np.float32)
            block[:, 0] *= np.cos(2 * np.pi * np.arange(len(block)) / 128)
            block[:, 1] = 0.0005
            # Distinct lengths let the tests detect a stale reference after switching views.
            count = 84 if (root / "silence").exists() else 96
            if (root / "leveling-note").exists():
                count = 72
            for _ in range(count):
                self.callback(block, len(block), None, None)
            if (root / "silence").exists():
                try:
                    for _ in range(76):
                        self.callback(np.zeros_like(block), len(block), None, None)
                except Sound.CallbackStop:
                    self.finish()

    def stop(self):
        pass

    def close(self):
        pass


class Sound:
    InputStream = Input

    @staticmethod
    def query_devices():
        return [dict(name="Quad Cortex", max_input_channels=8, max_output_channels=8,
                     default_samplerate=48000)]

    class CallbackStop(Exception):
        pass


audio_io.DEFAULT_SAMPLE_PATH = str(root / "leveling-reference.wav")
audio_io._sd = lambda: Sound
audio_io.require_unambiguous = lambda device_id=None: None
audio_io.play_and_record = qc.record
autolevel.ROUTING_SETTLE_S = 0
sys.exit(leveling.serve("fixture"))
