# NanoMage

NanoMage uses one local Mage-VL model to summarize meaningful screen changes and propose the next GUI action. The [duplex design](design.md) describes the planner, voice and training stages.

## Run on Windows

Use 64-bit Python 3.12 on a Windows 10 or 11 x64 desktop with `curl.exe`. Start PowerShell in the extracted project folder. For NVIDIA GPUs with a CUDA 13.0 compatible driver, run

```powershell
py -3.12 setup_windows.py --cuda
$python = ".\.venv\Scripts\python.exe"
& $python -m nanomage windows
& $python -m nanomage latency --mage --device cuda --seed 42 --trials 10 --output recordings\grid-windows.json
& $python -m nanomage run --demo --execute --device cuda
```

The [installer](setup_windows.py) creates a local environment, installs the pinned dependencies, checks CUDA when requested, and downloads and verifies the same model files as on macOS. Allow about 10 GB for assets plus space for PyTorch and its dependencies. For CPU use, omit `--cuda` and select `--device cpu`. To try the desktop adapter without downloading models, use `py -3.12 setup_windows.py --skip-assets` and run `windows`, `latency` without `--mage`, or the smoke tests below.

The grid and review demo handle agent clicks inside their own Win32 windows. The grid uses the same seed, trial scoring and output format on both platforms. Windows captures the client area, while macOS includes the title bar. Display scaling, font rendering and captured pixel counts can affect latency and accuracy across machines.

### Check the Windows adapter

Run these tests from an interactive, unlocked desktop. They open the grid and review windows and verify capture and clicks without sending input to other applications or loading a model.

```powershell
$python = ".\.venv\Scripts\python.exe"
$env:NANOMAGE_TEST_GRID = "1"
& $python -m unittest -v tests.test_windows tests.test_latency tests.test_runner tests.test_voice
Remove-Item Env:NANOMAGE_TEST_GRID
```

### Use a Windows application

Run `windows` to list decimal window handles, window classes and titles. Replace `1234` with a visible, restored application window. Start with a disposable document and a dry run.

```powershell
& $python -m nanomage live --window 1234 --duration 5
& $python -m nanomage run --window 1234 --goal "Select the Details tab"
& $python -m nanomage run --window 1234 --goal "Select the Details tab" --execute --max-steps 1
```

- The [adapter](nanomage/windows.py) uses `PrintWindow` for the selected client area. Normalized coordinates exclude the standard title bar and frame. Protected content, GPU surfaces and apps that ignore paint requests can produce incomplete images or fail capture. Uniform frames are rejected. Windows has no Apple Vision OCR hints, so use the default Mage-VL summary mode.
- Execution moves the real cursor and uses Windows `SendInput`. Focus the selected window during the countdown. The adapter checks the foreground window, process, geometry and pointer target, but system input can race with a focus change. Hold Escape or switch focus to interrupt. Elevated apps can reject input. Keyboard actions in `run` require `--allow-keyboard`.
- For voice control, enable microphone access for desktop apps in Windows Settings. Try `& $python -m nanomage voice --demo --execute` and say **“Computer, run the demo”**. The same `voice status`, `voice stop` and `--background` options apply.

## Voice control on macOS

With the dependencies and local models installed by `./setup.sh`, start the disposable native demo in the background.

```bash
.venv/bin/python -m nanomage voice --demo --execute --background
```

Wait for `"state": "listening"`, then say **“Computer, run the demo”** in one utterance. The demo accepts this specific task, opens the preview, marks it reviewed and exits after verification. The first model call includes loading the checkpoint. Allow Microphone and Screen & System Audio Recording access for the terminal or editor. Omit `--background` to see recognized commands and dispatch results in the terminal.

```bash
.venv/bin/python -m nanomage voice status
.venv/bin/python -m nanomage voice stop
```

For another app, choose a disposable target with `windows` and substitute its ID for `1234`. The default is a preview. For actual clicks and scrolling, enable Accessibility for the host app, add `--execute` at launch, and focus the selected window before speaking.

```bash
.venv/bin/python -m nanomage windows
.venv/bin/python -m nanomage voice --window 1234 --background --max-steps 1
```

