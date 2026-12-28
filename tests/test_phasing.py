"""Offline measurements and working-grid safety for Patchbay Phasing."""
import base64
import os
import sys
import threading
import unittest
from contextlib import nullcontext
from copy import deepcopy
from unittest.mock import patch

try:
    import numpy as np
except ImportError:
    np = None

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
from qc_mcp import phasing, preset

play_and_record = phasing.audio_io.play_and_record


class Device:
    device_id = None
    _io_lock = threading.RLock()

    def __init__(self):
        self.bp = preset.BinaryPreset()
        for row in range(4):
            chain = self.bp.chains.add(in_portid=int(row < 2), out_portid=19 if row == 0 else 0)
            by = self.bp.bypass.add()
            for _ in range(8):
                chain.models.add()
                by.colBypass.add().sceneBypass.add(bypass=False)
            if row > 1:
                continue
            self.add_block(1166, row, 2, {})
            self.add_block(12037, row, 3, {18: .5})
        self.add_block(6008, 0, 7, {0: .25})
        self.bp.chains[0].split_control_points.add(split=-1, mix=5)

    def get_current_preset(self):
        return deepcopy(self.bp)

    def get_setlist_position(self):
        return dict(folder_key='test', position=0)

    def _active_scene(self):
        return 0

    def add_block(self, model, row, col, params):
        m = self.bp.chains[row].models[col]
        assert not m.hash
        m.hash = model
        if model == phasing.SEND:
            params = {0: 1., 1: 1.}
        if model == phasing.BLEND:
            params = {4: 0., 6: 0.}
        for i in range(max(params, default=-1)+1):
            m.params.add().param_values.add(float_value=params.get(i, 0))

    def delete_block(self, row, col):
        self.bp.chains[row].models[col].Clear()

    def remove_split(self, row):
        self.bp.chains[row].ClearField("split_control_points")

    def set_split_points(self, row, split, mix):
        self.bp.chains[row].split_control_points.add(split=split, mix=mix)

    def set_routing(self, row, **ports):
        for k, v in ports.items():
            setattr(self.bp.chains[row], k, v)

    def set_param(self, row, col, idx, value):
        self.bp.chains[row].models[col].params[idx].param_values[0].float_value = value
        if (row, col, idx) == (3, 7, 6):
            models = [m for ch in self.bp.chains for m in ch.models if m.hash][:-1]
            for m in models:
                m.ClearField('sidechain_source_flag')
            if value:
                models[round(value * (len(models)+13))-14].sidechain_source_flag = True


@unittest.skipIf(np is None, "Install the audio extra for signal tests")
class ReferenceTests(unittest.TestCase):
    def test_wav_uses_strongest_two_seconds_on_input_one(self):
        left = np.zeros(3 * phasing.RATE, dtype="<f4")
        left[phasing.RATE:] = .08
        channels = [base64.b64encode(x).decode() for x in (left, -left)]
        sample = phasing._stimulus({"channels": channels})
        self.assertEqual(sample.shape, (2 * phasing.RATE,))
        np.testing.assert_allclose(sample[240:-240], .08)
        with self.assertRaises(ValueError):
            phasing._stimulus({"channels": [base64.b64encode(np.array([np.nan], "<f4")).decode()]})


