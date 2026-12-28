# Check parallel amps with Patchbay Phasing

[简体中文](PHASING.zh-CN.md) · [Connect Patchbay](../app/README.md#first-connection)

When two amps sound full on their own but thin together, check which
frequencies cancel. Then listen to the same riff through the complete preset
to decide whether the change helps.

## Explore Phasing offline

Open **Phasing** with **⌘5** on macOS or **Ctrl+5** on Windows. On your
first visit, an eight-step tour highlights the controls, dials and spectrum
using measurements from **Squid Vs Vixen**, scene **H**. The tour plays
no audio, starts no recording and leaves your preset untouched.

![The tour highlights the post-cab dials and explains the 174° reading at 350–800 Hz.](patchbay/phasing-tour.png)

Use **Next** and **Back** to explore. Choose **Skip tour** or press **Esc**
to exit early. Click **Guide** beside the page title to replay it.

## Try your first measurement

1. Connect **one Quad Cortex** over USB and click **Connect** on Home.
   Protect any unsaved edits before switching presets. For a first test, try
   the factory preset **Squid Vs Vixen**, scene **H**, if available.
2. **Turn down your monitors.** The test temporarily redirects audio and
   monitoring can go quiet. Stop other recordings and reamping. Leave the USB
   cable connected and the preset and scene untouched until the test finishes.
3. In **Phasing**, choose a built-in riff or saved recording under **Source**.
   **Rec** adds a take to the same library as Presets and Leveling. **＋** opens
   a local WAV for this session. Choose **Dry DI** to listen to the original
   or **Preset** to preview it through the current working grid. Stop playback
   before measuring.
4. Click **Measure phase**. Listen to **Before** and inspect the dials.
   You can stop here. The scan removes its temporary taps and checks the grid.

Patchbay uses the strongest two-second excerpt for every pass. For stereo
files, Phasing measures the left channel. Changing the source clears the
previous scan. Finish or undo a comparison to choose another source.

## Read the results

![Squid Vs Vixen after the stereo test. The 350–800 Hz dial moved from 174° to 118° and Normal gained 0.93 dB.](patchbay/phasing.png)

In this recorded example, rows 1 and 3 were **174° apart at 350–800 Hz**.
The combined cab signals lost **5.93 dB** in that band relative to their
independent power. Flipping row 3 still made the **full stereo output**
3.14 dB quieter. Phase Doctor on Normal gained 0.87 dB in the trial and
0.93 dB on confirmation. The mixer, effects and processing delays all
contribute to the final result. Your numbers can vary with the riff and scene.

| View | What to look for |
| --- | --- |
| **Post-cab phase** | Each dial shows the second row relative to the first. Near 0° the signals align. Near ±180° they can cancel. A dash means the angle is unreliable. Correlation summarizes the whole excerpt. |
| **Phase effect** | Negative values show cancellation and positive values show reinforcement before the mixer. The reference is the sum of the isolated powers. Gaps mark weak signal. **Cab estimate** predicts a polarity change at this point only. |
| **Bands** | Groups the same interaction into the five frequency ranges shown on the dials. |
| **Output** | Shows the recorded stereo power in dBFS, including the mixer and effects. Δ is the change at the selected frequency. The large **Stereo change** figure covers the whole recording. |

Hover over the graph or focus it and use the arrow keys. The fine spectrum
uses 1/12-octave bands from 62.5 Hz to 8 kHz. Amber marks **Before**.
Green marks the recorded **After** or **Trial**.

## Compare, then keep or undo

**Test & apply** inserts Phase Doctor in available positions and tests
Normal and Invert with left and right linked. If every branch has space,
the first stays fixed as a reference. Expand **Stereo tests vs original**
to see each combination. **Ø R3** means row 3 was inverted. **All normal**
still includes the inserted blocks.

Patchbay compares the average power of both channels over the riff and
0.65-second tail. It records the best qualifying setting again. Both takes
must gain at least **0.25 dB** overall, with neither channel losing more
than **0.25 dB**. A louder result can still change the tone in ways you
dislike. Switch takes at the same playback position and listen.

- **Unsaved** means the blocks remain on the working grid. Only the active
  scene was tested. The linked settings affect **all scenes**. To remove
  them, choose **Undo changes** while the grid and scene still match.
- **Original retained** means Patchbay removed the blocks. You can compare
  **Before** with the rejected **Trial**.
- **Finish comparison** closes the recordings and gives up Undo. Any kept
  blocks remain unsaved. Save separately on the QC if you want to keep them.

## Set up your own preset

Use Input 1 and at least two parallel rows, each with one active amp
followed by its own active cab. If there is no amp model, Patchbay uses the
last active named Neural Capture before the cab. The paths can merge or
feed the same output separately.

| USB channels | Signal path |
| --- | --- |
| **5/6** | Feeds the riff into the grid and records the stereo mix with the original mixer and effects. This recording decides the trial. |
| **7/8** | Records each branch twice on one clock through a temporary Transparent Blend at **row 4, column 8**. A temporary Send 1 follows each cab in turn, at minimum physical send level. If the next cell is occupied or reaches a merge, Patchbay can tap the cab directly. No patch cable is needed. |

Keep **Send 1** and **row 4, column 8** free and avoid existing block
sidechains. Row 4 can share the final output. A default lower merge at
column 0 is temporarily disconnected and restored. A custom lower mixer
prevents the scan.

## If a check stops

| What you see | What to do |
| --- | --- |
| **Measurement only** | You can still inspect the phase and spectrum. To test polarity, use a preset with a free cell immediately after a cab and before its mixer, on a row without an existing Phase Doctor. |
| Repeat recordings differ | Check the named row for delay or modulation before the cab. Stop competing audio streams and retry. If the sound keeps changing, use a more stable scene. Patchbay skips the correction. |
| Silent, clipped or dropped audio | Check that the QC exposes eight USB inputs and outputs at 48 kHz. Check active branches and levels. Lower the clipping stage and measure again. |
| Preset or session changed | Return to the measured preset and scene before trying Undo. If the grid changed, inspect the existing blocks before starting over. |
| DSP cores reassigned | CorOS can change processing latency after inserting or removing a block. Listen again and remeasure if the blend has changed. |
| Interrupted test or restoration warning | **Do not save yet.** Inspect the input and output routes, lower mixer, Send 1, Transparent Blend and any Phase Doctor blocks. Protect any earlier unsaved edits before recalling a saved preset. |
