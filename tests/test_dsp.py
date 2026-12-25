"""Offline stock telemetry and resource checks using the bundled wire schemas."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from qc_mcp import protocol as P, server, telemetry
from qc_mcp.transport import QuadCortex


def spec(*ids, row=0):
    return {"chains": [{"row": row, "blocks": [{"col": c, "hash": mid}
                                              for c, mid in enumerate(ids)]}]}


class PredictionTests(unittest.TestCase):
    def test_full_grid_benchmarks(self):
        examples = Path(__file__).resolve().parents[1] / "docs" / "benchmarks"
        for suffix, inhibited, mean in (("", True, 90.45), ("-lite", False, 90.32)):
            grid = json.loads((examples / f"four-corners-32{suffix}.json").read_text())
            self.assertEqual(sum(len(row["blocks"]) for row in grid["chains"]), 32)
            pairs = server.predict_preset_resources(grid)["pairs"]
            self.assertEqual(pairs[0]["estimated_inhibited"], {"global_gate": inhibited, "global_eq": inhibited})
            self.assertAlmostEqual(sum(c["cpu_percent"] for p in pairs for c in p["cores"]) / 4, mean, places=2)

    def test_hardware_fit_boundaries(self):
        with patch.object(server, "_conn", side_effect=AssertionError):
            for count, expected in enumerate(("estimated_fit", "estimated_fit", "over_budget"), 1):
                out = server.predict_preset_resources(spec(*([1167] * count), row=2))
                self.assertEqual(out["pairs"][1]["status"], expected)
            upper = (1167, 1167, 1, 1, 1, 1)
            for extra, expected in (((), "estimated_fit"), ((18,), "gate_or_eq_at_risk")):
                out = server.predict_preset_resources(spec(*upper, *extra))
                self.assertEqual(out["pairs"][0]["status"], expected)

    def test_sidechain_forwarding_and_cabinet_engines(self):
        upper = server.predict_preset_resources(spec(16013))
        lower = server.predict_preset_resources(spec(16013, 16013, row=3))
        self.assertEqual(upper["lower_sidechains"], 0)
        self.assertEqual(lower["lower_sidechains"], 2)
        self.assertGreater(lower["core2_forwarding_budget"], 0)
        current = {"chains": [{"row": 2, "blocks": [{"slot": 0, "model_hash": 12037},
                                                   {"slot": 2, "model_hash": 12024}]}]}
        out = server.predict_preset_resources(current)
        self.assertFalse(out["unknown_blocks"])
        # 15.68 for the two cab engines plus a lane receive and send.
        self.assertAlmostEqual(sum(c["cpu_percent"] for c in out["pairs"][1]["cores"]), 16.35, places=2)

    def test_no_false_success_for_unknown_or_invalid_cells(self):
        out = server.predict_preset_resources(spec(999999))
        self.assertEqual(out["pairs"][0]["status"], "unknown")
        for bad in ({}, spec(1, row=4), spec(1.5), spec(*range(1, 10)),
                    {"chains": spec(1)["chains"] * 2}):
            with self.assertRaises(ValueError):
                server.predict_preset_resources(bad)

    def test_lower_sidechains_and_shared_limits(self):
        baseline = server.predict_preset_resources(spec(1, 5001, row=2))
        normal = baseline["lower_routing"]["core2_reserve"]
        flagged = [*range(5018, 5022), *range(5031, 5035), 8043, 16007, 16008,
                   16011, 16012, 16013, 16015, 18012, 24004, 24007, 30001, 30002]
        for mid in flagged:
            out = server.predict_preset_resources(spec(1, mid, row=2))
            io = out["lower_routing"]
            self.assertEqual(io["core2_reserve"]["dm_heap_bytes"] - normal["dm_heap_bytes"], 184)
            self.assertEqual(io["inbound_channels"], 5)
            self.assertEqual(io["blocks"][0]["kind"], "sidechain")
            self.assertGreater(out["pairs"][0]["cores"][1]["cpu_percent"],
                               baseline["pairs"][0]["cores"][1]["cpu_percent"])
        for row in (0, 2):
            grid = spec(16013, 16011, row=row)
            grid["chains"].extend(spec(5018, row=row + 1)["chains"])
            pair = server.predict_preset_resources(grid)["pairs"][row // 2]
            self.assertEqual(pair["status"], "over_budget")
            self.assertIn("sidechain", pair["violations"][0])

    def test_lower_io_topology(self):
        grid = spec(1, row=2)
        grid["chains"].extend(spec(18, row=3)["chains"])
        for split, mix, transfers in [(-1, -1, 4), (1, -1, 3), (-1, 4, 3), (1, 4, 2)]:
            row = grid["chains"][0]
            row["splitter"] = {"split_col": split, "mix_col": mix}
            io = server.predict_preset_resources(grid)["lower_routing"]
            self.assertEqual(io["core2_slots"], transfers)
            self.assertAlmostEqual(io["core2_reserve"]["cpu_percent"], transfers * .9067)
            del row["splitter"]
            row["split_points"] = [[split, mix]]
            self.assertEqual(server.predict_preset_resources(grid)["lower_routing"], io)
            del row["split_points"]
        grid["chains"][0]["split_points"] = [[0, 8]]
        with self.assertRaises(ValueError):
            server.predict_preset_resources(grid)

    def test_fx_and_looper_costs(self):
        for mid, cpu, channels in [(13000, .7833, 4), (13002, .7833, 5), (13007, .7833, 6),
                                   (13004, 1.5666, 5), (13008, 1.5666, 6), (27000, 1.7, 4)]:
            out = server.predict_preset_resources(spec(mid, row=3))
            self.assertEqual(out["unknown_blocks"], [])
            io = out["lower_routing"]
            self.assertEqual(io["blocks"][0]["core2_cpu_budget"], cpu)
            self.assertEqual(io["inbound_channels"], channels)
        out = server.predict_preset_resources(spec(27002, row=3))
        self.assertEqual([p["status"] for p in out["pairs"]], ["unknown", "unknown"])
        for ids in [(27000, 27002), (13007, 13008, 16013)]:
            out = server.predict_preset_resources(spec(*ids, row=2))
            self.assertTrue(out["pairs"][1]["violations"])


class LayoutTests(unittest.TestCase):
    def preset(self, rows, masks, points=None, words=(0, 0)):
        p = P.message_class("RecallPreset", "4.2")().preset
        for r in range(4):
            chain = p.chains.add()
            for col in range(8):
                chain.models.add(hash=rows.get(r, {}).get(col, 0))
            if points and r in points:
                split, mix = points[r]
                chain.split_control_points.add(split=split, mix=mix)
        p.layout_code_1.append(masks[0])
        p.layout_code_2.append(masks[1])
        p.recompile_code_1.append(words[0])
        p.recompile_code_2.append(words[1])
        return p

    def test_device_masks_with_gaps_and_hidden_items(self):
        rows = {0: {1: 18, 3: 1, 6: 1167, 7: 12037}, 1: {6: 1009, 7: 12024},
                2: {5: 8013, 6: 7027}, 3: {0: 5016, 1: 18004, 6: 1008, 7: 12023}}
        p = self.preset(rows, (992, 127), {0: (5, 7), 2: (-1, 4)})
        original = p.SerializeToString()
        summary = server._preset_summary(p)
        self.assertEqual(p.SerializeToString(), original)
        with patch.object(server, "_conn", side_effect=AssertionError):
            pairs = server.predict_preset_resources(summary)["pairs"]
        self.assertEqual([x["layout_mask"] for x in pairs], [992, 127])
        self.assertEqual([len(x["items"]) for x in pairs], [10, 7])
        self.assertEqual([(i["bit"], i["core"]) for i in pairs[0]["items"] if i["kind"] == "block"],
                         [(0, 1), (1, 1), (4, 1), (5, 2), (8, 2), (9, 2)])
        self.assertEqual(pairs[1]["items"][0]["kind"], "mixer")
        self.assertTrue(all(i["core"] == 4 for i in pairs[1]["items"]))

    def test_same_topology_different_core_placements(self):
        rows = {2: {0: 1, 6: 18}, 3: {2: 1167, 3: 1}}
        for mask, cores in [(3, [4, 4, 3, 3]), (15, [4, 4, 4, 4])]:
            summary = server._preset_summary(self.preset(rows, (0, mask)))
            lower = server.predict_preset_resources(summary)["pairs"][1]
            self.assertEqual([n["core"] for n in lower["items"]], cores)
            self.assertEqual(lower["cores"][0]["cpu_percent"] == 0, mask == 15)

    def test_global_inhibition_uses_costs_even_with_sticky_word(self):
        upper = dict(enumerate([1167, 1167, 1, 1, 1, 1]))
        for rows, masks, gate, eq in [({0: upper}, (49, 0), False, False),
                                      ({0: upper, 2: {0: 1}}, (49, 1), False, True),
                                      ({0: {**upper, 6: 18}}, (14, 0), True, True)]:
            p = self.preset(rows, masks, words=(1, 0))
            summary = server._preset_summary(p)
            self.assertEqual(summary["dsp_layout"]["recompile_code_1"], [1])
            report = server.predict_preset_resources(summary)["pairs"][0]
            self.assertEqual(report["placement"], "device_layout")
            self.assertEqual(report["estimated_inhibited"], {"global_gate": gate, "global_eq": eq})

    def test_invalid_or_stale_mask_falls_back_per_pair(self):
        p = self.preset({0: {0: 1}, 2: {5: 1}}, (0, 1))
        for mask in ([], [0, 1], [0]):
            p.layout_code_1[:] = mask
            summary = server._preset_summary(p)
            report = server.predict_preset_resources(summary)["pairs"][0]
            self.assertEqual(report["placement"], "device_layout" if mask == [0] else "search")
        for change in ({"slot": 4}, {"model_hash": 18}):
            summary = server._preset_summary(p)
            summary["chains"][0]["blocks"][0].update(change)
            pairs = server.predict_preset_resources(summary)["pairs"]
            self.assertEqual([x["placement"] for x in pairs], ["search", "device_layout"])
        summary = server._preset_summary(p)
        summary["chains"][2]["split_points"] = [[2, 6]]
        self.assertEqual(server.predict_preset_resources(summary)["pairs"][1]["placement"], "search")

    def test_controlled_recall_matrix(self):
        upper = {0: dict(enumerate([1167, 1167, 1, 1, 1, 1]))}
        for lower in [{}, {2: {0: 1, 6: 18}, 3: {2: 1167, 3: 1}}]:
            for word1 in (0, 1):
                for word2 in (0, 1):
                    with self.subTest(lower=bool(lower), word1=word1, word2=word2):
                        p = self.preset({**upper, **lower}, (14, 3 if lower else 0), words=(word1, word2))
                        summary = server._preset_summary(p)
                        out = server.predict_preset_resources(summary)["pairs"][0]
                        self.assertEqual(out["layout_mask"], 14 if word1 else 49)
                        self.assertEqual(out["placement"], "device_layout" if word1 else "recompiled")
                        self.assertEqual(out["estimated_inhibited"],
                                         {"global_gate": bool(word1), "global_eq": bool(word1 or lower)})
                        self.assertEqual(summary["dsp_layout"]["recompile_code_2"], [word2])

    def test_new_grid_includes_local_routes_before_reporting_global_risk(self):
        grid = spec(1167, 1167, 1, 1, 1, 1)
        grid["chains"].extend(spec(1, row=2)["chains"])
        out = server.predict_preset_resources(grid)["pairs"][0]
        self.assertEqual(out["placement"], "search")
        self.assertEqual(out["estimated_inhibited"], {"global_gate": False, "global_eq": True})
        # Two heavy amps cannot reuse the same core.
        summary = server._preset_summary(self.preset({2: {0: 1167, 1: 1167}}, (0, 3)))
        self.assertEqual(server.predict_preset_resources(summary)["pairs"][1]["placement"], "search")


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        self.qc = QuadCortex(io=Mock())
        self.qc.send = Mock()
        self.preset = P.message_class("RecallPreset")().preset
        self.preset.chains.add().models.add(hash=5001)
        self.qc.get_current_preset = Mock(return_value=self.preset)
        self.qc.read_message = Mock(return_value=P.message_class("CompilerInhibitedModules")(
            action=P.ACTION["UPDATE"], global_gate=True, global_eq=False))

    def test_four_cores_and_filtered_meter_samples(self):
        def frame(cmd):
            msg = P.message_class(cmd)(action=P.ACTION["UPDATE"])
            return P.NAME_TO_CMD[cmd], msg, b"", b""

        load = frame("CPULoad")
        load[1].cpu_total_load = 60.45
        diag = frame("Diagnostics")
        for i in range(4):
            load[1].chains.add().columns.add(cpu_load=.25, is_on_core2=bool(i % 2))
            getattr(diag[1], f"SOC{i//2+1}Core{i%2+1}Diagnostics").process_cpu = 10 + i

        def meter(value):
            f = frame("Grid")
            f[1].update_type = f[1].METER_UPDATE
            m = f[1].preset.chains.add(row=0).models.add(column=0)
            m.params.add(index=6).param_values.add(float_value=value)
            return f

        echo = meter(0)
        echo[1].request_id = 123
        self.qc._pending = [meter(.1), echo]
        def collect(_):
            if self.qc.send.called:
                self.qc.read_message.assert_called_once()
                self.qc._pending.extend([diag, load, meter(.739), meter(1)])
        self.qc._collect = collect
        with patch("qc_mcp.telemetry.time.monotonic", side_effect=[0, 2, 2, 2, 4]):
            result = telemetry.sample(self.qc, meters=True)
        self.assertEqual([x["core"] for x in result["blocks"]], [1, 2, 3, 4])
        self.assertEqual([x["percent"] for x in result["cores"]], [10, 11, 12, 13])
        self.assertEqual(result["inhibited"], {"global_gate": True, "global_eq": False})
        self.assertEqual(result["meters"][0]["peak_reduction_db"], 13.05)
        self.assertEqual(result["meters"][0]["samples"], 2)
        self.assertFalse(result["shared_meter_stream"])
        self.assertEqual(self.qc._pending, [echo])
        self.assertIn("GridModelMeter", [args[0] for args, _ in self.qc.send.call_args_list])

    def test_existing_shared_streams_remain_subscribed(self):
        self.preset.chains[0].models.add(hash=5001)
        def collect(_):
            for name in ("CPULoad", "Diagnostics", "Grid"):
                msg = P.message_class(name)(action=P.ACTION["UPDATE"])
                if name == "Grid":
                    msg.update_type = msg.METER_UPDATE
                    model = msg.preset.chains.add(row=0).models.add(column=0)
                    model.params.add(index=6).param_values.add(float_value=.8)
                self.qc._pending.append((P.NAME_TO_CMD[name], msg, b"", b""))
        self.qc._collect = collect
        events = []
        with patch("qc_mcp.telemetry.time.monotonic", side_effect=[0, 0, 2, 2, 2, 4]):
            out = telemetry.sample(self.qc, meters=True, emit=events.append)
        self.assertEqual(out["meters"][0]["samples"], 1)
        self.assertTrue(out["shared_meter_stream"])
        self.assertEqual(out["meters"][1]["samples"], 0)
        self.assertIsNone(out["meters"][1]["peak_reduction_db"])
        self.assertEqual(events, [{"event": "reduction", "meters": out["meters"]}])
        self.assertEqual(events[0]["meters"][0]["last_reduction_db"], 10)
        self.qc.send.assert_not_called()

    def test_missing_telemetry_and_cleanup(self):
        self.qc.read_message.return_value = None
        self.qc._collect = Mock()
        with patch("qc_mcp.telemetry.time.monotonic", side_effect=[0, 2, 2, 4]):
            out = telemetry.sample(self.qc, meters=True)
        self.assertIsNone(out["inhibited"])
        self.assertEqual(out["cores"], [])
        self.assertIsNone(out["meters"][0]["peak_reduction_db"])
        self.qc.send.reset_mock()
        self.qc._collect.side_effect = [RuntimeError("dropped")]
        with patch("qc_mcp.telemetry.time.monotonic", side_effect=[0, 2, 2, 2]), self.assertRaisesRegex(RuntimeError, "dropped"):
            telemetry.sample(self.qc, meters=True)
        for cmd in ("GridModelMeter", "Diagnostics"):
            self.assertEqual([m.action for (name, m), _ in self.qc.send.call_args_list if name == cmd],
                             [P.ACTION["CREATE"], P.ACTION["DELETE"]])

    def test_live_edit_invalidates_reading_and_keeps_reply(self):
        scene = P.message_class("Scene")(action=P.ACTION["UPDATE"], selected_scene=1)
        edit = P.message_class("Grid")(action=P.ACTION["UPDATE"], request_id=54)
        edit.preset.chains.add(row=0).models.add(column=0).params.add(index=5)
        for name, message in (("Scene", scene), ("Grid", edit)):
            with self.subTest(name=name):
                frame = (P.NAME_TO_CMD[name], message, b"", b"")
                self.qc._pending = []
                self.qc._collect = lambda _: self.qc._pending.append(frame)
                with patch("qc_mcp.telemetry.time.monotonic", side_effect=[0, 2, 2, 2, 4]):
                    with self.assertRaisesRegex(telemetry.QCError, "scene or grid changed"):
                        telemetry.sample(self.qc, meters=True, emit=self.fail)
                self.assertEqual(self.qc._pending, [frame])

    def test_edits_outside_hold_window_invalidate_reading_but_old_replies_do_not(self):
        scene = P.message_class("Scene")(action=P.ACTION["UPDATE"], selected_scene=1)
        frame = (P.NAME_TO_CMD["Scene"], scene, b"", b"")
        for phase in ("before", "initial", "listen", "compiler", "verify"):
            with self.subTest(phase=phase):
                self.qc._pending = [frame]
                def step(name, result=None):
                    if phase == name:
                        self.qc._pending.append(frame)
                    return result
                reads = iter(("initial", "verify"))
                self.qc.get_current_preset.side_effect = lambda: step(next(reads), self.preset)
                self.qc.read_message.side_effect = lambda *a, **k: step("compiler")
                self.qc._collect = lambda _: step("listen")
                with patch("qc_mcp.telemetry.time.monotonic", side_effect=[0, 0, 2, 2, 4]):
                    if phase == "before":
                        telemetry.sample(self.qc, meters=True)
                    else:
                        with self.assertRaisesRegex(telemetry.QCError, "scene or grid changed"):
                            telemetry.sample(self.qc, meters=True)
                self.assertEqual(self.qc._pending, [frame] if phase == "before" else [frame, frame])

    def test_capture_key_changes_without_an_edit_echo_or_model_change(self):
        def capture(key):
            preset = P.message_class("RecallPreset")().preset
            model = preset.chains.add().models.add(hash=QuadCortex.CAPTURE_V1)
            for _ in range(QuadCortex.CAPTURE_FILE_NAME_PARAM):
                model.params.add()
            model.params.add().param_values.add(string_value=key * 64 + "Same name")
            return preset
        self.qc.get_current_preset.side_effect = [capture("a"), capture("b")]
        with patch("qc_mcp.telemetry.time.monotonic", side_effect=[0, 2, 2, 4]):
            with self.assertRaisesRegex(telemetry.QCError, "grid changed"):
                telemetry.sample(self.qc)

    def test_release_meters_before_grid_verification(self):
        def grid():
            if self.qc.send.called:
                self.assertEqual(self.qc.send.call_args.args[1].action, P.ACTION["DELETE"])
                return P.message_class("RecallPreset")().preset
            return self.preset

        self.qc.get_current_preset.side_effect = grid
        with patch.object(telemetry, "_collect", return_value={"CPULoad": [], "Diagnostics": [], "Grid": []}):
            with self.assertRaisesRegex(telemetry.QCError, "grid changed"):
                telemetry.sample(self.qc, meters=True)


if __name__ == "__main__":
    result = unittest.main(exit=False).result
    print(f"{result.testsRun - len(result.failures) - len(result.errors)}/{result.testsRun} passed")
    sys.exit(not result.wasSuccessful())