@unittest.skipIf(np is None, "Install the audio extra for signal tests")
class PhasingTests(unittest.TestCase):
    def setUp(self):
        self.qc = Device()
        self.original = self.qc.get_current_preset()
        self.phase = phasing.Phasing(self.qc, lambda event: None)
        self.x = np.random.default_rng(42).normal(0, .05, 48000)
        for obj, name, value in [
            (phasing, '_stimulus', self.x),
            (phasing.audio_io, 'find_device', dict(inputs=8, outputs=8)),
            (phasing.audio_io, 'play_and_record', (np.stack([self.x]*2, axis=1), 48000)),
            (phasing.time, 'sleep', None),
        ]:
            mock = patch.object(obj, name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_pairs_and_global_optimum(self):
        slots = [dict(row=i, column=4) for i in range(3)]
        analysis = phasing.analyse(np.stack([self.x, -.5*self.x, self.x]), slots)
        self.assertEqual(len(analysis['pairs']), 3)
        self.assertEqual(analysis['proposed'], [slots[1]])
        self.assertAlmostEqual(analysis['gain'], 4.44, places=2)
        self.assertEqual(analysis['pairs'][0]['correlation'], -1)
        self.assertTrue(all(abs(v) == 180 for v in analysis['pairs'][0]['degrees']))
        self.assertGreater(min(analysis['predicted']), 0)
        self.assertFalse(phasing.analyse(np.stack([self.x]*2), slots[:2])['proposed'])
        with self.assertRaises(ValueError):
            phasing.analyse(np.stack([self.x, self.x*0]), slots[:2])

    def test_phase_spectrum_and_stereo_power(self):
        tone = np.sin(2 * np.pi * 1000 * np.arange(48000) / 48000)
        stereo = phasing.stereo_spectrum(np.column_stack([tone, -tone]))
        self.assertEqual(len(stereo), 85)
        self.assertAlmostEqual(stereo[48], -3.01)
        result = phasing.analyse(np.stack([tone, -.5*tone]), [None, dict(row=1, column=4)])
        self.assertIsNone(result['phaseSpectrum'][0])
        self.assertAlmostEqual(result['phaseSpectrum'][48], -6.99)
        self.assertAlmostEqual(result['predictedSpectrum'][48], 2.55)

    def test_no_insertion_after_merge_or_over_existing_block(self):
        self.qc.add_block(27, 1, 4, {})
        bp = self.qc.bp
        _, taps, slots, *_ = phasing.layout(bp, 0)
        self.assertEqual(taps, [(0, 4), (1, 3)])
        self.assertEqual(slots, [dict(row=0, column=4), None])
        for mix in (3, 4):
            bp.chains[0].split_control_points[0].mix = mix
            _, taps, slots, *_ = phasing.layout(bp, 0)
            self.assertEqual(taps, [(0, 3), (1, 3)])
            self.assertEqual(slots, [None, None])

    def test_full_row_can_tap_last_cab_but_never_overwrite_receiver(self):
        self.qc.bp.chains[0].ClearField('split_control_points')
        self.qc.delete_block(1, 3)
        for col in (0, 1, 3, 4, 5, 6):
            self.qc.add_block(27, 1, col, {})
        self.qc.add_block(12037, 1, 7, {18: .5})
        _, taps, slots, *_ = phasing.layout(self.qc.bp, 0)
        self.assertEqual(taps[1], (1, 7))
        self.assertIsNone(slots[1])
        self.qc.add_block(7001, 3, 7, {})
        with patch.object(self.qc, 'set_routing') as route, self.assertRaisesRegex(ValueError, 'column 8'):
            self.phase.scan(dict(riff=''))
        route.assert_not_called()

    def test_dense_grid_measures_cabs_without_free_doctor_slots(self):
        bp = self.qc.bp
        bp.chains[0].split_control_points[0].mix = 3
        bp.chains[2].split_control_points.add(split=1, mix=-1)
        bp.chains[3].out_portid = 19
        self.qc.add_block(14000, 3, 1, {5: 0.})
        bp.chains[3].models[1].params[5].param_values[0].string_value = 'a'*64 + 'Comet'
        self.qc.add_block(7004, 3, 2, {})
        self.qc.add_block(12037, 3, 3, {18: .5})
        self.qc.add_block(8008, 3, 4, {})
        original = self.qc.get_current_preset()
        seen = []

        def capture():
            row, = [r for r, ch in enumerate(bp.chains) if ch.models[3].sidechain_source_flag]
            seen.append(row)
            self.assertFalse(any(m.hash == phasing.SEND for ch in bp.chains for m in ch.models))
            self.assertEqual(bp.chains[3].out_portid, 15)
            return self.x if row != 1 else -.5*self.x

        with patch.object(phasing, '_stream', return_value=nullcontext(capture)):
            take = self.phase.scan(dict(riff=''))['take']
        self.assertEqual(seen, [0, 0, 1, 1, 3, 3])
        self.assertEqual(take['amps'][2]['name'], 'Comet')
        self.assertTrue(take['measurementOnly'])
        self.assertFalse(take['proposed'])
        self.assertEqual(original, bp)

    def test_unstable_first_branch_blocks_proposal_and_restores_grid(self):
        takes = iter([self.x, -self.x, self.x, self.x])
        with patch.object(phasing, '_stream', return_value=nullcontext(takes.__next__)):
            with self.assertRaisesRegex(ValueError, 'differ on R1'):
                self.phase.scan(dict(riff=''))
        self.assertEqual(self.original, self.qc.bp)
        self.assertIsNone(self.phase.token)

    def lower_mix(self):
        lower = self.qc.bp.chains[2]
        lower.split_control_points.add(split=-1, mix=0)
        mixer = lower.mixer.add(hash=11000)
        for value in [10/13, .5, 10/13, .5, 0, 10/13, 0, 0]:
            mixer.params.add().param_values.add(float_value=value)
        return mixer

    def test_refuse_custom_lower_mixer_before_routing(self):
        self.lower_mix().params[4].param_values[0].float_value = 1.
        with patch.object(self.qc, 'set_routing') as route, self.assertRaisesRegex(ValueError, 'mixer'):
            self.phase.scan(dict(riff=''))
        route.assert_not_called()

    def test_capture_before_cab_and_shared_outputs(self):
        bp = self.qc.bp
        bp.chains[1].out_portid = 19
        bp.chains[0].ClearField('split_control_points')
        for col, name in [(1, 'Drive'), (2, 'Amp')]:
            self.qc.delete_block(0, col)
            self.qc.add_block(14000, 0, col, {5: 0.})
            bp.chains[0].models[col].params[5].param_values[0].string_value = 'a'*64 + name
        original = self.qc.get_current_preset()

        def wet(*args, **kwargs):
            self.assertEqual([ch.out_portid for ch in bp.chains], [14, 14, 0, 0])
            return np.column_stack([self.x, self.x]), 48000

        with patch.object(phasing.audio_io, 'play_and_record', wet), patch.object(
                phasing, '_stream', return_value=nullcontext(lambda: self.x)):
            take = self.phase.scan(dict(riff=''))['take']
        self.assertEqual(take['amps'][0]['name'], 'Amp')
        self.assertEqual(original, bp)
        bp.chains[1].out_portid = 3
        with self.assertRaisesRegex(ValueError, 'shared output'):
            self.phase.scan(dict(riff=''))

    def test_sends_before_mixer_and_separate_stereo_recording(self):
        self.lower_mix()
        original = self.qc.get_current_preset()
        seen = []

        def wet(*args, **kwargs):
            bp = self.qc.bp
            self.assertEqual(bp.chains[0].out_portid, 14)
            self.assertEqual(bp.chains[2], original.chains[2])
            self.assertEqual(bp.chains[3], original.chains[3])
            self.assertFalse(any(ch.models[4].hash == phasing.SEND for ch in bp.chains))
            y = self.x
            if bp.chains[1].models[4].hash == phasing.DOCTOR and phasing._value(bp, (1, 4, 0)):
                y = 1.2*self.x
            return np.column_stack([y, -y]), 48000

        def capture():
            bp = self.qc.bp
            self.assertEqual([c.in_portid for c in bp.chains], [12, 12, 0, 0])
            self.assertEqual(bp.chains[3].out_portid, 15)
            self.assertFalse(bp.chains[2].split_control_points)
            self.assertEqual(phasing._value(bp, (0, 7, 0)), .25)
            self.assertEqual(phasing._value(bp, (3, 7, 4)), 1)
            row, = [r for r, ch in enumerate(bp.chains) if ch.models[4].sidechain_source_flag]
            model = bp.chains[row].models[4].hash
            seen.append((row, model))
            if model == phasing.SEND:
                self.assertEqual(phasing._value(bp, (row, 4, 0)), 0)
            return self.x if not row or model == phasing.DOCTOR else -.5*self.x

        with patch.object(phasing, '_stream', return_value=nullcontext(capture)), patch.object(
                phasing.audio_io, 'play_and_record', wet):
            before = self.phase.scan(dict(riff=''))['take']
            self.assertEqual(seen, [(0, 13000)]*2 + [(1, 13000)]*2)
            self.assertEqual(before['stereoSpectrum'], phasing.stereo_spectrum(np.column_stack([self.x, -self.x])))
            self.assertEqual(original, self.qc.bp)
            after = self.phase.apply(before)['take']
            self.assertEqual(seen[-1], (1, phasing.DOCTOR))
            self.phase.undo(after)
            self.assertEqual(original, self.qc.bp)

    def test_failed_usb_recording_restores_all_inputs_sends_and_mix(self):
        self.lower_mix()
        original = self.qc.get_current_preset()

        def fail():
            self.assertTrue(self.qc.bp.chains[0].models[4].sidechain_source_flag)
            raise RuntimeError('dropout')

        with patch.object(phasing, '_stream', return_value=nullcontext(fail)), self.assertRaisesRegex(
                RuntimeError, 'dropout'):
            self.phase.scan(dict(riff=''))
        self.assertEqual(original, self.qc.bp)

    def test_device_disappears_between_stereo_and_taps(self):
        dev = dict(index=2, inputs=8, outputs=8)
        with patch.object(phasing.audio_io, 'find_device', side_effect=[dev, RuntimeError('unplugged')]), \
                patch.object(phasing.audio_io, '_sd') as sd:
            sd.return_value.Stream.side_effect = AssertionError('stale device index')
            with self.assertRaisesRegex(RuntimeError, 'unplugged'):
                self.phase.scan(dict(riff=''))
        self.assertEqual(self.original, self.qc.bp)

    def test_stereo_dropout_invalidates_trial_and_rolls_back(self):
        with patch.object(self.phase, '_isolate', return_value=np.stack([self.x]*2)):
            before = self.phase.scan(dict(riff=''))['take']
        with patch.object(self.phase, '_isolate', return_value=np.stack([self.x]*2)), \
                patch.object(phasing.audio_io, 'play_and_record', play_and_record), \
                patch.object(phasing.audio_io, 'find_device', return_value=dict(index=2, inputs=8, outputs=8)), \
                patch.object(phasing.audio_io, '_sd') as sd:
            sd.return_value.playrec.return_value = np.column_stack([self.x]*2)
            sd.return_value.wait.return_value = 'input overflow'
            with self.assertRaisesRegex(RuntimeError, 'dropped samples'):
                self.phase.apply(before)
        self.assertEqual(self.original, self.qc.bp)

    def test_refuse_unverified_source_and_restore(self):
        write = self.qc.set_param

        def ignore_source(row, col, idx, value):
            if idx != 6:
                write(row, col, idx, value)

        with patch.object(self.qc, 'set_param', ignore_source), patch.object(
                phasing, '_stream', return_value=nullcontext(None)), self.assertRaisesRegex(
                RuntimeError, 'verify the USB tap'):
            self.phase.scan(dict(riff=''))
        self.assertEqual(self.original, self.qc.bp)

    def test_wrong_source_is_cleared_even_if_tap_check_fails(self):
        write = self.qc.set_param

        def wrong_source(row, col, idx, value):
            # The receiver picked an existing amp instead of the temporary Send.
            if idx == 6 and value:
                self.qc.bp.chains[0].models[2].sidechain_source_flag = True
            else:
                write(row, col, idx, value)

        with patch.object(self.qc, 'set_param', wrong_source), patch.object(
                phasing, '_stream', return_value=nullcontext(None)), self.assertRaisesRegex(
                RuntimeError, 'verify the USB tap'):
            self.phase.scan(dict(riff=''))
        self.assertEqual(self.original, self.qc.bp)

    def test_scene_change_aborts_trial_but_removes_insert_on_same_preset(self):
        with patch.object(self.phase, '_isolate', return_value=np.stack([self.x]*2)):
            before = self.phase.scan(dict(riff=''))['take']

        def change_scene(*args, **kwargs):
            self.qc._active_scene = lambda: 1
            return np.column_stack([self.x]*2), 48000

        with patch.object(phasing.audio_io, 'play_and_record', change_scene), self.assertRaisesRegex(
                RuntimeError, 'active scene'):
            self.phase.apply(before)
        self.assertEqual(self.original, self.qc.bp)

    def test_rollback_never_deletes_from_another_preset(self):
        with patch.object(self.phase, '_isolate', return_value=np.stack([self.x]*2)):
            before = self.phase.scan(dict(riff=''))['take']

        def recall(*args, **kwargs):
            self.qc.get_setlist_position = lambda: dict(folder_key='test', position=1)
            raise RuntimeError('recall')

        with patch.object(phasing.audio_io, 'play_and_record', recall), patch.object(
                self.qc, 'delete_block') as delete, self.assertRaisesRegex(RuntimeError, 'intended preset'):
            self.phase.apply(before)
        delete.assert_not_called()

    def test_edit_during_insertion_is_preserved_and_invalidates_comparison(self):
        insert = self.qc.add_block

        def edit(*args, **kwargs):
            insert(*args, **kwargs)
            self.qc.set_param(0, 7, 0, .75)

        with patch.object(self.phase, '_isolate', return_value=np.stack([self.x]*2)):
            before = self.phase.scan(dict(riff=''))['take']
            with patch.object(self.qc, 'add_block', edit), self.stereo(1.3, 1, 1.3), \
                    self.assertRaisesRegex(RuntimeError, 'Grid differs'):
                self.phase.apply(before)
        self.assertEqual(phasing._value(self.qc.bp, (0, 7, 0)), .75)
        self.assertFalse(self.qc.bp.chains[1].models[4].hash)

    def test_dsp_reassignment_refreshes_token_but_other_changes_fail(self):
        def reassign(*args):
            self.qc.bp.layout_code_1.append(56)
            return np.stack([self.x, -.5*self.x])

        with patch.object(self.phase, '_isolate', reassign):
            before = self.phase.scan(dict(riff=''))['take']
        self.assertTrue(before['layoutChanged'])
        self.phase._check(before)
        self.qc.bp.chains[0].out_portid = 15
        with self.assertRaisesRegex(RuntimeError, 'Grid differs'):
            phasing._verify_grid(self.qc.bp, self.original)

    def test_legacy_version_stamps_are_separate_from_layout_and_parameter_changes(self):
        for field in ('modified_version', 'oldest_compatible_version'):
            getattr(self.original, field).append('2.0.0')
            getattr(self.qc.bp, field).append('4.2.0')
        self.assertFalse(phasing._verify_grid(self.qc.bp, self.original))
        self.qc.set_param(0, 3, 18, .4)
        with self.assertRaisesRegex(RuntimeError, 'Grid differs'):
            phasing._verify_grid(self.qc.bp, self.original)

    def stereo(self, *levels):
        return patch.object(phasing.audio_io, 'play_and_record', side_effect=[
            (np.column_stack([self.x, -self.x])*level, 48000) for level in levels])

    def test_stereo_loses_despite_stronger_cab_sum(self):
        bad = np.stack([self.x, -.5*self.x])
        good = np.stack([self.x, .5*self.x])
        with patch.object(self.phase, '_isolate', side_effect=[bad, good]), self.stereo(1, .7, .8, .8):
            before = self.phase.scan(dict(riff=''))['take']
            after = self.phase.apply(before)['take']
        self.assertGreater(after['sumDb'], before['sumDb'])
        self.assertFalse(after['kept'])
        self.assertLess(after['measuredGain'], 0)
        self.assertEqual(self.original, self.qc.bp)
        self.assertFalse(after['token'])

    def test_stereo_can_win_without_a_cab_prediction(self):
        with patch.object(self.phase, '_isolate', return_value=np.stack([self.x]*2)), self.stereo(1, 1.3, 1, 1.3):
            before = self.phase.scan(dict(riff=''))['take']
            self.assertFalse(before['proposed'])
            after = self.phase.apply(before)['take']
            self.assertTrue(after['kept'])
            self.assertEqual(after['normalRows'], [])
            self.assertAlmostEqual(after['measuredGain'], 2.28)
            self.phase.undo(after)
        self.assertEqual(self.original, self.qc.bp)

    def test_marginal_gain_channel_loss_or_failed_confirmation_reverts(self):
        for levels in [(1, 1.01, 1, 1.01), (1, (1.5, .8), .7, (1.5, .8)), (1, 1.3, 1, .95)]:
            with patch.object(self.phase, '_isolate', return_value=np.stack([self.x]*2)), self.stereo(*levels):
                before = self.phase.scan(dict(riff=''))['take']
                after = self.phase.apply(before)['take']
                self.assertFalse(after['kept'])
                self.assertEqual(self.original, self.qc.bp)

    def test_best_eligible_stereo_combination_wins_with_three_amps(self):
        self.qc.bp.chains[2].in_portid = 1
        self.qc.bp.chains[2].out_portid = 19
        self.qc.add_block(1166, 2, 2, {})
        self.qc.add_block(12037, 2, 3, {18: .5})
        original = self.qc.get_current_preset()
        # Both inverted gives the largest total, but sacrifices the right side.
        with patch.object(self.phase, '_isolate', return_value=np.stack([self.x]*3)), self.stereo(
                1, (2, .5), 1.05, 1.3, .9, 1.29):
            before = self.phase.scan(dict(riff=''))['take']
            after = self.phase.apply(before)['take']
            self.assertTrue(after['kept'])
            self.assertEqual([t['inverted'] for t in after['trials']], [[1, 2], [1], [2], []])
            self.assertEqual(after['normalRows'], [1])
            self.assertEqual(phasing._value(self.qc.bp, (1, 4, 0)), 0)
            self.assertEqual(phasing._value(self.qc.bp, (2, 4, 0)), 1)
            self.phase.undo(after)
        self.assertEqual(self.qc.bp, original)

    def test_clipped_trial_restores_before_returning_error(self):
        with patch.object(self.phase, '_isolate', return_value=np.stack([self.x]*2)), self.stereo(1, 10):
            before = self.phase.scan(dict(riff=''))['take']
            with self.assertRaisesRegex(ValueError, 'clipped'):
                self.phase.apply(before)
        self.assertEqual(self.qc.bp, self.original)

    def test_recheck_polarity_then_undo(self):
        bad = np.stack([self.x, -.5*self.x])
        good = np.stack([self.x, .5*self.x])
        with patch.object(self.phase, '_isolate', side_effect=[bad, good]), self.stereo(1, .7, 1.2, 1.2):
            before = self.phase.scan(dict(riff=''))['take']
            self.assertEqual(self.original, self.qc.bp)
            after = self.phase.apply(before)['take']
            self.assertGreater(after['measuredGain'], 0)
            self.assertEqual(after['normalRows'], [1])
            self.assertEqual(phasing._value(self.qc.bp, (1, 4, 0)), 0)
            self.assertTrue(after['audio'].startswith('UklG'))
            with self.assertRaises(RuntimeError):
                self.phase.undo(before)
            self.assertFalse(self.phase.undo(after)['take']['layoutChanged'])
            self.assertEqual(self.original, self.qc.bp)

    def test_reject_stale_grid_and_roll_back_failed_apply(self):
        with patch.object(self.phase, '_isolate', side_effect=[np.stack([self.x, -.5*self.x]), RuntimeError('lost')]):
            before = self.phase.scan(dict(riff=''))['take']
            self.qc.add_block(27, 1, 4, {})
            with self.assertRaisesRegex(RuntimeError, 'changed'):
                self.phase.apply(before)
            self.assertEqual(self.qc.bp.chains[1].models[4].hash, 27)
            self.qc.delete_block(1, 4)
            with self.assertRaisesRegex(RuntimeError, 'lost'):
                self.phase.apply(before)
            self.assertEqual(self.original, self.qc.bp)


if __name__ == '__main__':
    unittest.main()