- Say **“Computer, select the Details tab”** or **“Computer, scroll down”**. Only English commands beginning with the configured wake phrase can submit a goal. Change it using `--wake "Hey Nano"`. Voice mode disables typing and key presses.
- New speech interrupts pending actions before transcription. Say **“Stop”** to cancel the task, or **“Computer, stop listening”** to shut down. Switching focus stops cross-app execution for the current task. In-flight inference may take a few seconds to finish. Use `voice stop` if speech recognition misses the stop command.
- The listener uses the default microphone for up to ten minutes, configurable with `--listen-seconds`. It is a local process with one instance per checkout. It does not start automatically at login. The listener stays active between window commands, and `voice status` shows the last result while running.
- Voice detection and Whisper transcription run locally. The wake phrase is checked **after** transcription. Background voices can interrupt a task or issue commands. The wake phrase does not identify the speaker. Use a quiet environment and avoid sensitive windows.
- No audio files are saved. `--record recordings/voice.jsonl` opts into compact text history including accepted goals and screen summaries. Use a new path per session. NanoMage currently responds through the GUI and text. Spoken replies remain future work.

## Test the autonomous desktop loop

On macOS 14 or later, run `./setup.sh` once for a fresh checkout. Start with the disposable native test window.

```bash
.venv/bin/python -m nanomage run --demo --execute
```

This opens a Cocoa window. Mage-VL uses ScreenCaptureKit screenshots to locate **Open preview** and then **Mark reviewed**. The demo sends clicks only to its own native button. Let it run without interacting with it. The window closes at the end. Two successful button callbacks produce `{"status": "verified", "steps": 2}`. The demo needs Screen Recording permission. It does not require posting input to another app.

### Test a separate app

Use a disposable document or test page with no external side effects. Run `windows` and replace `1234` with the target window ID. Start with a preview.

```bash
.venv/bin/python -m nanomage windows
.venv/bin/python -m nanomage run --window 1234 --goal "Select the Details tab"
```

For real input, allow your terminal or editor under **System Settings → Privacy & Security → Accessibility** and **Screen & System Audio Recording**. Reopen the host app if prompted. Then run the command below and switch to the target window within five seconds.

```bash
.venv/bin/python -m nanomage run --window 1234 --goal "Select the Details tab" \
  --execute --max-steps 1 --record recordings/desktop-first.jsonl
```

**Switch focus away from the target to stop cross-app control.** You can also hold Escape during the loop or press Ctrl+C in the terminal. In-flight model work can take a few seconds to finish. Real clicks can change application state. Screen and focus checks are best-effort, and an action already sent cannot be recalled.

- `run` previews one decision unless `--execute` is supplied. Execution defaults to clicks and scrolling, three actions and a 60-second input deadline. Adjust `--max-steps` (1–12), `--timeout` and `--delay` as needed. Use a new path for each recording.
- `--allow-keyboard` also permits the supported single keys, including Return, and text present literally in your goal. Avoid secrets in goals and recordings. Leave keyboard input disabled for the first test.
- The [runner](nanomage/runner.py) checks each proposed action against a fresh capture. It reconsiders one changed screen before dispatch. It stops on lost focus, moved windows, repeated decisions on the same screen, no visible progress, invalid output or budget exhaustion. Rapidly changing windows may never pass the freshness check.
- `model_reports_done` is Mage-VL's estimate for another app. Only the demo has an independent completion check. A `dispatched` receipt confirms input submission alone. Use `inspect` or `view` on the text history to review the evidence.

## Try Mage-VL

Run `./setup.sh` once on a new checkout. From the NanoMage folder, try the isolated task first.

```bash
.venv/bin/python -m nanomage sandbox --goal "Open the preview"
```

The model sees the current pixels, summarizes the screen and checks if the goal is already satisfied. It can propose one click. The sandbox handles the click, Mage-VL compares the before and after images, and the fixture independently reports whether its preview actually opened. The original `sandbox` command without a goal still tests the fixed interruption scenario.

```bash
# Ask for a single dry-run action against a real window
.venv/bin/python -m nanomage windows
.venv/bin/python -m nanomage gui --window 1234 --goal "Select the Explorer panel"

# Log summaries and suggested next actions from a recording
.venv/bin/python -m nanomage summarize recordings/test.sqlite \
  --goal "Find the active editor tab" --output recordings/suggestions.jsonl
```

The `--goal` option also works with `live --window` and `replay`. Their suggestions are displayed and can be saved in the text history. The single-step `gui --goal` command remains preview-only. Cross-app input requires `--execute` on `run` or `voice`. Only the dedicated `voice` mode can turn addressed speech into a goal.

Mage-VL can misread a screen or select the wrong coordinates. The completion check is a heuristic. The [local generator](nanomage/mage.py) rejects malformed commands, duplicate fields and out-of-range coordinates. The [desktop interface](nanomage/desktop.py) independently enforces scope, focus and interruption checks before any dispatch.

