# Cortex Cloud

qc-mcp exposes Cortex Cloud search, profiles, download queuing, and management of
captures owned by the signed-in account. These tools use HTTPS and work without a
USB connection. Device control still uses the existing `connect` workflow.

## Copy a preset between two connected units

Use [direct USB transfer](../README.md#transfer-a-preset-directly-over-usb)
to copy a loaded preset into an empty slot without signing in. Install any
referenced captures and IRs on the receiver first. `cloud_queue_download`
adds a product to your account queue. Selecting a unit in Patchbay does
not direct that queue to a particular USB slot.

## Audition a Cloud preset in Patchbay

Open **Presets** in the main navigation. The first visit highlights the controls.
Choose **Guide** to replay the tour at any time while idle. The tour never
starts playback, downloads a preset or switches your QC.

**On QC** lists the connected unit’s synced
Downloads even when signed out. Sign in for **Cloud**, where you can browse,
search by preset, `@creator` or `#tag`, and press Play. Popular is the default.
Use Newest, Name or Author to change the order across all matches. The header
shows the Cloud total. Scroll for more results. Patchbay loads 50 at a time
and prefetches the next 50. If Cloud stops serving deep results, narrow the
search. The tag menu suggests tags from loaded presets and filters the whole
search. Type a hashtag to search for other tags, or combine a creator and
tag with `@NeuralDSP #clean`.

Star a preset to save it on this computer. The toolbar star filters favorites
across pages and sessions. Favorites use locally saved names, authors, tags,
dates and download counts. They are shared by accounts on this computer
using the same OS profile.

A green dot means the Cloud ID appears in this QC’s Downloads. Account history and pending downloads
are separate. When available, **Cloud updated** compares the Cloud product’s
update time to the QC file timestamp at second precision. Metadata edits can
also change that date. Open the details panel to check an individual QC copy.

When signed in, Patchbay reads signal chains in the background for Downloads
and the Cloud rows near the viewport. Browsing never recalls a preset. The
four-row diagram uses block positions and split points from Cortex Cloud.
If the Cloud version is newer, its layout may differ from the downloaded copy.
The details panel identifies the source. After you open or preview a preset,
the layout read from that QC takes priority for that device and file revision.

Diagrams are cached locally across restarts. A cached layout can appear in
Downloads even while signed out. Patchbay refreshes older Cloud diagrams in
the background after a day and discards mismatched revisions. When a layout
is unavailable, the list shows available block names, tags or CorOS version.
No audio, credentials or download permissions are stored in the grid cache.

**Play** uses the copy on the QC or requests a temporary copy from Cloud.
Patchbay checks the connected QC for the exact preset, then starts the DI
automatically. You can browse while waiting. Stop cancels playback, including
automatic playback on arrival. A submitted download can still finish.

For a missing preset, Play automatically starts a QC sync. The QC processes
**all pending presets together**, including updates to existing copies.
If the wait times out, check QC Wi-Fi and the Cloud account, then press Play
again to resume.

Save your edits first. Turning on **Live** opens the highlighted preset
on the QC immediately so you can play your guitar through it. Click another
preset name, signal chain or row to switch. Missing Cloud presets download
temporarily without a prompt and sync all pending presets, including updates.
The preset stays active until you switch away. Switching drops unsaved edits
to a temporary copy opened for audition. Existing unsaved edits and edits
to permanent presets still block a switch.

**Temporary output** defaults to **Multiple outputs** in Live. Choose **Out 1/2**
or **Out 3/4** to direct the guitar to one pair, or **Preset output** to use
the saved routing. Changing this setting affects the current Live audition
and subsequent selections. Leaving Live restores the output on the active
preset. Patchbay never saves the override. DI playback still uses USB 5/6.

Live starts off each time you enter Presets. With Live off, click to inspect
or **double-click** to open on the QC. Use **Queue download** for copies you
want to keep.

Temporary copies stay on the QC for the entire Presets session. Pause,
change DIs or record a new one without syncing again. Click the download
arrow beside a temporary preset to keep the existing copy in QC Downloads
without another transfer. You can also choose **Keep** under
**Preview downloads** to save one permanently or **Remove** to delete it now.
Patchbay queues temporary copies for background cleanup. It waits at least
30 seconds after leaving Presets, Leveling, Phasing or MIDI and processes one file at
a time while idle. Returning to any of those views suspends cleanup.
Cloud can still report a removed preset as downloaded. Play verifies its
absence in the connected QC's Downloads before requesting it again.

Cleanup resumes after restart and checks for transfers that arrived after Stop. It skips active
presets, existing downloads, previously queued items and changed copies.
Only the tracked file on the original QC is eligible. If a download takes
over 24 hours to appear in Patchbay, its ownership is uncertain and it is
left alone. Captures, IRs and Cloud history stay in place.

For a split from one instrument directly to Out 1/2 and Send 1/2, preview
uses the main output only. Patchbay temporarily disconnects the send,
checks the routing before playback and restores both outputs afterward.

Save edits first. **Presets** and **Leveling** share the **Reference riff**
player. Choose a **Source** or click **+** to add a local mono
or stereo WAV (up to 60 seconds). Press **Space** to arm the input meter.
The first note starts the waveform. Press **Space** again to finish, or
stop playing and let silence end the take. The Input 1 recording gain defaults
to 0 dB. If it differs from the QC setting, you can keep the current gain or
apply the knob setting temporarily. Patchbay restores it after recording.
Patchbay saves each recording in a new slot on this computer.
**Presets** and **Leveling** share the same saved takes under **Source**,
including after restart. Select a saved take and click the pencil to rename
it or the trash can to delete it after confirmation. Changes apply in both
views. The original Leveling recording remains available as **Your take**.
Imported WAVs only stay in the list until you leave Presets.
Recordings and imports share eight slots.

If only one QC input crosses the recording threshold, Patchbay plays that
guitar in the center at its original level and sends it to both reamp channels.
If both inputs cross the threshold, the take stays stereo. The peak and LUFS
readouts describe the recorded signal. You can compare presets without
adjusting the gain to hit a target.

In **Presets**, the waveform always shows the original DI. **Dry DI** plays
the source by itself. **Preset** plays it through the selected preset.
Press **P** or use **Play** to start and stop the selected mode. Once the
processed audio is available, you can seek on the waveform or switch modes
at the same point in the riff.

On the first **Preset** playback, Patchbay loads the selected preset and streams the
processed stereo return from USB 5/6 to the preview player. The QC stays on
that preset while you listen. When playback finishes or you cancel, Patchbay
restores the original routing, preset and scene. Leave the device connected
until restoration finishes. **Recorded** marks a cached return that plays
locally on subsequent listens. Preview includes parallel branches that share
the same instrument input and output destination. A single instrument split
across Out 1/2 and Out 3/4 is mixed to USB 5/6 for preview. Each output
returns to its own destination afterward. Independent outputs remain blocked.
No preset is saved and no DI is uploaded.

Click a preset name to open the right-hand details panel. The panel button beside
**Play all** hides or restores it. The last four processed returns stay in memory
until you change the DI, refresh the list or leave the sampler.

## Sign in

In Patchbay, click **Sign in** in the top bar, enter your email and password, and click
**Sign in**. On macOS, click **AutoFill…** by the password field and choose
**AutoFill → Passwords** in the system menu.

Patchbay keeps your encrypted session between restarts even when password
saving is off. It reuses that session and renews expired access tokens while the
refresh credential remains valid. A temporary outage leaves the session in place.

**Save password and sign in automatically** is checked by default in Patchbay.
Uncheck it to save only the session. After a successful sign-in, Patchbay can
store one login on this computer. Replacing an existing password requires
checking **Replace saved password and sign in automatically**. Patchbay verifies your
session first, then uses the saved password if the session is missing or expired.
The saved password stays in the backend. A rejected login stops automatic
attempts for this run. **Sign out** clears the session and pauses automatic
sign-in until Patchbay restarts. **Forget password** removes the saved login
without signing you out or changing macOS Passwords.

Terminal login also works with Patchbay closed. Use `qc-mcp cloud login --save-password`
to opt in, `qc-mcp cloud status --verify --auto-login` to recover a missing session
and `qc-mcp cloud forget-password` to remove that login. Regular terminal login
saves only the session.

```bash
qc-mcp cloud login
qc-mcp cloud status
qc-mcp cloud logout
```

The login command prompts for your email and a hidden password; never put a
password in command arguments or chat. Run the command from the qc-mcp virtual
environment if `qc-mcp` is not on PATH (`.venv/bin/qc-mcp` on macOS,
`.venv\Scripts\qc-mcp.exe` on Windows).

Patchbay, terminal login, and MCP share one session under the current OS user.
**Patchbay does not need to be open:** a standalone MCP process restores the
session and refreshes it independently, without a USB connection or the HID
daemon. Already-running MCP processes notice a later login or logout on their
next cloud request. Sessions shared by multiple clients coordinate refreshes so
rotating cookies are not overwritten. Signing out removes the shared saved
session; a revoked or expired refresh session requires signing in again.
Patchbay verifies the session when you open Cloud and shows the sign-in form
if search or preset details detects an expired login. In a terminal, use
`qc-mcp cloud status --verify` to check the saved session against Cortex Cloud.

The renewable session is encrypted with authenticated encryption. Its encryption
key is stored in macOS Keychain, Windows Credential Manager or Linux Secret
Service. Optional credentials use a separate key and an adjacent encrypted
`cloud-login.enc` file. The encrypted session
file is under `~/Library/Application Support/qc-mcp/cloud-session.enc` on macOS,
or `%LOCALAPPDATA%\qc-mcp\cloud-session.enc` on Windows.
There is no plaintext fallback when the OS credential store is unavailable;
unlock it and retry. The OS may ask permission for the qc-mcp Python interpreter
to access the credential store.

`cloud_login()` without credentials restores the saved session or explains how
to sign in privately. `cloud_status()` reports account status without credentials.
`cloud_logout()` signs out and removes the shared saved sign-in.

### Linux

Terminal login requires an unlocked Secret Service provider on the user’s
D-Bus session. The files are in `$XDG_DATA_HOME/qc-mcp` (default
`~/.local/share/qc-mcp`). For a headless server without Secret Service, supply `QC_CLOUD_EMAIL` and `QC_CLOUD_PASSWORD` to the MCP server
through your client's private environment configuration, then call
`cloud_login(persist=False)`. Sign in again after restarting the server. If you
already have an access token, supply `QC_CLOUD_ACCESS_TOKEN` to the MCP server
and call `cloud_status()`.

### Automation

For automation, existing `QC_CLOUD_EMAIL`, `QC_CLOUD_PASSWORD` and
`QC_CLOUD_ACCESS_TOKEN` support remains. With a native credential store, environment-based
MCP login saves securely by default. `persist=False` keeps a login in that server
process only.
The old explicitly configured `QC_CLOUD_SESSION_FILE` format remains compatible
and stores unencrypted session data with restricted file permissions. Prefer the
new sign-in flow, which ignores that legacy setting and uses OS-protected storage.
When switching an existing MCP configuration to shared sign-in, remove its old
`QC_CLOUD_*` credential overrides so it uses the same account as Patchbay and the
terminal command.

## Discover and use content

### Terminal search

After signing in, run the following commands with your own search terms.
Replace `PRESET_ID` with a `productId` from the preset search.

```bash
qc-mcp cloud search --json --category presets --query "clean" --page 0
qc-mcp cloud search --json --category captures --query "AC30" --page 0
qc-mcp cloud preset-details --json --product-id "PRESET_ID"
```

Both commands require `--json`. Search pages start at zero. These commands
only inspect Cloud content and leave the device and download queue unchanged.

### Patchbay and MCP

In Patchbay, choose **Captures** or **Presets → Cloud**, then search by name, gear, or keyword.
Expand a result to view its metadata. Preset details include compatibility, blocks,
and named scenes when Cortex Cloud provides them. Search works without
opening Cortex Control or connecting a Quad Cortex.

Patchbay loads batches of 50 presets or pages of 10 captures. MCP search pages start at **0** and
default to 20 results, with 50 at most: Cortex Cloud refuses more.

```python
cloud_search_presets(query="clean", page=0, size=20)
cloud_search_captures(query="AC30", page=0, size=20)
cloud_search_users(query="artist", page=0, size=20)
cloud_get_profile(username="artist")
cloud_search_captures(query="", username="artist")
cloud_get_product(product_id="<id from search>")
```

Preset and capture searches accept `sort="relevance"` and
`sort_dir="descending"` by default. Use the returned product IDs for subsequent
operations. `cloud_get_profile()` with no username reads your own profile.
`cloud_follow_user(username="artist", follow=True)` follows a user;
`follow=False` unfollows them. This changes the cloud account.

To use a preset or capture on the Quad Cortex:

1. Call `cloud_queue_download(product_id="<id>")`. This writes to the account's
   download queue.
2. Let the Quad Cortex or Cortex Control synchronize with the same cloud account.
3. Refresh `search_directory(query="<name>", category="presets", refresh=True)`
   or use `category="captures"`.
4. For presets, pass the directory result's `downloads_cloud_id` to
   `switch_preset(downloads_cloud_id="<id>")`. For captures, use
   `add_capture(row=0, column=0, capture_key="<directory key>",
   capture_name="<directory name>")`.

Queue success proves the cloud accepted the request. It does not prove that the
hardware downloaded the content or loaded it into the current preset. Recall
changes the active preset; placing a capture changes the current grid. Use
`get_current_preset()` to inspect the recalled preset or confirm the Neural
Capture block's placement. To confirm the selected capture itself, inspect the
block in Cortex Control or on the device.

## Manage your captures

`cloud_my_captures(query="", page=0, size=20)` searches only captures owned by
your account, including private content available to that session. Inspect a
capture with `cloud_get_product(product_id=...)` before editing it.

```python
cloud_update_capture(product_id="<owned capture id>",
                     name="My amp clean", description="Bridge pickup",
                     tags=["clean"], instrument_type="guitar",
                     device_type="amp_head")
cloud_publish_capture(product_id="<owned capture id>", published=True)
cloud_publish_capture(product_id="<owned capture id>", published=False)
cloud_delete_capture(product_id="<owned capture id>", confirm=True)
```

Updates change only supplied metadata fields. Management requires the capture's
author account. Instrument types are `guitar`, `bass`, `synth`, `vocal`, `other`,
and `instrument_not_set`. Device types are `amp_head`, `amp_and_cab`,
`amp_combo`, `cab`, `pedal`, `default`, `fuzz`, `compressor`, and `overdrive`.
Publishing makes a capture public; unpublishing removes its public visibility.
Deletion requires `confirm=True` and removes the cloud capture. These tools do
not upload a new capture payload or remove a downloaded copy from the hardware.

## Your presets and impulse responses

```python
cloud_my_presets(query="", page=0, size=20)
cloud_publish_preset(product_id="<owned preset id>", published=True)
cloud_my_irs(query="", page=0, size=20)
cloud_upload_ir(path="C:/IRs/My cab.wav")
```

The entire WAV, including embedded metadata, is sent to Cortex Cloud. Choose
a local PCM or floating-point WAV up to 5 MB. An uploaded IR is private and
named after its file. Cortex Cloud refuses a name the
account already has, and keeps the first 1024 samples. The Quad Cortex lists it under
Cloud IRs, to be downloaded there. These tools do not upload presets.

## Home, feed and people

`cloud_home()` returns the titles of the website's Home sections;
`cloud_home(section="Staff Picks")` returns one section. `cloud_feed()` returns the latest
presets and captures of the users you follow. `cloud_people()` lists your friends (users
following each other); `cloud_people(which="followers", username="artist")` and
`which="followings"` list a user's. Friends are returned together on page 0.
Followers and followings use pages of up to 50 items.

## API evidence and verification

The integration follows requests and schemas shipped by the official
[Cortex Cloud website](https://cloud.neuraldsp.com/), specifically its
[production JavaScript bundle](https://cloud.neuraldsp.com/assets/index-MV_rnE6C.js)
observed on 2026-11-24, backed by `https://cloud-api.neuraldsp.com`. These
are observed website contracts, not a separately documented public API. The
observed routes include:

| Operation | Request |
| --- | --- |
| Sign in / refresh | `POST /api/v1/user/signin`, `POST /api/v1/user/refresh_token` |
| Search | `/search/v1/for/preset`, `/search/v1/for/neuralCapture`, `/search/v1/for/user` |
| Own profile / public user | `GET /api/v1/user/profile`, `GET /api/v1/users/{username}` |
| Home / feed | `GET /homefeed/v1`, `GET /search/v1/for/product?byFollowing=true` |
| Own IRs / upload one | `GET /search/v1/for/impulseResponse?ownedByMe=true`, `POST /api/v1/user/products/impulse_response` (multipart, field `file`) |
| Friends / followers / followings | `GET /api/v1/user/friends`, `GET /api/v1/users/{username}/followers`, `.../followings` |
| Product details | `GET /api/v1/products/{id}` |
| Queue download | `POST /api/v1/user/downloaded_products/{id}` |
| Update owned metadata | `PUT /api/v1/user/products/{id}/metadata` |
| Publish / unpublish | `POST` / `DELETE /api/v1/user/products/{id}/publish` |
| Delete owned product | `DELETE /api/v1/user/products/{id}` |

The installed Cortex Control application independently contains the sign-in,
refresh, profile, product metadata and publish route fragments. Offline tests
check request construction, capture ownership and metadata, independent-process
session restoration and refresh, concurrent refresh, and logout propagation.
Live verification covered sign-in, search, reading product details with
Patchbay closed, and downloading and placing a capture. Capture metadata edits,
publishing, and deletion were tested with offline HTTP fixtures. This is an
unofficial integration with the website's API, whose contracts may change
independently of CorOS.
