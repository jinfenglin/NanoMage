# NanoMage v2

Two local SGLang inference services, a multi-turn chat client with a [desktop agent](#desktop-agent), a [voice grid benchmark](#voice-grid-benchmark), a [live activity monitor](#live-screen-and-voice-test) and a desktop harness for [macOS](#macos-harness) and [Windows](#windows-harness). See [design.md](design.md) for the architecture and `waitOp` behavior.

## Run

After setup, run these commands from `nano_mage_v2/`.

```sh
.venv/bin/python -m inference start
.venv/bin/python -m chat --web
```

Open [local chat](http://127.0.0.1:8787). The browser keeps the conversation in the tab. Switch models in the header, stop a response, or choose **New chat**. Reloading clears the transcript. Closing chat leaves the two model services running so later calls can reuse the weights and cache.

For terminal chat use `.venv/bin/python -m chat`. Commands are `/fast`, `/slow`, `/new` and `/quit`. Press Ctrl+C to interrupt a reply. Pass a question as an argument for a single reply.

```sh
.venv/bin/python -m chat --model fast "Explain a KV cache in one sentence."
```

| Role | SGLang model ID | Checkpoint |
| --- | --- | --- |
| Fast | `nanomage-fast` | Microsoft Mage-VL, text and timestamped video |
| Slow (default chat) | `nanomage-slow` | Qwen3-4B-Instruct-2507, text |

Each model has a dedicated loopback port, one active request slot, an 8,192-token context and its own in-memory prefix cache. Ordinary chat is text only and includes up to 12 prior completed turns. Start a new chat if a long exchange exceeds the model context.

## Desktop agent

### Desktop workspace

After the [one-time setup](#desktop-dependencies-and-chat-client), start the dedicated workspace from `nano_mage_v2/`.

```sh
.venv/bin/python -m workspace
```

Open [NanoMage Desktop](http://127.0.0.1:8792/) in Chrome. [Regular chat](http://127.0.0.1:8792/chat) remains available on the same server. If you already run `python -m chat --web`, its [Workspace link](http://127.0.0.1:8787/desktop) opens the same interface. Each server accepts one desktop session at a time. A local lock also prevents two updated servers from controlling the Mac at once.

1. Start with **Start session → Preview → Share screen**. Select a test editor. In **Command**, try **Press Command+F to open Find, then type apples**. Inspect the proposed inputs. Preview sends no desktop input.
2. **Ask** is read-only. During a task, the composer defaults to Ask so you can ask about the current screen without interrupting the queue. **New task** replaces pending work. **Reply** continues a clarification. Enter sends a message and Shift+Enter adds a line. Before connecting, the composer supports text chat with Mage-VL.
3. To execute, end Preview, choose **Live control**, select a display and click **Start live control**. Move the workspace to another display if available. Send the command and focus the target window when prompted. The panel distinguishes queued, sent and verified inputs. Expand a verified step for visual evidence.
4. **Compact view** opens a floating controller with the same transcript and draft. Use its conversation button to type. Chrome supports always-on-top Document Picture-in-Picture. Other browsers may open a regular window. Keep controls away from click targets. The macOS filter and pointer guard depend on the window titles macOS exposes.
5. **Pause** blocks pending input. **Resume** uses fresh video to reconsider the task or verify an already sent input. If delivery was interrupted, inspect the target before replying. **Stop task** clears unsent work. **Escape** ends the desktop session. Already sent input may have taken effect.

Open **Activity** to filter the last 200 events in this tab. **Session diagnostics** shows video freshness, estimated capture rate, total frames, model status and microphone information. Hiding the preview leaves capture active. End the session with the power button to release it. Reload to clear the tab's conversation and activity.

**Retrying a step.** If the video check reports failure, choose **Retry step** or reply `retry` or `try again`. Repeating the original request also retries the failed step. If the outcome is uncertain or NanoMage detected a duplicate, check the screen first. Choose **Retry step** or reply `retry step` only if the input should be sent again. In hands-free mode, say “Computer, retry step.” Mage-VL looks at fresh video and may choose a different action. Each attempt counts toward the task limit.

### Conversation context

Text chat, **Ask**, voice commands, desktop decisions and result checks share one rolling history in the current tab. **Session diagnostics → Conversation context** shows the number of recent exchanges available. NanoMage keeps up to 12 completed turns. Desktop prompts use a 3,600-byte history budget to leave room for screen video and the active task. Long exchanges can shorten the window. The visible conversation can be longer.

The active goal, verified steps and unresolved input stay available independently of the rolling window. A focus timeout before a retry sends input keeps the task on hold. Select the intended window on the target display and choose **Retry step**. The new attempt checks fresh video and includes the failed step's evidence.

Cancelling or disconnecting revokes pending inputs and retry permission. Completed dialogue remains available when you reconnect in the same tab. Reload the page or choose **New chat** in the chat client to clear the conversation. No conversation is saved to disk.

### Desktop dependencies and chat client

After [first-time setup](#first-time-setup), install the stream dependencies once. Live control also needs the native dependencies. Run the web app from `nano_mage_v2/`.

```sh
python3.12 setup_streams.py
.venv/bin/python -m pip install -r requirements-harness.txt
.venv/bin/python -m inference start fast
.venv/bin/python -m chat --web --model fast
```

1. Open [chat](http://127.0.0.1:8787) in Chrome and choose **Desktop → Preview → Share screen**. Share a test document or window. Turn on **Voice commands** before sharing if you want microphone input.
2. Ask **What is visible?** or type **Press Command+F**. For speech, say **“Computer, press Command F.”** Preview shows the proposed burst of up to three actions. It sends no input.
3. For execution, disconnect and choose **Desktop → Live control**. Select the target display once and click **Start live control**. NanoMage uses ScreenCaptureKit on that Mac. Chrome only requests microphone access if voice is enabled. Use **Show display** to check the selection. Send a command and focus a test window on that display when prompted. Press Escape to stop. Ordinary typing, clicks and scrolling can change the target, so keep the active field and controls stable. Watch the proposed action, harness receipt and video check in chat.
4. Reply to a clarification to continue the task. **Cancel task** clears the current request. A new instruction during execution replaces the active one. **Disconnect** or Escape in chat ends the session and stops capture. Stopping browser sharing also ends Preview. In Live mode you can also press Escape from the target app. Already delivered input cannot be undone.

Mage-VL can propose up to **three actions** at once. The monitor labels future steps **Queued**. NanoMage dispatches the first action and asks Mage-VL to check its effect on fresh video. That same response can confirm the remaining plan, replace it, mark the goal complete or ask a question. A queued step can change before it runs. A question pauses the task and never becomes keyboard input.

For example, try **Press Command+F to open Find, then type apples** in a test document. If both actions are planned together, typing waits for the review of Find. To change direction, send another request. NanoMage drops pending actions immediately, ignores late model responses and plans from the new screen. Previously dispatched input can still have an effect.

**Text verification.** The desktop queue shows **Text verified by macOS** when Accessibility confirms the exact edit in the original field. NanoMage checks the field and value again during review. Before pressing Return after typing, Mage-VL identifies the highlighted target from fresh frames and checks it against the request. If the target is unclear, check what is selected and clarify the next step. You do not need to repeat the text.

**Window focus for follow-ups.** Live control continues as soon as it confirms a foreground window on the selected display. If NanoMage still has focus and there is no verified target, select the target window within 12 seconds. After a verified operation, a follow-up from the controller can bring back that exact window. This also works for two windows of the same app. Keep the agent and target in separate windows. If they are tabs of a single window, select the target tab yourself. A moved, closed or renamed window requires a new selection. A different foreground app or an interrupted restoration stops automatic return. Check the target and retry. Cancelling or disconnecting clears the saved window.

If a display check blocks the first input, **try it again** requests a new decision from fresh video in that session. After reconnecting, repeat the original command. To switch displays, disconnect and choose a new target. Keep the chat and floating monitor on a different display if possible.

If results appear after a step was verified, Activity may show **Screen changed. Rechecking the next step**. NanoMage waits for a stable view and asks Mage-VL to review the existing result and remaining queue once more. It does not replay the last action. If the screen keeps changing, the display changes or focus moves elsewhere, NanoMage blocks further input.

### Adaptive capture

Live control, Preview and the voice grid adjust the video rate automatically. The activity monitor uses the same idle and speech rates.

| Session state | Target capture rate |
| --- | ---: |
| Idle with no pixel changes for one second | 2 FPS |
| Newly connected, idle with movement, or just paused | 4 FPS |
| Listening to an utterance | 8 FPS |
| Planning, dispatching or verifying an active task | 10 FPS |

Actual rates depend on the source and available processing time. Faster capture helps the agent collect fresh frames sooner. Mage-VL still receives short clips when a decision is needed. A 10 FPS target does not trigger ten model requests per second.

The frame counter is cumulative. Live control checks the selected display again before each input. **Show display** in chat also sends a small local thumbnail once per second until you hide it or disconnect. If native capture stalls, check Screen Recording access for the app launching NanoMage. Preview uses browser sharing and can request extra frames when the video stalls. A Mage-VL timeout concerns the local model worker. Check whether an input was already sent before repeating a task.

### Voice and monitoring

Choose **Voice commands** before connecting and select your microphone. Chrome may show only **System default** until the first microphone permission grant. Use **English** if automatic language detection struggles with short English commands. To change voice settings, disconnect and start a new desktop session.

- **Hands-free** uses local Silero voice detection and listens for “Computer” or “Hey Computer” at the beginning of each command. Say the wake word and request together. Speech interrupts a running task even when the wake word is missing. If the monitor says **Waiting for quiet**, pause for a second and repeat a shorter command. Continuous speech at the eight-second limit is discarded so a partial command cannot run. The status area shows what Whisper heard and why an utterance was ignored.
- **Hold to talk** is useful in a noisy room. Hold the button while saying “Press Command F” and release to send. Keep the recording under eight seconds. Only audio from the hold goes to Whisper. Pressing the button interrupts the running task. The microphone stays open for the local meter until you disconnect.

Open **Activity** to review the most recent 48 events and their times. **Float monitor** opens a small always-on-top window in Chrome using Document Picture-in-Picture, with a pop-up fallback. It shares the same session, controls and activity. Move it to a second display if possible so it doesn't cover the agent's target. Closing the monitor leaves the main session running.

Watch for the input meter moving and the frame counter increasing. **Mic off** means the session accepts typed commands only. Check Chrome's selected microphone and macOS microphone permission if the meter stays flat. Use **Resume mic** if audio is suspended. The monitor shows recognition, accepted commands, decisions, input receipts, verification and any errors. The activity list stays in memory and clears on disconnect.

Live control uses real mouse and keyboard events. It can type, activate shortcuts and press Return. Use a non-sensitive test document. The model can misidentify a control or misjudge success. Run `.venv/bin/python -m harness status` to check the launching app's input, Accessibility and Screen Recording permissions. Follow the access message in the dialog, then restart the host and web app if permissions change.

Desktop sessions use Mage-VL only. Video and optional audio stream locally while connected. The agent buffers frames continuously. An initial call answers, asks a question or creates the plan. One review per executed action normally combines verification and replanning. Return after verified typing adds a separate target check. An ambiguous selection can require another model call. A pending or uncertain result triggers another observation without repeating the action. If the second review still reports pending, NanoMage waits for the screen to settle. A changed view or an empty queue can trigger a third full review. Mage-VL can also perform one short readiness check for a queued input. A negative readiness answer pauses the task. The maximum is four model calls per review cycle, with no extra calls on immediate success. Each goal is limited to six actions.

On a stable screen, NanoMage [prepares the visual prefix](design.md#visual-prefill) locally while you speak. This can start the fast model when the desktop session connects. The agent checks fresh frames before reusing the prefix. Screen changes cause a fresh decision on the new video. Verification still runs after dispatch.

## Voice grid benchmark

### Windows with NVIDIA CUDA and WSL2

Windows runs the browser server, Whisper and optional Win32 mouse adapter. SGLang runs Mage-VL on the NVIDIA GPU inside WSL2. The two processes exchange timestamped board frames, prompts and responses over private pipes. Audio stays on Windows. The grid uses the same Mage-VL plugin, fast policy, action validation and scoring as the Mac grid. It does not start the slow chat model.

Keep the checkout on a Windows drive accessible to the default WSL2 distribution. You need Windows Python 3.11 or later, `uv` installed in WSL and a working NVIDIA driver. The tested setup uses an RTX 4070 Ti with 12 GB of VRAM, SGLang 1.0.1 and the CUDA 13.3 toolkit. Check `uv --version`, `nvidia-smi`, `nvcc --version` and `g++ --version` inside WSL before setup. SGLang compiles kernels on first use. The checkpoint alone takes about 9.5 GB of disk space. Close other GPU-intensive workloads before starting.

In Windows PowerShell, from `nano_mage_v2`, run the setup once. It creates the local Windows environment, installs SGLang into an isolated Python 3.12 environment at `~/.cache/nanomage-v2/sglang` inside WSL, checks CUDA and verifies Mage-VL and Whisper against pinned hashes. Start the grid with the second command on subsequent runs.

```powershell
py -3 setup_grid_windows.py
.\.venv\Scripts\python.exe -m grid --size 10x10 --rounds 10
```

Wait for the local URL, then open [Voice grid](http://127.0.0.1:8791) in Chrome or Edge. Startup can take a couple of minutes while SGLang loads the weights, captures the decode CUDA graph and processes a synthetic board. The warmup discards the result without moving the pointer.

Start with **Auto run** and leave **Use real mouse** unchecked. For speech, switch to **Voice**, select **Start voice test** and allow the microphone. Wait for **Listening** and say the displayed command. Ctrl+C in the server terminal stops the grid and releases the GPU worker.

To exercise the native harness, enable **Use real mouse** before starting. Keep the green border entirely visible in the focused Chrome or Edge tab. After submitting a command, leave the keyboard and pointer alone. The adapter checks the window identity, client bounds, visible board pixels, input activity and the browser's trusted hover before mouse-down. Escape interrupts the run. Windows can block input to elevated apps. The captured client image is used locally for matching and is never sent to Mage-VL.

### macOS setup

After [first-time setup](#first-time-setup), run `python3.12 setup_streams.py` once to install the stream dependencies and Whisper. Then run these commands from `nano_mage_v2/`.

```sh
.venv/bin/python -m inference start fast
.venv/bin/python -m grid --size 10x10 --rounds 10
```

### Running and scoring trials

Open [Voice grid](http://127.0.0.1:8791) in Chrome. The page lets you adjust rows and columns independently from 2 to 30 and set 1–500 rounds. The command-line options set the initial values. Use `--port` to change the local port.

The grid begins streaming each board as soon as the round is ready. Compare against a run with `--no-prefill` to measure the cost of processing the clip after the command arrives. Both modes use the same [adaptive capture](#adaptive-capture), validation and scoring. The model can use more compute in the background with prefill enabled. Given two identical idle frames, the fast policy asks SGLang to cache the video and instruction prefix with zero generated tokens. A command still requires two fresh frames and must match the prepared view before reuse. Auto run usually sends the command too soon for idle prefill. For a prefill comparison, use the same typed or voice command after the board has been visible for a second.

**Auto run** sends one command such as “Click the blue cell.” directly to Mage-VL for each round. Set the grid size and round count, select **Auto run**, then choose **Start auto run**. Each full group of three rounds covers red, yellow and blue in random order. The agent receives the color and the board image. The answer coordinates stay in the browser. Auto run needs no microphone or typing. **Stop test** or Escape stops the run and keeps completed results.

Auto run uses simulated clicks by default. To move the system pointer, also check **Use real mouse** and select **Start auto run with real mouse**. Keep the grid in front for the entire run. Timing starts when the browser sends each command, after the window check. CSV rows use `mode=auto` and record the chosen mouse mode.

For manual voice testing, follow these steps.

1. Select **Start voice test** and allow microphone access. Wait for **Listening** before speaking.
2. Say the displayed command, such as **“Computer, click the blue cell.”** Each round places one red, one yellow and one blue cell at three distinct random positions. Every full group of three prompts asks for each color once in random order.
3. The ring marks the first click. The next round starts automatically. Use **Skip as miss** if there is no response. **Stop test** or Escape ends the session and keeps completed results available.
4. **Export CSV** before reloading or starting a new test. The file contains commands, targets, one-based cell coordinates, outcomes and timings. Results stay in the tab until exported. Audio is processed locally and discarded.

For an unprompted test, check **Let me choose the color each round**. Name one color in English. This mode scores against the recognized command, so a misheard color can change the answer key. A command without a unique color counts as a miss. **Typed** mode exercises the same visual agent without microphone access. Speech without the “Computer” wake word leaves the round open.

**Accuracy** is the fraction of scored rounds where the first click landed inside the requested cell. Cell boundaries split the white gaps at their midpoint. Skips, timeouts and commands that return without a click count as misses. An unfinished round when you stop is excluded.

**Latency** runs from the last voiced audio frame to the click reaching the board. It includes the silence needed to finalize speech, transcription, inference and dispatch. Typed and automatic modes start timing at command submission. The mean, median and nearest-rank p95 include clicks on wrong cells. Rounds without a click have blank timings. The CSV also reports time from the agent accepting a command to the click.

The [grid adapter](grid/server.py) uses the v2 speech session, fast loop and action queue. Only the canvas is streamed to Mage-VL. The prompt excludes the answer key and the cell coordinates. **Simulated clicks are the default.** They never move the system pointer or send OS events.

### Real mouse test on macOS

Open the [grid](http://127.0.0.1:8791) in Google Chrome. Check **Use real mouse**, then **Start real mouse test**. Both voice and typed commands work. Keep the entire green outline visible in the active tab and leave the mouse and keyboard alone after sending your command. Press **Escape** to stop. This moves the macOS cursor and leaves it at the click location.

Install the [macOS harness](#macos-harness) dependencies and check `.venv/bin/python -m harness status` for input, Accessibility and Screen Recording access. A temporary tab title identifies the current round. Before moving the pointer, NanoMage checks a local capture of that Chrome window against the board. The window capture is discarded and never sent to the model. Chrome must confirm the pointer is over the proposed location before the system click.

While Mage-VL decides, the grid tolerates up to three pointer movement events if the cursor ends within three macOS points of its position when the command was accepted. Once the window check begins, any physical pointer movement blocks the click. A button press, keypress, scroll, focus loss or window movement also stops delivery. The message identifies what interrupted the round.

In real mode the browser requires both a harness receipt and a trusted canvas click. The score and latency use Chrome’s click coordinates and event timestamp. A missing click after dispatch counts as a miss with no latency. A blocked operation stops the test without switching to simulation. The CSV `mouse` column records `real` or `simulated`.

## Live screen and voice test

After [first-time setup](#first-time-setup), run these commands from `nano_mage_v2/`. The first command installs the stream dependencies and verifies the Whisper checkpoint. You only need it once.

```sh
python3.12 setup_streams.py
.venv/bin/python -m inference start fast
.venv/bin/python -m observe
```

1. Open [Live activity](http://127.0.0.1:8788) in desktop Chrome. Leave **Microphone** on to record and transcribe, or turn it off for screen-only descriptions.
2. Click **Start capture**. Pick a window, tab or entire screen and grant microphone access. On macOS the browser may need screen recording and microphone permission in System Settings. If you share the whole display, minimize the monitor or put it on another display to avoid capturing the timeline itself.
3. Wait for **Live**. Switch apps, open a menu or edit a test document while describing what you're doing. The timeline shows both channels in capture order. Screen entries cover a short video interval and can arrive a few seconds later. Speech updates while you talk and settles after a pause.
4. Click **Stop capture** or use the browser's **Stop sharing** control. Both tracks stop immediately. The last clips and phrases finish processing. Select a timestamp to play the voice recording from that point. **Save audio** downloads a mono 16 kHz WAV. **Save timeline** downloads a text file with time ranges for both channels.

The monitor observes only. It never sends desktop actions or treats speech as commands. Both models run locally. Raw screen video is not saved. The microphone recording stays in the tab until you download it, reload, close the tab or start a new capture. It uses about 1.9 MB per minute. The tab also holds the transcript. Avoid sensitive screens or conversations and get consent from people you record.

The browser sends sampled frames and 200 ms microphone packets to the local server. The visual worker skips near-identical frames and prioritizes recent video when busy. Brief changes can be missed. Descriptions are visual estimates, not an exact mouse or keyboard log.

## Service lifecycle

```sh
.venv/bin/python -m inference status
.venv/bin/python -m inference restart fast
.venv/bin/python -m inference stop
```

All management commands take an optional `fast`, `slow` or `both` argument. A client can start its selected worker on demand. Stop the foreground web client with Ctrl+C. To release the model memory and clear both prefix caches, stop both inference services too. Ports and credentials are private to this install and stored in `.runtime/*-server.json`. Keep those files and logs private. The chat UI is bound to loopback and is intended for a single-user machine.

## First-time setup

Tested on a 64 GiB M4 Max with Python 3.12. Allow about 20 GiB of disk space plus temporary downloads. The servers use SGLang's PyTorch MPS backend, BF16 weights, Torch-native attention and LLGuidance. See [the adapter details](design.md#inference) for the model-specific MPS change.

```sh
python3.12 setup_sglang.py
```

Setup creates a dedicated virtual environment, installs the pinned SGLang source and dependencies, and verifies the local model files against `weights.sha256`. The Mage checkpoint includes custom Python code. Only the fast worker enables loading it. To seed the verified downloads from the previous checkout on APFS, use `python3.12 setup_sglang.py --seed-cache ../nanomage_v1/.cache`. Runtime operation is independent of v1 and does not require provider credentials or internet access.

## Python interface

```python
from inference import describe_video, stream_chat

for delta in stream_chat("slow", [{"role": "user", "content": "What is a video frame?"}]):
    print(delta, end="", flush=True)

# frames is a list of PIL images, times is a matching increasing list in seconds.
result = describe_video(frames, times, "What changed?", max_tokens=64)
print(result.text, result.cached_tokens, result.prompt_tokens)
```

`describe_video` uses SGLang's native generate endpoint and the v2 video processor. It supports an optional `regex` constraint. Both workers provide the OpenAI-compatible chat completions endpoint for text. The modules have no dependency on a cloud API.

## Windows harness

Run from `nano_mage_v2` in **Windows PowerShell** with native Windows Python 3.11 or newer. Keep the repository's sibling `nanomage` directory available for its Win32 input and overlay helpers. The standalone harness needs no model server. For the [Windows voice grid](#windows-with-nvidia-cuda-and-wsl2), use the separate grid setup. The web agent's live capture and handoff still require macOS.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-harness.txt
.\.venv\Scripts\python.exe -m harness status
.\.venv\Scripts\python.exe -m harness screens
.\.venv\Scripts\python.exe -m harness windows
.\.venv\Scripts\python.exe -m harness demo --execute --snapshot task.png
```

The [demo](harness/windows_demo.py) focuses a field, enters a task, adds it and marks it complete inside a disposable Win32 form. Each receipt should have `"verified": true`. The optional PNG includes only the form. Choose a new filename on each run.

To preview a sequence, replace `1234` with a listed window ID. You can also select a display with `--screen`. In Python use `from harness import windows_harness` with the same arguments as [the macOS factory](#driving-the-queue-from-python).

```powershell
.\.venv\Scripts\python.exe -m harness run --window 1234 --sequence harness/examples/task.json
```

- Coordinates are normalized to the monitor or the window's client area, excluding the title bar and borders. Bounds use physical desktop pixels. Screen annotations use the same [operations](#macos-harness) as on macOS.
- Only add `--execute` for a disposable target. Keyboard actions also require `--allow-keyboard`. Focus the window during the countdown. Windows input is global. The adapter checks the target and foreground recipient before sending input, but a focus change can still race with delivery. Hold Escape to interrupt. Release held modifiers before starting. Windows can block input to elevated applications.
- `primary` and `cmd` map to Ctrl. Use `win` for the Windows key. Literal typing requires a readable, writable, non-password Win32 Edit or supported RichEdit field. Browser and custom controls may not expose that information. The harness checks the text after insertion and stops on ambiguous focus or unverified edits. It does not bring another app to the foreground to recover focus.
- To run the harness tests, including the private form, use the commands below. The input tests intercept global mouse and keyboard events before posting.

```powershell
$env:NANOMAGE_QUEUE_DEMO = "1"
.\.venv\Scripts\python.exe -m unittest tests.test_harness tests.test_action_queue tests.test_focus tests.test_windows_harness
Remove-Item Env:NANOMAGE_QUEUE_DEMO
```

## macOS harness

Run from `nano_mage_v2/`. The [harness](harness/) works without the model servers, weights, chat, microphone or screen capture. It uses Quartz for desktop input and AppKit for display annotations. Install the native dependencies once. If you already have the v2 virtual environment, skip the first command.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-harness.txt
.venv/bin/python -m harness status
.venv/bin/python -m harness screens
.venv/bin/python -m harness windows
```

**Preview is the default.** Replace `4` with the selected screen ID. Each line of output is a JSON receipt with the resolved operation, target, action ID, status, monotonic timestamps and event counts. Typed text and annotation text appear as character counts.

```sh
.venv/bin/python -m harness run --screen 4 \
  --action '{"op":"move","x":0.5,"y":0.5}' \
  --action '{"op":"click","x":0.5,"y":0.5}'
```

For a live test, choose a disposable window, replace `1234` with its ID and focus it during the countdown. This example requests a pointer move only.

```sh
.venv/bin/python -m harness run --window 1234 --execute --delay 5 \
  --action '{"op":"move","x":0.5,"y":0.5}'
```

- Real input requires `--execute`. Keyboard input also requires `--allow-keyboard`. Check `status` for the host app and permission pane under **System Settings → Privacy & Security**. Literal typing requires a focused, nonsecure text field that macOS Accessibility can identify. Avoid passing sensitive text on the command line.
- Window operations target the selected process and require the selected window in front. A display can span multiple apps. Its keyboard recipient must be wholly on that display. Input may change another app's state. Hold Escape to block further input or press Ctrl+C to stop the CLI.
- Queue a field click, typing and Return together. The [focus manager](harness/focus/manager.py) resolves the text field after the click and verifies the edit before continuing. Submit a fresh sequence after an intentional app or window switch.
- Use normalized `x`, `y` values in [0, 1] measured from the target's top left. A window includes its title bar. The harness resolves global logical points, including negative display origins.

| Operation | Fields |
| --- | --- |
| `move`, `click`, `right_click`, `middle_click`, `double_click` | `x`, `y` |
| `drag` | `x`, `y`, `to_x`, `to_y` |
| `scroll` | `x`, `y`, integer `dx` right and/or `dy` down, up to 20 lines in either direction |
| `type`, `key`, `hotkey` | Printable `text` up to 256 characters, a `key` such as `return`, or `keys` such as `["cmd","shift","t"]` |
| `stroke`, `circle`, `ellipse` | Draw via dragging with 2–64 `points` pairs, or center `x`, `y` and `radius` (relative to shorter side) or `rx`, `ry` |
| `pen`, `marker`, `label`, `caption`, `clear` | Temporary display-only overlays. Lines take `points`, labels use `x`, `y`, `text`, captions use `text`. The CLI keeps them visible for `--show-for` seconds, default 3. |

### Run a sequence

The [four-step example](harness/examples/task.json) focuses a text field, types “Verify the NanoMage action queue”, adds the task, then marks it complete. The [demo](harness/demo.py) uses a disposable AppKit window and checks the actual control state after every step. It never sends input to other applications. Run from `nano_mage_v2/` on macOS.

```sh
.venv/bin/python -m harness demo --execute
```

Add `--snapshot result.png` to save the final window contents to a new PNG. Omit `--execute` to preview. The example coordinates belong to this demo only.

For another target, create a JSON file containing an array of operation objects. For example, save the following as `moves.json`.

```json
[
  {"op":"move","x":0.25,"y":0.5},
  {"op":"move","x":0.5,"y":0.5},
  {"op":"move","x":0.75,"y":0.5}
]
```

Preview the sequence with `.venv/bin/python -m harness run --screen 4 --sequence moves.json` using your display ID. The CLI assigns `A1`, `A2`, … in file order. The same execution and keyboard flags apply as for `--action`. The manual CLI stops on a dispatch problem and cancels the remaining actions. Both the demo and the macOS adapter verify typed text. The demo also checks button effects.

### Keyboard focus and delivery

To time the focus checks on macOS, run this command from `nano_mage_v2/`.

```sh
.venv/bin/python -m tests.benchmark_focus
```

The benchmark runs 30 trials per mode using the real clock and intercepted Quartz events. It simulates focus and text delivery, so it requires no Accessibility permission and sends no desktop input. It reports median and 95th-percentile time for click → type → Return. Added wait is the median difference from the paired trial with stabilization sleeps disabled.

Keep dependent keyboard actions adjacent in the same queue. For example, use this sequence with a disposable form and adjust the point to fall inside its field. Return can submit the form.

```json
[
  {"op": "click", "x": 0.35, "y": 0.38},
  {"op": "type", "text": "hello"},
  {"op": "key", "key": "return"}
]
```

A standalone keyboard action preserves the initial window and any known field across queue holds. After a click, the field must belong to the clicked window and contain the click point. NanoMage normally waits for 40 ms of stable focus. The next queued keyboard action can skip that wait if the same field was verified less than 250 ms ago and still matches. NanoMage rechecks the recipient and confirmed value before sending the next key.

After a focus mismatch, a shortcut or a recovery attempt, NanoMage requires 100 ms of stability. Each acquisition has a one-second timeout. NanoMage attempts one restoration per sequence for an identifiable window or field. Escape is the only physical input that requests a stop. Typing, clicking, scrolling or holding modifiers does not cancel the task. NanoMage sets its own event modifiers and still blocks inputs if the target, focus or verified text changes. Pausing and cancelling also interrupt focus checks.

Literal typing uses Accessibility to read the nonsecure field value and selection locally. Missing information, a secure field or ambiguous focus blocks typing. The receipt contains counts and verification status. When an interrupted edit has a confirmed prefix and caret, NanoMage may send the remaining unposted characters. It never repeats a posted chunk. The same field and verified value must still be present before a queued Return.

If an app reformats text, hides the value or autocompletes it, verification can fail. A `partial` receipt means an effect may already have occurred. Inspect the field, cancel the stale tail and submit a fresh sequence. Resuming alone cannot authorize a dependent Return after failed verification.


### Driving the queue from Python

```python
from harness import macos_harness
from harness.macos import screens

display = next(s["id"] for s in screens() if s["primary"])
with macos_harness(screen=display) as desktop:  # preview
    desktop.submit_many([
        {"op": "move", "x": 0.25, "y": 0.5},
        {"op": "click", "x": 0.5, "y": 0.5},
    ], action_ids=["A1", "A2"])
    desktop.set_wait(10, True)
    assert desktop.step() is None
    assert not desktop.set_wait(9, False)  # late decision
    desktop.set_wait(11, False)
    receipts = desktop.run(on_receipt=print)
    assert [r.action_id for r in receipts] == ["A1", "A2"]
```

The [ActionQueue](harness/action_queue.py) accepts up to 128 outstanding operations. `submit_many()` adds a validated batch atomically. `active` and `pending` expose IDs only. `run()` drains the queue in order. It sleeps on a condition during a user pause or model hold, so another thread can release the hold or cancel the run. Use `step()` instead when the controller must handle both input and dispatch on the same thread.

Pass `verify=callback` to `run()` to require confirmation after every dispatch. The callback receives a receipt and must return `True` before the next action can start. A false result or exception stops the run, sets `verified=False`, and leaves the tail paused for inspection. Preview and unchecked dispatches have `verified=None`. The optional `on_receipt` callback runs after verification.

Call `step()` from one consumer, on the main thread for overlays. It takes at most one action. `None` means idle, waiting or paused. `set_wait(revision, waiting)` implements the fast loop's `waitOp`. Assign increasing revisions before inference. A duplicate decision is idempotent. Only a newer decision can change the hold. User `pause()` and `resume()` are independent. `cancel()` drops pending actions and interrupts the current operation before its next input. The harness releases any pressed key or button during cleanup.

Use `submit(..., is_current=callback)` to reject stale instructions or observations. The callback should be fast and return a boolean. `preview` sends nothing. `dispatched` confirms submission only. `blocked`, `partial` and `failed` pause dependent work for inspection. `cancelled` indicates an unstarted operation removed by cancellation. The controller owns video verification and any decision to resume.

## Tests

```sh
.venv/bin/python -m unittest discover -s tests
NANOMAGE_LIVE=1 .venv/bin/python -m unittest discover -s tests
NANOMAGE_QUEUE_DEMO=1 .venv/bin/python -m unittest discover -s tests -p test_action_queue.py
```

The first command runs offline tests. The second also exercises the local models, checks video prefix caching with synthetic frames and tests Whisper with synthesized speech on macOS. Run `python3.12 setup_streams.py` before these live tests. They can start the local workers. The [fast loop test](tests/test_fast_live.py) streams a simulated editor, asks Mage-VL to open Find and type a query, then checks both visual assessments. It uses no real screen, microphone or native input. The third command exercises the disposable AppKit form, including forced focus loss and Unicode selection replacement, without controlling other apps.