## Measure click latency on macOS

Open a native target window for a person or an external computer-use agent. The terminal prints its window ID. The grid itself needs no screen recording or input permissions in this mode.

```bash
.venv/bin/python -m nanomage latency --seed 42 --output recordings/grid.json
```

Give the agent this instruction.

> Click the bright green cell with the bullseye once. Each time it moves, click the new cell once. Stop when the grid says Complete.

The first target waits indefinitely so you can set up the agent. Its click is an unscored warm-up. Each subsequent target stays still until the first left mouse-down in the window content or a timeout. A click on the wrong cell, in a gap or on the results panel counts as a miss. Escape or closing the window ends the run and keeps completed trials.

For an isolated local Mage-VL baseline, run the same sequence with `--mage`. This requires the weights and Screen & System Audio Recording access. NanoMage captures its own window, calls `MageVL.next_action` once per target and validates the click against a fresh capture. The window handles the coordinates internally. The system pointer stays put. Click the window or press Escape to interrupt. A running model call can take time to return, but its late click is discarded.

```bash
.venv/bin/python -m nanomage latency --mage --seed 42 --output recordings/grid-local.json
```

- Defaults are `--size 4` (4 × 4), `--trials 10` scored targets and `--timeout 15` seconds per target. Omit `--seed` for a fresh sequence. Use the same seed and size for comparisons.
- Timing starts after the app submits the redraw and ends when the view receives the click. This approximates visible onset. Display scanout is unmeasured. The local baseline includes capture, image preparation, one model decision, validation and in-process delivery. Use the external mode to include an agent's polling, planning and OS input path.
- Mean, median and nearest-rank p95 use correct clicks only. Check hits and hits under two seconds against **all** scored trials so misses, abstentions and timeouts cannot hide behind a low mean. Use a longer run such as `--trials 100` to estimate p95.
- The terminal prints a JSON summary. Optional `--output` saves a new JSON file with the seed, summary and per-trial timestamps, outcomes and cell indices (zero-based, left to right from the top). Trial zero is the warm-up. Local trials also record capture, decision and dispatch durations when available. No screenshots are saved.

Run `.venv/bin/python -m unittest tests.test_latency` for offline scoring tests. On a Mac with screen recording access, `NANOMAGE_TEST_GRID=1 .venv/bin/python -m unittest tests.test_latency` also checks redraws and click mapping with a pixel detector in the real window.

## Phase 1 · Capture and replay

Basic capture and the optional `--summary ocr` logging mode work without model weights. For that setup, install the dependencies as follows.

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

### Try replay

Use the sample downloaded by `./setup.sh` or substitute the path to your own recording.

```bash
.venv/bin/python -m nanomage replay .cache/soccer-broadcast.mp4

# Extract a compact planning history from the first ten seconds
.venv/bin/python -m nanomage replay .cache/soccer-broadcast.mp4 --duration 10 --record recordings/demo.jsonl
.venv/bin/python -m nanomage inspect recordings/demo.jsonl

# Exercise a canceled click and a successful click without touching the desktop
.venv/bin/python -m nanomage sandbox
```

Replay runs as fast as decoding permits. Use `--realtime` to pace delivery by presentation time and `--fps 8` to set the video sample rate. For a clip with audio, playback reads the first embedded track automatically. You can also supply a synchronized recording with `--audio narration.wav` to replace or add the audio track, or replay an audio file by itself.

### Live inputs

List on-screen macOS windows and replace `1234` below with the selected window ID. Window capture uses ScreenCaptureKit on macOS 14 or later. Only include `--mic` if you want the default microphone. System playback audio is outside this live input path.

```bash
.venv/bin/python -m nanomage windows
.venv/bin/python -m nanomage live --window 1234 --mic --duration 10
.venv/bin/python -m nanomage live --camera 0 --mic --duration 10
.venv/bin/python -m nanomage live --mic --duration 10
```

Press **Ctrl+C** to stop an unlimited run. In **System Settings → Privacy & Security**, grant the terminal or editor the corresponding Screen & System Audio Recording, Camera or Microphone permission. Reopen the host app if macOS requests it.

### Compact planning history

Without a destination the harness prints counts and keeps no recording. **`--record` now writes a text summary.** Use a fresh filename for each run. JSON Lines is the smallest readable format. A `.sqlite` destination also stores only summary events. Existing media archives stay readable.

