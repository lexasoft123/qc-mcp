"""Offline DAW reference for the 4.2 full-size and mini MIDI implementations."""
import re

from .midi import control


def address(slot, setlist, channel, mini):
    width = 4 if mini else 8
    match = re.fullmatch(r"([1-9][0-9]?)([A-H])", slot.strip().upper())
    if not match or ord(match[2]) - 65 >= width:
        raise ValueError("Use a bank and letter, e.g. 3B. Mini uses A–D, full-size A–H.")
    pos = (int(match[1]) - 1) * width + ord(match[2]) - 65
    if pos >= 256 or not 0 <= setlist <= 12 or not 1 <= channel <= 16:
        raise ValueError("Use position 0–255, setlist 0–12 and channel 1–16")
    msb, pc = divmod(pos, 128)
    return {
        "position": pos,
        "send_midi_pc": dict(bank_msb=msb, bank_lsb=setlist, program=pc, channel=channel),
        "ordered_bytes": [[0xB0 + channel - 1, 0, msb], [0xB0 + channel - 1, 32, setlist],
                          [0xC0 + channel - 1, pc]],
        "if_all_three_daw_fields_start_at_1": dict(bank=msb+1, sub_bank=setlist+1, program=pc+1),
    }


def guide(topic, mini):
    cc = {
        0: "Preset group 0 or 1. Send before CC32 and PC.",
        1: "Expression 1, 0 heel through 127 toe.",
        2: "Expression 2, 0 heel through 127 toe." + (" MIDI only on mini." if mini else ""),
        32: "Setlist 0 factory, 1 My Presets, 2–12 user setlists.",
        43: ("Scenes A–D on pages I and II = 0–3 and 4–7." if mini else "Scenes A–H = 0–7.")
            + " Send after the preset finishes loading.",
        44: "Tap tempo. One event per tap, any value.",
        45: "Tuner. 0–63 close, 64–127 open.",
        46: "Gig View. 0–63 close, 64–127 open.",
        47: "Mode IDs 0/1/2 normally preset/scene/stomp. Empty slots do nothing.",
        48: "Looper X editor. 0–63 close, 64–127 open.",
        52: "Punch toggle 64–127. Momentary release 0–63 punches out.",
        53: "Record/overdub 64–127. Momentary release 0–63 stops recording.",
        57: "Duplicate timing 0 free, 1 synced.",
        58: "Quantize 0 off, 1–8 beats, 9 sixteen beats.",
        59: "Clock start 0 free, 1 synced. Clock may trigger loop recording.",
        60: "Looper view 0 perform, 1 parameters.",
        61: "Routing 0 grid, 1/2 inputs, 3/4 returns, 5 input pair, 6 return pair, "
            "7–10 outputs 1–4, 11 outputs 1/2, 12 outputs 3/4, 13 multi out.",
        62: "Ignore duplicate PC. 0–63 off, 64–127 on. Also affects repeated bank selection.",
        63: "Preset in current setlist, 0 previous, 1 next.",
    }
    for i, letter in enumerate("ABCDABCD" if mini else "ABCDEFGH"):
        page = f" page {i//4 + 1}" if mini else ""
        cc[35+i] = f"Press switch {letter}{page}, any value. Do not send a second release event."
    if mini:
        cc[64] = "Switch page 0–63 I, 64–127 II."
    for n, label in ((49, "Duplicate"), (50, "One shot"), (51, "Half speed"),
                     (54, "Play/stop"), (55, "Reverse"), (56, "Undo/redo")):
        cc[n] = f"Looper X {label}, toggle once with 64–127."
    for i in range(4):
        cc[65+i] = f"Grid row {i+1}. Values in grid table."
    grid = {}
    for action, col in [("gate", None), *(("block", i) for i in range(8)), ("mute", None), ("solo", None)]:
        key = action if col is None else f"slot {col+1}"
        start = control(action, 0, col, False)[1]
        grid[key] = {"off": [start, start+4], "on": [start+5, start+9]}
    sections = {
        "setup": [
            "Use USB-C or 3.5 mm TRS MIDI Type A." if mini else "Use USB-B or 5-pin DIN MIDI.",
            "Select the Quad Cortex MIDI port, separate from audio. USB needs MIDI over USB on. "
            "For hardware MIDI connect interface OUT to QC IN and QC OUT to interface IN.",
            "Route a MIDI track to the QC on its input channel (1–16 or Omni). "
            "Keep its input off to avoid echo. Use a separate audio track to hear the QC.",
            "To control software, enable QC MIDI input in the DAW. Route to the plugin or MIDI Learn, "
            "not back to QC. Keep Thru off for Preset MIDI Out. Disable duplicate monitoring routes.",
            "Run midi_daw_check. Test with one scene CC on a clean preset. "
            "Record the starting scene first. Explicitly confirm before sending or changing settings.",
        ],
        "settings": {
            "path": "Grid menu > Settings > Device > MIDI. Read get_midi_settings before changes. "
                    "Global edits can persist even without a preset save.",
            "midi_channel": "0 Omni, 1–16 specific input channel. Each outgoing slot has its own channel.",
            "midi_over_usb": "Enable for USB messages and USB clock.",
            "midi_thru": "0 off, 1 on, 2 merge (full-size only). On the Mini use 0 or 1. "
                         "Switch off for Preset MIDI Out and MCP USB sends.",
            "ignore_duplicate_pc": "Enable to avoid reloading the same preset on repeated recall.",
            "internal_midi_clock_enabled": "Internal clock. Enable when QC supplies tempo.",
            "midi_clock_in_enabled": "Receive external clock. Blue tempo LED when receiving.",
            "midi_clock_out": "0 off, 1 hardware MIDI, 2 USB, 3 both. Red tempo LED when sending.",
        },
        "presets": [
            "Use midi_preset_address for a displayed bank/letter. Send CC0, then CC32, then PC. "
            "Real MIDI values start at zero. Check which DAW fields start at one.",
            "Position 0–255 splits into group position//128 and PC position%128. "
            "Each bank has " + ("4 slots A–D." if mini else "8 slots A–H."),
            "Confirm the setlist and slot exist using search_directory. Put recall events ahead of "
            "the downbeat, then send CC43 for the scene. Allow the preset to load. Avoid unsaved edits.",
            "Use discrete steps, not ramps, for switches and scenes. Repeat explicit states after "
            "timeline jumps. A toggle can invert the intended state on a second pass.",
        ],
        "cc": {str(n): cc[n] for n in sorted(cc)},
        "grid": {"rows": "CC65–68 = rows 1–4. Ranges inclusive. Off bypasses a gate or effect. "
                 "Mute/solo need an active final output. MCP row/column indices start at zero.",
                 "values": grid},
        "clock": [
            "Choose one clock source. With DAW as master send MIDI Clock to QC, enable QC "
            "midi_clock_in_enabled, set midi_clock_out=0, start transport and check get_tempo.",
            "With QC as master disable incoming clock, enable internal clock and select midi_clock_out "
            "1 hardware MIDI, 2 USB or 3 both. Enable external sync only if the DAW accepts MIDI Clock.",
            "MIDI Clock carries tempo, not audio sample rate or MTC. Avoid sending clock back. "
            "Check Looper X Clock Start before pressing Play.",
        ],
        "out": [
            "Read get_preset_midi_out first. set_preset_midi_out edits the working preset. "
            "Twelve slots per source. -1 load, 0–7 switches, 8/9 expression. Channel 1–16.",
            "CC Absolute sends a value or EXP range. CC Toggle alternates minimum and maximum. "
            "PC supports optional bank MSB/LSB. Use kind=none to clear.",
            "CC Relative is for rotating a switch. Configure the plugin for 64-centered relative "
            "input. 63 decreases by one, 65 increases by one, 64 is neutral. Faster turns take larger steps.",
            "Use Scene, Stomp or Hybrid mode for switch messages. EXP works in any mode. "
            "For a continuous QC knob, "
            "assign_expression then automate CC1 or CC2. There is no universal direct knob CC.",
        ],
        "daw": {
            "Ableton Live": "Enable Track output to QC, Sync only to send clock. Set MIDI To and "
                "channel on a MIDI track. Use Clip View Bank/Sub-Bank/Program for recall and "
                "MIDI Ctrl envelopes for CC. Enable Remote input for mapping QC controls.",
            "Logic Pro": "Route an external MIDI track to the QC port and channel. Use the Event List "
                "for ordered bank and program events. Select the QC clock destination under project "
                "Synchronization > MIDI when Logic leads.",
            "REAPER": "Enable the QC MIDI output in Preferences. Set the track MIDI hardware output "
                "to QC. Use a MIDI item with CC lanes and bank/program events. Enable clock on "
                "the output only when REAPER leads. For return messages, arm a separate track "
                "with QC MIDI input and monitoring on. Leave its hardware output unassigned.",
        },
        "troubleshooting": [
            "No response: check USB MIDI, port, input channel, track output and MIDI filters. "
            "If a port is busy, avoid two applications claiming it. Check the DAW MIDI monitor.",
            "Wrong preset: check CC0/32 order, setlist, numbering offset, empty slots and duplicate PC. "
            "Wrong row: MIDI numbers rows from one, MCP from zero.",
            "Repeated actions: disable MIDI echo, duplicate input routes and clock loops. "
            "Check both switch edges. Jumpy knobs usually need relative mode or a different mapping.",
            "Use midi_clip to inspect one official .mid file before sending. It accepts CC/PC "
            "events only. A sent message does not verify the resulting device state.",
        ],
        "links": {
            "manual": "https://neuraldsp.com/manual/quad-cortex" + ("-mini" if mini else ""),
            "clips": "https://ndsp.co/midi-command-clips",
            "Live": "https://help.ableton.com/hc/en-us/articles/209070489",
            "Logic": "https://support.apple.com/en-us/102005",
            "REAPER": "https://www.reaper.fm/userguide.php",
        },
    }
    if topic == "all":
        return sections
    if topic in sections:
        return {topic: sections[topic]}
    return {"error": "Choose all or a listed topic", "topics": list(sections)}
