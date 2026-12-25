"""Offline checks for preset transfer and its verification workflow."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from qc_mcp import protocol as P, server, transfer
from qc_mcp.transport import QCError, QuadCortex


FOLDER = "/media/p4/Presets/Test Setlist"
POSITION = 42


class TransferCommandTests(unittest.TestCase):
    def command(self, *, source="serial:one", destination="serial:two",
                folder=FOLDER, position=POSITION, extra=()):
        return [
            "transfer-preset", "--source", source, "--destination", destination,
            "--destination-setlist", folder, "--destination-position", str(position),
            *extra,
        ]

    def test_passes_arguments_and_prints_verified_result(self):
        result = {"name": "Copied preset", "position": POSITION}
        output = StringIO()
        with patch.object(transfer, "transfer_preset", return_value=result) as run:
            with redirect_stdout(output):
                status = server.main(self.command(extra=("--name", "Copied preset")))
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output.getvalue()), result)
        run.assert_called_once_with(source_id="serial:one", destination_id="serial:two",
                                    destination_setlist=FOLDER, destination_position=POSITION,
                                    name="Copied preset")

    def test_invalid_args_never_start_transfer(self):
        invalid = (
            self.command(source=" "), self.command(destination="serial:one"),
            self.command(folder=""), self.command(position=-1), self.command(position=256),
            self.command(extra=("--name", " ")),
            self.command()[:-2],
        )
        with patch.object(transfer, "transfer_preset") as run:
            for args in invalid:
                with self.subTest(args=args), redirect_stderr(StringIO()):
                    with self.assertRaises(SystemExit) as exc:
                        server.main(args)
                    self.assertEqual(exc.exception.code, 2)
        run.assert_not_called()

    def test_prints_device_error_to_stderr_without_success_output(self):
        output, error = StringIO(), StringIO()
        with patch.object(transfer, "transfer_preset", side_effect=QCError("Destination occupied")):
            with redirect_stdout(output), redirect_stderr(error):
                self.assertEqual(server.main(self.command()), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("Destination occupied", error.getvalue())

    def test_interruption_reports_exit_status_without_success_output(self):
        output, error = StringIO(), StringIO()
        with patch.object(transfer, "transfer_preset", side_effect=KeyboardInterrupt):
            with redirect_stdout(output), redirect_stderr(error):
                try:
                    status = server.main(self.command())
                except KeyboardInterrupt:
                    self.fail("The CLI did not handle the interruption")
        self.assertEqual(status, 130)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("Transfer interrupted", error.getvalue())


class TransferPreconditionTests(unittest.TestCase):
    def setUp(self):
        self.qc = Mock(spec=QuadCortex)
        self.files = [dict(name="", key="", is_readonly=False) for _ in range(256)]
        self.qc._read_save_folder.return_value = self.files
        self.pointer = {"folder_key": FOLDER, "position": POSITION}

    def test_source_preset_requires_a_stable_position(self):
        preset = P.message_class("RecallPreset")().preset
        self.qc.get_current_preset.return_value = preset
        self.qc.get_setlist_position.side_effect = [self.pointer, dict(self.pointer)]
        self.assertIs(transfer._source_preset(self.qc), preset)
        self.qc.get_setlist_position.side_effect = [self.pointer, {**self.pointer, "position": 43}]
        with self.assertRaisesRegex(QCError, "stable position"):
            transfer._source_preset(self.qc)

    def test_source_position_must_be_known_before_reading_grid(self):
        self.qc.get_setlist_position.return_value = None
        with self.assertRaisesRegex(QCError, "source preset position"):
            transfer._source_preset(self.qc)
        self.qc.get_current_preset.assert_not_called()

    def test_destination_rejects_occupied_readonly_and_name_collisions(self):
        transfer._empty_destination(self.qc, FOLDER, POSITION, "Copy")
        self.qc._read_save_folder.assert_called_once_with(FOLDER)
        for field, value in (("name", "Existing"), ("key", "Existing.pb"), ("is_readonly", True)):
            with self.subTest(field=field):
                self.files[POSITION][field] = value
                with self.assertRaisesRegex(QCError, "occupied or read-only"):
                    transfer._empty_destination(self.qc, FOLDER, POSITION, "Copy")
                self.files[POSITION][field] = False if field == "is_readonly" else ""
        self.files[POSITION - 1]["name"] = "cOpY"
        with self.assertRaisesRegex(QCError, "already contains"):
            transfer._empty_destination(self.qc, FOLDER, POSITION, "Copy")

    def test_destination_must_report_clean_working_state(self):
        msg = P.message_class("PresetDirty")
        self.qc.read_message.return_value = msg(action=P.ACTION["UPDATE"])
        transfer._require_clean_destination(self.qc)
        self.qc.read_message.assert_called_once_with("PresetDirty", strict=True)
        for reply, error in (
            (None, "Could not confirm"),
            (msg(action=P.ACTION["READ"]), "Could not confirm"),
            (msg(action=P.ACTION["UPDATE"], is_dirty=True), "has unsaved edits"),
        ):
            with self.subTest(reply=reply):
                self.qc.read_message.return_value = reply
                with self.assertRaisesRegex(QCError, error):
                    transfer._require_clean_destination(self.qc)

    def test_cabinet_ir_selectors_check_all_scenes_but_allow_factory_mics(self):
        for mid, selectors in ((12001, (1, 9)), (32001, (1, 9)), (3008, (15, 23))):
            for index in selectors:
                with self.subTest(model=mid, index=index):
                    preset = P.message_class("RecallPreset")().preset
                    block = preset.chains.add().models.add(hash=mid)
                    for _ in range(index + 1):
                        param = block.params.add()
                    param.param_values.add(string_value="Dynamic 57")
                    self.qc.list_directory.return_value = {"irs": []}
                    transfer._require_assets(self.qc, preset)
                    param.param_values.add(string_value="CIR_user")
                    with self.assertRaisesRegex(QCError, "1 referenced irs"):
                        transfer._require_assets(self.qc, preset)
                    self.qc.list_directory.return_value = {"irs": [{"files": [{"key": "CIR_user"}]}]}
                    transfer._require_assets(self.qc, preset)

    def test_all_ir_loaders_require_both_referenced_paths(self):
        self.qc.IR_SINGLE_M = QuadCortex.IR_SINGLE_M
        self.qc.IR_SINGLE_ST = QuadCortex.IR_SINGLE_ST
        self.qc.IR_PATH_PARAM = QuadCortex.IR_PATH_PARAM
        paths = {2: "CIR_first", 10: "CIR_second"}
        for model_id in range(29001, 29009):
            preset = P.message_class("RecallPreset")().preset
            model = preset.chains.add().models.add(hash=model_id)
            for index in range(11):
                param = model.params.add()
                if index in paths:
                    param.param_values.add(string_value=paths[index])
            self.qc.list_directory.return_value = {
                "irs": [{"files": [{"key": path} for path in paths.values()]}],
            }
            transfer._require_assets(self.qc, preset)
            for present in paths.values():
                with self.subTest(model=model_id, present=present):
                    self.qc.list_directory.return_value = {"irs": [{"files": [{"key": present}]}]}
                    with self.assertRaisesRegex(QCError, "Could not confirm 1 referenced irs"):
                        transfer._require_assets(self.qc, preset)


class TransferWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.source_id = "serial:one"
        self.destination_id = "serial:two"
        self.source_qc = Mock(spec=QuadCortex, protocol_version="4.1")
        self.destination = Mock(spec=QuadCortex, protocol_version="4.1")
        self.original = {"folder_key": FOLDER, "position": 9, "is_factory": False}
        self.target = {**self.original, "position": POSITION}
        self.name = "Copied preset"
        self.source = P.message_class("RecallPreset")().preset
        self.source.name = "Source preset"
        self.source.hash = 100
        self.source.date = "original date"
        self.source.default_scene = 2
        for _ in range(4):
            self.source.chains.add()
        self.source.midi_messages.add(type=1, channel=2, param1=3, param2=4)
        self.staged = type(self.source)()
        self.staged.CopyFrom(self.source)
        self.staged.name = "Unsaved"
        self.staged.date = "working slot date"
        self.saved = type(self.source)()
        self.saved.CopyFrom(self.source)
        self.saved.name, self.saved.hash, self.saved.date = self.name, 200, "saved date"

        self.source_qc.get_setlist_position.return_value = self.original
        self.source_qc.get_current_preset.return_value = self.source
        self.destination._read_save_folder.return_value = [
            {"index": i, "name": "", "key": "", "is_readonly": False} for i in range(256)
        ]
        self.destination.require_setlist_position.return_value = self.original
        self.destination.get_setlist_position.side_effect = [self.original, self.target, self.target]
        self.destination.read_message.return_value = P.message_class("PresetDirty")(
            action=P.ACTION["UPDATE"])
        self.destination.next_request_id.return_value = 123
        reply = P.message_class("RecallPreset")(
            action=P.ACTION["UPDATE"], request_id=123, preset=self.source)
        self.destination.request.return_value = (P.NAME_TO_CMD["RecallPreset"], reply, b"")
        self.destination.get_current_preset.return_value = self.staged
        self.destination.recall_verified.side_effect = [
            (None, self.target), (None, self.original), (self.saved, self.target),
            (None, self.original),
        ]
        self.result = {"name": self.name, "position": POSITION, "folder_key": FOLDER,
                       "replaced": None}
        self.destination.save_verified.return_value = dict(self.result)
        self.device_events = []

    @contextmanager
    def device(self, device_id):
        self.device_events.append(("open", device_id))
        devices = {self.source_id: self.source_qc, self.destination_id: self.destination}
        try:
            yield devices[device_id]
        finally:
            self.device_events.append(("close", device_id))

    def run_transfer(self):
        devices = [{"device_id": device_id} for device_id in (self.source_id, self.destination_id)]
        with patch.object(transfer.backend, "list_devices", return_value=devices), \
             patch.object(server, "_require_cortex_closed"), \
             patch.object(transfer, "_direct_device", side_effect=self.device):
            return transfer.transfer_preset(
                source_id=self.source_id, destination_id=self.destination_id,
                destination_setlist=FOLDER, destination_position=POSITION, name=self.name,
            )

    def test_stages_with_undo_and_verifies_saved_content_after_recall(self):
        self.assertEqual(self.run_transfer(), {**self.result, "source_device_id": self.source_id,
                                              "destination_device_id": self.destination_id,
                                              "verified": True})
        self.assertEqual(self.device_events, [
            ("open", self.source_id), ("close", self.source_id),
            ("open", self.destination_id), ("close", self.destination_id),
        ])
        args, kwargs = self.destination.request.call_args
        command, message = args
        self.assertEqual(command, "RecallPreset")
        self.assertEqual(message.action, P.ACTION["UPDATE"])
        reasons = message.DESCRIPTOR.fields_by_name["reason"].enum_type
        self.assertEqual(reasons.values_by_number[message.reason].name, "UNDO")
        self.assertEqual(message.preset, self.source)
        self.assertTrue(kwargs["strict"])
        self.destination.confirm_scene.assert_called_once_with(2)
        self.destination.save_verified.assert_called_once_with(
            self.name, FOLDER, POSITION, expected=self.target, expected_preset=self.staged)
        self.destination.assert_has_calls([
            call.save_verified(self.name, FOLDER, POSITION, expected=self.target,
                               expected_preset=self.staged),
            call.recall_verified(FOLDER, 9, False), call.recall_verified(FOLDER, POSITION),
        ])
        self.assertEqual(self.destination.recall_verified.call_args_list, [
            call(FOLDER, POSITION), call(FOLDER, 9, False),
            call(FOLDER, POSITION), call(FOLDER, 9, False),
        ])

    def test_staged_content_mismatch_restores_original_without_saving(self):
        self.staged.ClearField("midi_messages")
        self.destination.recall_verified.side_effect = [(None, self.target), (None, self.original)]
        with self.assertRaisesRegex(QCError, "Staged preset differs from source.*midi_messages"):
            self.run_transfer()
        self.destination.save_verified.assert_not_called()
        self.assertEqual(self.destination.recall_verified.call_args_list, [
            call(FOLDER, POSITION), call(FOLDER, 9, False),
        ])

    def test_saved_content_mismatch_reports_unverified_slot_after_reload(self):
        self.saved.ClearField("midi_messages")
        with self.assertRaisesRegex(QCError, "Saved preset differs.*Check destination position 42"):
            self.run_transfer()
        self.destination.save_verified.assert_called_once()
        self.assertEqual(self.destination.recall_verified.call_args_list[-1], call(FOLDER, 9, False))

    def test_interruption_after_staging_restores_original_without_saving(self):
        self.destination.confirm_scene.side_effect = KeyboardInterrupt
        self.destination.recall_verified.side_effect = [(None, self.target), (None, self.original)]
        with self.assertRaises(KeyboardInterrupt):
            self.run_transfer()
        self.destination.save_verified.assert_not_called()
        self.assertEqual(self.destination.recall_verified.call_args_list, [
            call(FOLDER, POSITION), call(FOLDER, 9, False),
        ])

    def test_interruption_during_save_restores_original_and_reports_uncertainty(self):
        self.destination.save_verified.side_effect = KeyboardInterrupt
        self.destination.recall_verified.side_effect = [(None, self.target), (None, self.original)]
        with self.assertRaisesRegex(KeyboardInterrupt, "Check destination position 42"):
            self.run_transfer()
        self.destination.save_verified.assert_called_once()
        self.assertEqual(self.destination.recall_verified.call_args_list[-1], call(FOLDER, 9, False))

    def test_unavailable_pointer_after_verification_reports_restore_warning(self):
        self.destination.get_setlist_position.side_effect = [self.original, self.target, None]
        result = self.run_transfer()
        self.assertTrue(result["verified"])
        self.assertIn("previous selection could not be restored", result["restore_warning"])
        self.assertIn("active destination slot", result["restore_warning"])
        self.assertEqual(self.destination.recall_verified.call_count, 3)

    def test_external_selection_after_verification_is_left_in_place(self):
        other = {**self.original, "position": 12}
        self.destination.get_setlist_position.side_effect = [self.original, self.target, other]
        result = self.run_transfer()
        self.assertTrue(result["verified"])
        self.assertIn("selection changed during the transfer", result["restore_warning"])
        self.assertEqual(self.destination.recall_verified.call_count, 3)

    def test_missing_capture_stops_before_changing_destination(self):
        self.destination.CAPTURE_V1 = QuadCortex.CAPTURE_V1
        self.destination.CAPTURE_FILE_NAME_PARAM = QuadCortex.CAPTURE_FILE_NAME_PARAM
        capture = self.source.chains[0].models.add(hash=QuadCortex.CAPTURE_V1)
        for _ in range(QuadCortex.CAPTURE_FILE_NAME_PARAM + 1):
            capture.params.add()
        capture.params[-1].param_values.add(string_value="a" * 64 + "Example")
        self.destination.list_directory.return_value = {"captures": []}
        with self.assertRaisesRegex(QCError, "Could not confirm 1 referenced captures"):
            self.run_transfer()
        self.destination.recall_verified.assert_not_called()
        self.destination.request.assert_not_called()
        self.destination.save_verified.assert_not_called()


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=0).result
    passed = result.testsRun - len(result.failures) - len(result.errors)
    print(f"{passed}/{result.testsRun} passed")
    sys.exit(0 if result.wasSuccessful() else 1)