```bash
# Replace 1234 with a current window ID
.venv/bin/python -m nanomage live --window 1234 --mic --transcribe --record recordings/session.jsonl
.venv/bin/python -m nanomage inspect recordings/session.jsonl
.venv/bin/python -m nanomage view recordings/session.jsonl

# Convert an older media archive without modifying it
.venv/bin/python -m nanomage summarize recordings/test.sqlite --transcribe --output recordings/converted.jsonl
```

The [history writer](nanomage/history.py) converts the stream into short observations for a future planner. Each JSON line has the source time `t` in seconds, the input's availability time `available`, event `kind`, readable `text`, and the source sequence number. Window IDs and action details are included where available. The availability timestamp refers to the source event feeding the summarizer, so a delayed transcription can appear after a newer screen event.

| Input | What the text log keeps |
| --- | --- |
| Window frames | Mage-VL describes the first screen and compares subsequent changed screens with the previous model input. Apple Vision supplies optional label hints. Repeated summaries and explicit no-change responses are omitted. |
| Suggestions | With a goal, Mage-VL can propose a next action against the current frame. A suggestion has its own event type and never implies that the action was executed. |
| Speech | `--transcribe` uses the local Whisper base checkpoint installed by `./setup.sh`. It buffers at most eight seconds, filters quiet and low-confidence segments, and flushes the remainder at shutdown. Without this flag microphone samples are omitted. |
| Desktop interface | Proposed action type, target parameters, action ID and dispatch outcome. Typed text is replaced by a character count in the proposal. Interruptions, gaps and final task messages are separate entries. |

Live input and paced replay run inference on a background worker with a single replaceable pending frame. Intermediate changes can be missed while the model is busy. For more complete analysis use `summarize` on a full archive or replay a file without `--realtime`. The `available` field records input availability, not model completion. A model summary is an estimate. Use dispatch receipts and independent verification for actions. Summaries and goals can contain private information. Review them before sharing.

### Full replay for debugging

To retain sampled JPEGs, audio blocks and raw GUI events, explicitly supply **`--archive`**. This can use hundreds of MB in seconds. You can combine it with `--record` using separate output paths.

```bash
.venv/bin/python -m nanomage live --window 1234 --mic --duration 10 --archive recordings/debug.sqlite
.venv/bin/python -m nanomage view recordings/debug.sqlite
```

The viewer builds a private standalone HTML file beside the input and opens it in a browser. Full archives play synchronized audio and screen previews capped at 1,600 pixels. A text log opens as a compact activity timeline. Play or pause with **Space**, step frames with **← / →**, drag on the timeline, zoom in on individual events or filter the event list. Source and availability timestamps use the original session clock. The playback counter starts with the earliest captured event.

Use `--no-open` to build without launching a browser, or `--output path.html` to choose a new file. The HTML embeds its data, so a media replay also takes disk space. Keep both files private. Opening a saved replay never executes logged actions.

### Desktop interface

The [Desktop API](nanomage/desktop.py) validates a single structured action against a captured window. This command performs a dry run and prints the mapped desktop coordinates.

```bash
.venv/bin/python -m nanomage gui --window 1234 --action '{"op":"click","x":0.5,"y":0.5}'
```

Only `--execute` sends native mouse or keyboard events. For a real test, use a disposable window, allow **Accessibility** for the host app and switch focus to that window during the three-second countdown. Adjust it with `--delay 5`. A changed image, changed window geometry or lost focus blocks dispatch. Native events target the owning application process. Focus checks are best-effort. Use `sandbox` for isolated tests. A dispatch receipt confirms submission. Verify the result on a fresh frame.

| Operation | JSON fields |
| --- | --- |
| `move`, `click`, `double_click`, `right_click` | `x`, `y` in [0, 1] relative to the entire window, measured from top left |
| `drag` | `x`, `y`, `to_x`, `to_y` |
| `scroll` | `x`, `y`, signed `lines` from 1 to 20 in magnitude |
| `type` | `text` with 1–256 printable characters |
| `key` | `key` set to `return`, `tab`, `escape`, `backspace`, `space`, `left`, `right`, `up` or `down` |

For an isolated Python test, pass the preview fixture to the same desktop interface. Call `desktop.interrupt()` from an input handler to invalidate the current observation.

```python
from nanomage.desktop import Desktop
from nanomage.events import Timeline
from nanomage.sandbox import PreviewSandbox

with Timeline() as timeline:
    app = PreviewSandbox()
    desktop = Desktop(app, timeline, execute=True)
    before = desktop.observe()
    receipt = desktop.perform("click-1", before, {"op": "click", "x": 0.5, "y": 0.5})
    after = desktop.observe()
    print(receipt.meta["status"], app.opened)
```

### Consume inputs in Python

```python
from nanomage.events import Timeline
from nanomage.history import read_log
from nanomage.media import replay

with Timeline() as timeline:
    for event in replay(timeline, "example.mov", fps=8):
        if event.kind == "video":
            image = event.image()  # RGB Pillow image
        elif event.kind == "audio":
            pcm = event.data  # 16 kHz mono signed 16-bit little-endian, normally 20 ms

for event in read_log("recordings/demo.jsonl"):
    print(event.seq, event.kind, event.source_us, event.available_us)
```

The live and file readers use the same event type. Sequence numbers track delivery order. Source time aligns speech and images, while availability time records when the consumer could use them. Accelerated file replay uses a virtual clock. Inspect a recording offline with `read_events`. Recording and replay never execute recorded actions.

## Run the tests

After setup, run `.venv/bin/python -m tests` on macOS or `.\.venv\Scripts\python.exe -m tests` in PowerShell from the project root. The [test runner](tests/__main__.py) separates PyAV and OpenCV into different processes because they bundle different FFmpeg libraries. The stream test uses the downloaded sample video and Mage-VL weights.

To run individual modules without the sample or model, use `.venv/bin/python -m unittest -v tests.test_runner tests.test_latency`. The native window tests require an interactive desktop and `NANOMAGE_TEST_GRID=1`.

## Mage-VL captions

The original [captioner](caption.py) describes visual activity using [Microsoft Mage-VL](https://github.com/microsoft/Mage/tree/main/mage_vl). It only consumes video. Speech transcription belongs to the separate input harness.

Run these commands from the NanoMage folder. The sample needs no camera access.

```bash
# Live input test. Stream the sample over localhost and check three captions.
.venv/bin/python -m unittest tests.test_stream

# First two captions from Microsoft's 30-second soccer broadcast
.venv/bin/python caption.py --limit 2

# Default webcam. Press Ctrl+C to stop.
.venv/bin/python caption.py 0

# Live feed or local recording
.venv/bin/python caption.py 'rtsp://camera.example/live'
.venv/bin/python caption.py /path/to/video.mp4
```

The test starts a temporary HTTP feed on `127.0.0.1` and prints the three captions together when it finishes. The regular `caption.py` command prints each caption as it arrives.

Use a local path for recordings. The script treats URLs as real-time feeds and uses elapsed time to sample them.

### Webcam on macOS

Run `.venv/bin/python caption.py 0 --limit 1` to test one caption. Click **Allow** in the macOS prompt. The script waits for the permission decision before loading Mage-VL. Only a camera index triggers this check.

If you previously denied permission, open **System Settings → Privacy & Security → Camera** and enable the app running the command. For an integrated terminal, this is usually the editor, such as VS Code. Quit and reopen the app, then retry. If no prompt appears and the app is missing from the list, try the command in Apple's Terminal from the NanoMage folder.

The timestamp marks the first sampled frame of each window. Here are two lines from the sample run on an M4 Max.

```text
[00s] A man is reporting on a sports game.
[04s] four men are standing around a table with a microphone in front of them.
```

To ask a question every eight seconds and save the answers, run

```bash
.venv/bin/python caption.py 0 --seconds 8 --limit 3 \
  --prompt "What are the people doing with their hands?" | tee captions.txt
```

## How it works

OpenCV samples one frame per second, with the long edge capped at 512 pixels. Mage-VL sees four consecutive samples as one video by default. Each window gets an independent answer. Short actions between samples can be missed, and captions can repeat or contain errors.

This uses Microsoft's [frame-based inference](https://github.com/microsoft/Mage/blob/main/mage_vl/inference_base.py) so the test produces output even when the scene is quiet. The optional event gate in Microsoft's streaming demo requires additional CUDA software. For live feeds, capture continues during inference and skips windows when the model is busy. Files process every window, including a short final one.

## Set up a fresh checkout

With Python 3.12, Bash, curl and shasum available, run

```bash
./setup.sh
.venv/bin/python caption.py
```

Setup creates a local virtual environment and caches the sample clip, about 9.5 GB of weights and the custom Python code from the [pinned Mage-VL checkpoint](https://huggingface.co/microsoft/Mage-VL/tree/d88b153285f1633a61b2f693c59c8576693af185). It checks the downloads against `assets.sha256`. Inference runs this code locally with Transformers and can run offline. Rerun setup to resume an interrupted download.

The default device order is CUDA, Apple Metal (MPS), then CPU. Use `--device cpu` for a slower fallback that needs about 19 GB for the weights alone.
