# NanoMage

NanoMage runs a video-driven desktop loop. Local Mage-VL plans the task, chooses one action from fresh video, then checks the visible result and updates the plan. An optional slow model can edit the plan’s context asynchronously. See the [architecture](design.md).

## Video and planning

Starting a desktop session starts continuous capture of the selected window or display, including between commands. A bounded in-memory buffer advances during inference. Mage-VL receives two to four chronological frames through its video processor for each call. Transient events between samples may be missed. The raw pixels used by the executor to check a click are separate from model inference.

- Each dispatched action gets an independent visual assessment from the last validated pre-action frame and at least two newer frames captured after dispatch. The current step is evaluated before moving on. The last check also considers the original request.
- A changed screen can trigger one fresh decision before dispatch. Editing the active plan also invalidates unsent proposals. A preview, a rejected input or a no-action response cannot produce a successful verification. A completion estimate on an external app can still be wrong.
- **OpenAI Astra** is the default slow planner for the dashboard and CLI. Local Mage-VL continues to use video, propose individual actions and verify the result. Astra can give advice on complex plans, corrections and recovery. Select **Memory only** or pass `--planner memory` for local-only planning.
- The remote planner can receive sensitive text, including goals, corrections, recent screen summaries, draft steps and recovery evidence. This also applies in Preview. Video, microphone audio and raw action logs stay local. OpenAI API usage can incur charges.
- Stop the worker and relaunch `python -m nanomage ui` after updating. Sessions that are already running use the previous code. Test with `python -m nanomage run --demo --execute` or `python -m nanomage sandbox --goal "Open the preview"`.

### Connect OpenAI Astra

Set `OPENAI_API_KEY` in the environment that launches NanoMage. Use an [OpenAI project key](https://platform.openai.com/api-keys) with access to [GPT-6.3 Astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra). Keep the key out of source files, command history and dashboard messages.

In macOS Terminal using zsh, enter the key at the hidden prompt. The variable lasts for the current shell.

```zsh
read -rs 'OPENAI_API_KEY?OpenAI API key (hidden) > '
echo
export OPENAI_API_KEY
.venv/bin/python -m nanomage planner-check
.venv/bin/python -m nanomage ui
```

On Windows, set the same environment variable in the launching shell and use `.\.venv\Scripts\python.exe -m nanomage planner-check`. The check sends one fixed browser example with no local task data, screenshots or microphone input. A successful check means the API returned valid structured advice.

The [Astra adapter](nanomage/astra.py) uses the OpenAI Responses API with `gpt-6.3-astra`, low reasoning effort and `store=false`. An absent key, a rejected key (401), or unavailable model access (403 or 404) disables remote review for that session. Local execution remains available. Correct the key or project permissions and restart both the worker and dashboard. A timeout, rate limit or malformed response skips the affected review. Check the status under **Async planner**.

For an existing custom Chat Completions deployment, set `ASTRA_API_URL`, `ASTRA_MODEL_ID` and optionally `ASTRA_API_KEY`. A custom URL uses only that profile's credential. Leave `ASTRA_API_URL` unset for the built-in OpenAI adapter. Other profiles (`ada`, `mage-vl`, `qwen`, `deepseek`) continue to use their own endpoint and model settings.

### How NanoMage chooses context

The [context manager](nanomage/context.py) builds a fresh, immutable text snapshot for each planning and action decision. The current goal, active step, permissions, current video and verification checks stay separate from optional background information. A correction updates the goal and the pending steps. A question during a task is available to the next action without restarting the plan.

| Consumer | Optional text budget | Selection |
| --- | ---: | --- |
| Fast model, simple task | 1,536 bytes | Last input and verdict, recent dialogue, plan advice and relevant memory |
| Fast model, compound or multi-step task | 3,072 bytes | Also considers recent screen summaries and more of the surrounding steps |
| Fast model, plan repair | 4,608 bytes | Prioritizes failure evidence and available review feedback |
| Optional slow planner | 12,288 bytes | Text observations and a filtered plan, with the current objective and success criteria preserved |

These limits apply to the serialized supplementary text in UTF-8. Total prompt size also includes the required inputs. The manager drops duplicate or oversized entries whole. Local memory lookup and the optional planner run independently. The local model checks correction drafts while the planner reviews them. A rejected correction or failed first repair can wait up to one second for advice before retrying. The local model still checks coverage before accepting a revision.

Python integrations can tune the limits per session. For example, `History(None, model=model, context_limits=ContextLimits(simple=1024, complex=4096))` uses the defaults for recovery and slow review. Import `History` from `nanomage.history` and `ContextLimits` from `nanomage.context`. Compare `prompt_bytes` and `elapsed_ms` for equivalent stages in the run's `decisions.jsonl`. Timing measures the local generation call including frame preparation, excluding initial model loading. Run `python -m unittest tests.test_context` for offline checks.

On macOS, a planned pointer action can use the center of one matching label from the existing OCR pass. The hint expires with that exact frame. The manager excludes prior click coordinates from the action history it sends to the fast model. The executor still validates the proposed input against a fresh capture.

Run `python -m tests.benchmark_context` after setup to compare the old full-history prompt with the current one on a synthetic 12-row list. The script reports prompt text tokens, median generation time and hits on the seventh row. It alternates both prompts and excludes one warm-up per prompt. It uses local weights and sends no desktop input. This measures one repeated decision, so use the latency grid and representative tasks to evaluate broader performance.

### Inspect or edit an execution plan

Each planned desktop goal creates a private run directory under `.cache/plans/<run_id>/` with an editable `plan.json`. The CLI prints the path and the dashboard shows it in **Action queue** along with completed and pending steps. The file remains available after the session ends. It may contain the original request, typed text, addresses and model suggestions. Keep this directory private. Delete old plans you no longer need.

Try the in-memory test with a new output path. It sends no desktop input.

```bash
.venv/bin/python -m nanomage sandbox --goal "Open the preview" --plan-file .cache/example-plan.json
```

Use `--plan-file PATH` with `run`, `sandbox --goal` or `gui --goal` to choose a new file. Use `voice --plan-dir DIRECTORY` to put each worker task in its own file there. The default generates a unique name for each run. An in-flight clarification keeps the run, completed work and remaining action budget. A clarification before a plan exists is resolved before scheduling actions. Read-only chat, direct GUI commands, and the restricted address-only flow have no general execution plan.

| Field | Who changes it | Meaning |
| --- | --- | --- |
| `goal`, `run_id`, `allowed` | Controller | User request, run identity and permitted operation names |
| `success_criteria`, `goal_status` | Controller after model review | Required outcomes and the latest assessment of the whole request |
| `pending` | Fast model or a local editor while `state` is `ready` | Ordered list of 1–12 objectives with stable IDs. Add an item without an ID, for example `{"op":"click","task":"Select the draft","expected_result":"Draft row is highlighted"}`. Keep unchanged IDs when reordering. Omit the ID to replace an objective. |
| `context` | Optional slow model or a local editor | Advisory text of up to 2,400 characters |
| `revision`, `state`, `result` | Controller | Current version and lifecycle |
| `completed`, `history` | Controller | Confirmed objectives, action receipts, video verdicts and frame sequence numbers |

To participate as a local planner, read the latest file, change only `context` or the ready queue, and save the whole JSON document by atomic replacement in the same directory. Preserve the run ID and revision. Use a single external writer. A stale or malformed edit stops execution. An accepted edit increments the revision and discards any unsent proposal based on an older version. A dispatched input cannot be undone. The built-in slow planner writes advisory context only. It receives no authority to issue input, change permissions or mark work complete.

### Verification and recovery

Mage-VL checks whether the plan covers the requested outcomes before dispatch. It can revise an incomplete initial draft once. Every proposed action is grounded on newer video. The dashboard shows the expected result, observed evidence and current goal status. A receipt confirms only that the OS received the input.

For an interactive request with several keyboard tasks, Mage-VL can propose an ordered list of the user's own phrases. The controller checks that they account for the entire request. Mage-VL then plans and checks each part before any input is sent. A later shortcut is chosen using fresh video of the app that received focus. If one part cannot be planned, the conversation asks about that part and keeps the original task open.

Dashboard workers allow two minutes per task, including planning and visual verification. Waiting for your reply pauses that timer. The session timer and action limit still apply. The CLI keeps its separate `--timeout` setting.

The controller evaluates a step as `achieved`, `pending`, `failed` or `uncertain`. An achieved intermediate step advances the queue while the goal stays `incomplete`. The final goal check considers the user’s success criteria and completed steps. An empty queue alone cannot report success.

A pending or uncertain result can receive up to two fresh observations, keeping the original pre-action frame. Rechecks spend time without sending input or spending an action. A failure or unresolved result can trigger up to two repair attempts. A validated edit can insert, replace or remove pending steps, rebuild the remaining plan or ask for clarification. Completed steps and receipts stay intact. Only the controller advances or finishes a plan after verification. An unavailable optional planner does not prevent local operation. Repeated invalid revisions lead to a clarification in an interactive session or a stopped run. Use `--timeout` to adjust the total time budget for long tasks.

### Local diagnostics

| File | Contents |
| --- | --- |
| `plan.json` | Editable queue, completed objectives, receipts and visual checks |
| `context.json` | Read-only snapshot of the plan revision, state, recovery reason and advisory text. Edit `context` in the plan to participate. |
| `decisions.jsonl` | Model stages, generation timings, dispatches and recovery decisions |
| `verification.jsonl` | Frame sequence numbers, step and goal assessments, and supporting evidence |
| `errors.jsonl` | Validation errors and failed revision attempts |

With an explicit `--plan-file PATH`, companion files are stored in `PATH.trace/`. The **Local diagnostics** controls and CLI flags `--diagnostics` and `--diagnostic-frames` opt into raw model responses and captured video frames separately. Both start off. Ordinary plans and evidence can still contain sensitive text. These files are local and persist after the session ends. An optional remote planner receives the selected text context described above.

## Control center

Run `python -m nanomage ui` in the activated environment. If the browser does not open, copy the full private link printed by the terminal, including the part after `#`. Use `--no-open` to skip automatic launch. The dashboard binds to this machine only. Keep the link private because it grants access to the controls.

1. The dashboard selects the **main display** and **Live control**. Opening it does not start a worker. **Start session** or **Start & send** begins capture and enables all supported desktop operations on that display. The microphone stays off unless you choose **Voice commands**.
2. Type a task or question under **Conversation** and press **Enter**. For example, ask `What can you see on my screen?` or send `Open Calculator`. The three suggestions fill the composer for review.
3. When NanoMage needs details, the session shows **Your turn**. Answer in the same box or choose **Cancel task**. For example, send `Open it`, then answer `Calculator`. Your answer continues that task. Later tasks wait for your answer or cancellation.
4. If a task stops, read the explanation in the thread or ask `Why did that fail?`. You can ask a question while the action queue is paused. This never resumes pending actions. Mage-VL interprets the meaning of the message. A polite request such as `Could you open a new tab?` can start work.
5. Watch **Action queue** for active steps and **Recent activity** for receipts and verification. **Sent** confirms dispatch. **Verified** means the demo confirmed the outcome. Select **Stop session** before changing the target, mode, planner, duration or microphone.

To try a command without real input, switch the **Mode** menu to **Preview only** before starting. For a disposable two-click test, choose **NanoMage demo** and **Use demo goal**. CLI commands keep their existing explicit execution and keyboard flags.

### Talk to NanoMage while it works

In a regular dashboard or voice session, the local fast model sees the latest message, recent conversation, a fresh video clip and any active plan. New input holds unsent desktop operations until the message has been interpreted. A model call already running can take time to return. The agent takes new observations before acting again.

| Message example | Intended behavior |
| --- | --- |
| “What are you doing?” or “Thanks” | Reply in the conversation and keep the active plan. |
| “Could you skip sending it?” | Revise the unfinished steps of the current job. A correction can remove every remaining step. |
| “Wait a moment” | Hold the active task for a follow-up. Say “Continue” or describe the change. |
| “Try it again” after a failed task | Replan from the latest video using the previous request and user corrections. The queue stays paused if already paused. NanoMage asks which step to try when earlier input may have taken effect. |
| “Open Calendar” during another task | Queue independent work in order. |
| An unclear correction | Ask for clarification and keep the current task suspended. |

The turn counter records conversation separately from the plan revision. A question alone leaves the revision unchanged. Completed actions and permissions survive corrections. If the dashboard has taken focus, switch back to the original window when prompted. An input that already reached the OS cannot be recalled. Partial input stops the task for inspection.

After a correction, compare the proposed steps in the conversation with the action receipts in Recent activity. A keyboard shortcut, text entry and a single key press each get their own step and visual check. If NanoMage proposes the same unconfirmed input again, it blocks the repeat and asks for a different approach. A plan preview alone doesn't mean NanoMage sent any input.

If Mage-VL can't confirm that a new plan covers your request, it gets one more attempt. In live control, a second incomplete draft leaves the task waiting for your reply. You can suggest a different approach in the conversation without resuming the queue. The run's `decisions.jsonl` records the proposed operation names and the coverage verdict under `plan_review`. Only a dispatch receipt confirms an input was sent.

Intent recognition can be wrong. Use **/cancel** or the cancel button to stop a task immediately, and **/clear** to cancel all jobs. The queue controls **/pause** and **/resume** govern waiting jobs. The demo and restricted address-only execution retain their narrower behavior.

### Choose a window or screen

**Window mode** restricts control to the selected window. Choose that window under **Focus on send** or focus it yourself within 15 seconds of submitting a typed goal. If another application takes focus between actions, NanoMage can restore the original window once per goal. Detected user input or a failed recovery stops the goal and pauses the queue. Check the target and use **Resume** when ready.

**Screen mode** allows NanoMage to observe one entire display and operate across visible apps on that display. Choose by display ID, size and desktop origin. Keep the dashboard on a separate display or behind the target window. With **No automatic switch**, ordinary typed commands allow three seconds to prepare the display. Try a goal like “Click the visible title bar of the Chrome window.” The model can click a visible app or Dock/taskbar item. It cannot reliably locate an entirely hidden window without a visible control.

Switching apps is expected in screen mode. **Use Escape, /cancel or Stop session to interrupt.** All visible content, including notifications, is in scope. For a dry run, choose **Preview only**. Before each input NanoMage checks the display geometry and takes a fresh screenshot. A changed target region or a substantially different scene requires another decision. A missing or repositioned display pauses the queue. Refresh the target list after reconnecting a display.

```bash
python -m nanomage screens
python -m nanomage run --screen 1 --goal "Select the visible document tab"
python -m nanomage voice --screen 1 --text-only --background --listen-seconds 0
```

Replace 1 with an active display ID. The examples preview actions. Add `--execute` to enable real input. The `live` and `gui` commands also accept `--screen`. The dashboard defaults to ten minutes. **Until stopped** or `--listen-seconds 0` removes the session timer, including for the microphone if enabled. The per-goal action deadline still applies.

### Focus on send

In **Live control**, use the selector above the command box to pick the window that should receive focus after sending. Keep the dashboard in its own window, even if the target is another Chrome window. The list includes visible windows entirely within the selected display or just the selected window in window mode. Use the refresh button if you move or open a window. The choice persists for subsequent typed commands in the session. Choose **No automatic switch** to turn it off.

For a fresh submission from the active dashboard, NanoMage requests focus once and waits for the OS to confirm the selected window. It skips the preparation countdown when the window is ready. On macOS this uses the Accessibility API and requires Accessibility access for the host running the worker. On Windows the OS may decline a foreground change. In either case you can activate the requested window yourself during the displayed countdown. A missing or out-of-scope window blocks the command.

Preview, speech and queue controls skip the initial focus request. A delayed queued command also waits for manual focus if needed. This setting chooses the starting window for each typed command. Screen mode can still operate across applications. Keep the intended app active while it receives input. For independent simultaneous use, run the agent in a separate desktop session or VM.

### Focus recovery during execution

NanoMage only tries to recover an already focused target. On macOS, keyboard, pointer and scroll activity since the goal started blocks recovery. On Windows, the last-input timestamp can include synthetic input, so NanoMage may decline recovery after its own actions. Escape, voice interruptions and cancellation take priority. A focus change during an input sequence can leave partial input. NanoMage never replays it.

When Chrome or Edge on macOS shows address suggestions, NanoMage checks the browser window, toolbar and focused address field using Accessibility. After typing, it also checks the literal text. It can send one Escape to dismiss the confirmed list, then checks the original window again and collects fresh video. Other dialogs receive no dismissal key. The standalone address command still stops before Enter.

### Desktop actions

The dashboard, `run` and the background worker use the same [action vocabulary](#desktop-interface).

| Dashboard mode or target | Available operations |
| --- | --- |
| Live control on a display | Mouse controls, dragging, drawing, scrolling, annotations, typing, shortcuts and waiting. The agent can operate visible apps using ordinary desktop input. |
| Live control on a window | Mouse, drawing, keyboard and wait operations in the selected window. Choose a display for cross-application work and desktop overlays. |
| Preview only | One proposed operation without sending desktop input. Questions and answers still work. |

To open an application or website, Mage-VL chooses ordinary mouse and keyboard operations based on the video. It can use a visible control or a system shortcut. The model receives a reference for standard OS shortcuts. Customized shortcuts can behave differently.

**Keyboard focus** determines which window receives keystrokes. The display picker determines which screen NanoMage sees. If the dashboard still has focus, typing and application shortcuts are blocked. In macOS display mode, NanoMage can send a system shortcut while the dashboard has focus if macOS confirms the exact key combination is registered and enabled. System UI can appear on another monitor. The next keystroke requires a fresh recipient check. If input is blocked, select a window on the intended display under **Focus on send**, resume any paused queue and send the request again.

Mouse clicks and shortcuts can trigger actions inside apps. Test on a disposable page or document. Keep secrets out of goals, screenshots, recordings and live microphone input. **Hold Escape to stop.** After dispatch, Recent activity shows a receipt and a separate Mage-VL verdict when video feedback is available.

### Try browser control

Choose a browser under **Focus on send**. Try `open a new tab in browser and type youtube.com and enter the website` in Preview first. Check the generated plan. In Live control the model chooses how to accomplish the request using the available operations. The number of inputs, choice of shortcut and outcome can vary. Allow enough time and steps for planning and visual checks.

With general keyboard permission, NanoMage can compose text and enter an address even if it does not appear verbatim in the request. Direct launch APIs are reserved for manual GUI commands. The model can make mistakes. The harness still checks the enabled permissions, action schema, target, focus and freshness.

For narrower address-only access, launch a CLI worker with `voice --execute --allow-address --text-only` and a window or screen target. When **Waiting for browser** appears, click the browser title bar within 15 seconds. The original command continues automatically. If the wait expires, **Reuse command** restores the request for review. The dashboard focus message is an instruction for you to switch windows.

Use `--allow-keyboard` or `--allow-address` with `run --execute` or `voice --execute`. The general keyboard option takes precedence over address-only access. A browser may send suggestions to a search provider while you type. A dialog, intercepted shortcut or focus race can redirect input. On macOS, enable [cross-app control](#macos-permissions-for-cross-app-control) for the host you use to run NanoMage.

On macOS, NanoMage sends short text such as `hello world` in one Unicode key event pair. Longer text uses batches of up to 16 UTF-16 units with recipient checks before each batch. The action row counts characters submitted to the OS. The video verdict checks the visible result. If input stops partway through, the queue pauses and shows the interruption reason. Check the field before resuming. **Resume** only runs pending commands and never replays the interrupted text.

### Agent memory

Open **Memory** to search, create, edit, disable or delete entries. **Remember** on a recent command creates an editable Event draft. In **Events**, choose **Read a local event log** to review a compact JSONL file and save an individual entry. The original log stays intact. Event drafts start disabled until you opt into using them.

- **Events** describe past observations or outcomes.
- **Knowledge** stores facts and preferences that may apply across tasks.
- **Skills** describe a repeatable procedure and the expected outcome.

The private store is `.nanomage/memory.sqlite` in the project. Enabled entries are read when Mage-VL generates its next action. Matching terms in a title have higher weight. Events and skills require a keyword match, while general knowledge can apply to any goal. The prompt includes at most six entries and 2,400 characters. Memories cannot initiate actions or change permissions. Do not store secrets. These entries are user-curated. Automatic extraction is still planned.

### Window actions and queue controls

Use these controls to manage the goal queue. Editing an execution plan affects only the active run.

| Typed control | Effect |
| --- | --- |
| `/pause` | Pause the waiting queue. The current command may finish. |
| `/resume` | Resume queued commands in order. |
| `/cancel` | Cancel a pending question or running command. Use the × on a row to cancel a specific command. |
| `/clear` | Cancel running and waiting commands. |
| `/stop` | End the session and close its microphone if enabled. |

The dashboard attaches to an existing background listener. Restart listeners launched before dashboard support to enable typed commands. You can also launch a worker with `python -m nanomage voice --window 1234 --text-only --background`. New speech interrupts pending input. An addressed utterance uses the same conversational routing as typed input. An unaddressed utterance during a planned task discards the old proposal and allows fresh observation without replacing the goal. A click already dispatched cannot be undone by canceling.

The worker keeps goals, conversation turns and results temporarily in a private SQLite queue under `.cache/voice` and removes it on normal shutdown. A crashed worker's queue is removed on the next start. The browser keeps recent results visible until you reload or start a new session. Closing the tab or the dashboard server does **not** stop the background worker. Use **Stop session** or `python -m nanomage voice stop`. The default session lifetime is ten minutes.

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
- Execution moves the real cursor and uses Windows `SendInput`. Focus the selected window during the countdown. The adapter checks the foreground window, process, geometry and pointer target, but system input can race with a focus change. Hold Escape or switch focus to interrupt. Elevated apps can reject input. General keyboard actions in `run` require `--allow-keyboard`.
- For voice control, enable microphone access for desktop apps in Windows Settings. Try `& $python -m nanomage voice --demo --execute` and say **“Computer, run the demo”**. The same `voice status`, `voice stop` and `--background` options apply.

## macOS permissions for cross-app control

Start in **Preview only** or use **NanoMage demo** to test without cross-app input. Real execution requests permission to send events. In **System Settings → Privacy & Security**, select the app named in the macOS prompt, usually the terminal or editor that launched NanoMage. Screen capture uses **Screen & System Audio Recording** separately.

| macOS version | Input permission pane |
| --- | --- |
| 27.3 and later | System & App Protection Override |
| 27.0–27.2 | Device Control and Data Access |
| 14–26 | Accessibility |

If the app is missing, start a **Live control** session for a real window to trigger the system request. If available, use **Choose App…** to select the host manually. NanoMage checks the system-wide event-posting permission. Allowing control of individual apps may leave this check blocked. Full access lets other code running under the same host control your Mac. Only grant it to a host you trust.

After changing access, quit the host completely, reopen it and run `.venv/bin/python -m nanomage ui` from the project root. Open the new private link and retry.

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

For another app, choose a disposable target with `windows` and substitute its ID for `1234`. The default is a preview. For real mouse input, allow [cross-app control](#macos-permissions-for-cross-app-control) for the host app, add `--execute` at launch, and focus the selected window before speaking.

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

This opens a Cocoa window. Mage-VL uses a ScreenCaptureKit video stream to locate **Open preview** and then **Mark reviewed**. The demo sends clicks only to its own native button. Let it run without interacting with it. The window closes at the end. Two successful button callbacks produce `{"status": "verified", "steps": 2}`. The demo needs Screen Recording permission. It does not require posting input to another app.

### Test focus and typing on macOS

Run this opt-in test on an unlocked Mac with Screen Recording access and the local weights installed.

```bash
NANOMAGE_MAC_E2E=1 .venv/bin/python -m unittest -v tests.test_macos_e2e
```

It opens two disposable Cocoa windows, submits a typed goal through the dashboard command handler, switches focus inside the test app and runs the worker with live ScreenCaptureKit video. It routes the Quartz key events into the test window and checks the actual field value independently of the video verdict. No microphone, browser profile or cross-app input is needed. Testing macOS Accessibility activation and delivery to another application requires a separate live session.

### Test a separate app

Use a disposable document or test page with no external side effects. Run `windows` and replace `1234` with the target window ID. Start with a preview.

```bash
.venv/bin/python -m nanomage windows
.venv/bin/python -m nanomage run --window 1234 --goal "Select the Details tab"
```

For real input, grant your terminal or editor [cross-app control and screen recording access](#macos-permissions-for-cross-app-control). Reopen the host app if prompted. Then run the command below and switch to the target window within five seconds.

```bash
.venv/bin/python -m nanomage run --window 1234 --goal "Select the Details tab" \
  --execute --max-steps 1 --record recordings/desktop-first.jsonl
```

**Switch focus away from the target to stop cross-app control.** You can also hold Escape during the loop or press Ctrl+C in the terminal. In-flight model work can take a few seconds to finish. Real clicks can change application state. Screen and focus checks are best-effort, and an action already sent cannot be recalled.

- `run` previews one decision unless `--execute` is supplied. Execution defaults to mouse input, three actions and a 60-second input deadline. Adjust `--max-steps` (1–12), `--timeout` and `--delay` as needed. Use a new path for each recording.
- `--allow-keyboard` permits shortcuts, single keys including Return, and model-composed text. Avoid secrets in goals and recordings. Leave keyboard input disabled for the first test.
- The [runner](nanomage/runner.py) checks each proposed action against a fresh capture. It reconsiders one changed screen before dispatch. It stops on lost focus, moved windows, repeated decisions on the same screen, invalid output or budget exhaustion. Rapidly changing windows may never pass the freshness check.
- `model_reports_done` is Mage-VL's estimate for another app. Only the demo has an independent completion check. A `dispatched` receipt confirms input submission alone. Use `inspect` or `view` on the text history to review the evidence.

## Try Mage-VL

Run `./setup.sh` once on a new checkout. From the NanoMage folder, try the isolated task first.

```bash
.venv/bin/python -m nanomage sandbox --goal "Open the preview"
```

The model summarizes a rolling video clip and chooses an action. It can propose one click. The sandbox handles the click, Mage-VL compares the before and after images, and the fixture independently reports whether its preview actually opened. The original `sandbox` command without a goal still tests the fixed interruption scenario.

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

For an isolated local Mage-VL baseline, run the same sequence with `--mage`. This requires the weights and Screen & System Audio Recording access. NanoMage streams its own window, calls `MageVL.next_action` once per target and validates the click against a fresh capture. The window handles the coordinates internally. The system pointer stays put. Click the window or press Escape to interrupt. A running model call can take time to return, but its late click is discarded.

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

The [history writer](nanomage/history.py) converts the stream into short observations for planning. Each JSON line has the source time `t` in seconds, the input's availability time `available`, event `kind`, readable `text`, and the source sequence number. Window IDs and action details are included where available. The availability timestamp refers to the source event feeding the summarizer, so a delayed transcription can appear after a newer screen event.

| Input | What the text log keeps |
| --- | --- |
| Window frames | Mage-VL summarizes selected clips and records the contributing frame IDs. Apple Vision supplies optional label hints. Repeated summaries and explicit no-change responses are omitted. |
| Suggestions | With a goal, Mage-VL can propose a next action from the latest video clip. A suggestion has its own event type and never implies that the action was executed. |
| Speech | `--transcribe` uses the local Whisper base checkpoint installed by `./setup.sh`. It buffers at most eight seconds, filters quiet and low-confidence segments, and flushes the remainder at shutdown. Without this flag microphone samples are omitted. |
| Desktop interface | Proposed action type, target parameters, action ID and dispatch outcome. Typed text is replaced by a character count in the proposal. Interruptions, gaps and final task messages are separate entries. |

Live input and paced replay run inference on a background worker with a single replaceable pending clip. Intermediate changes can be missed while the model is busy. For more complete analysis use `summarize` on a full archive or replay a file without `--realtime`. The `available` field records input availability, not model completion. A model summary is an estimate. Use dispatch receipts and independent verification for actions. Summaries and goals can contain private information. Review them before sharing.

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

Only `--execute` sends native mouse or keyboard events. For a real test, use a disposable window, allow [cross-app control](#macos-permissions-for-cross-app-control) for the host app and switch focus to that window during the three-second countdown. Adjust it with `--delay 5`. A changed image, changed window geometry or lost focus blocks dispatch. macOS window events target the owning process. Windows uses system-wide input and checks the foreground recipient. Focus checks are best-effort. Use `sandbox` for isolated tests. A dispatch receipt confirms submission. Verify the result on a fresh frame.

| Operation | JSON fields |
| --- | --- |
| `move`, `click`, `double_click`, `right_click`, `middle_click` | `x`, `y` in [0, 1] measured from the target's top left. `click` also accepts `button` with `left`, `right` or `middle`. |
| `drag` | `x`, `y`, `to_x`, `to_y` |
| `mouse_down`, `mouse_up` | `x`, `y`. Use within one multi-step goal. Only moves and release can follow a held left button. The runner releases it on exit or after a ten-second hold limit. |
| `scroll` | `x`, `y`, signed integers `dx` and/or `dy` up to 20 lines per axis. Positive means right or down. The legacy `lines` field uses positive for up. |
| `stroke`, `circle`, `ellipse` | Draw inside an app by dragging. Use `points` with 2–64 normalized pairs for a stroke. Shapes take center `x`, `y` and `radius` relative to the shorter side or `rx`, `ry` relative to each axis. |
| `pen`, `marker`, `label`, `caption`, `clear` | Temporary display overlay. Pen and marker take `points`. Label takes `x`, `y`, `text`. Caption takes `text`. Clear removes the overlay. It also closes at the end of the goal. |
| `type` | `text` with 1–256 printable characters. General keyboard access permits model-composed text. |
| `key` or `press` | `key` names include letters, digits, arrows, `return`, `tab`, `escape`, `backspace`, `delete`, `space`, `home`, `end`, `pageup`, `pagedown` and F1–F12. |
| `hotkey` | `keys` such as `["primary","t"]`. Primary maps to Command on macOS and Control on Windows. Modifiers include `ctrl`, `shift`, `alt`, `cmd` on macOS and `win` on Windows. |
| `open_app`, `open_url` | `app` from the [supported app list](nanomage/actions.py) or a complete HTTP(S) `url` without credentials. Manual `gui --action` on a display with `--allow-launch` only. |
| `wait` | `ms` between 1 and 5000, interruptible. |
| `ask`, `reply` | Text sent to the conversation. A question waits for a reply before continuing the task. Neither sends desktop input. |
| `noop`, `done` | Model-only stop signals. Neither counts as verified completion. |

For example, preview a shortcut and a horizontal scroll with the following commands. Replace 4 with an active display ID.

```bash
python -m nanomage gui --screen 4 --action '{"op":"hotkey","keys":["primary","t"]}'
python -m nanomage gui --screen 4 --action '{"op":"scroll","x":0.5,"y":0.5,"dx":3}'
```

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

The standalone `caption.py` baseline samples one frame per second with OpenCV, with the long edge capped at 512 pixels. Mage-VL sees four consecutive samples as one video by default. Each window gets an independent answer. Short actions between samples can be missed, and captions can repeat or contain errors.

This uses Microsoft's [frame-based inference](https://github.com/microsoft/Mage/blob/main/mage_vl/inference_base.py) so the test produces output even when the scene is quiet. The optional event gate in Microsoft's streaming demo requires additional CUDA software. For live feeds, capture continues during inference and skips windows when the model is busy. Files process every window, including a short final one.

## Set up a fresh checkout

With Python 3.12, Bash, curl and shasum available, run

```bash
./setup.sh
.venv/bin/python caption.py
```

Setup creates a local virtual environment and caches the sample clip, about 9.5 GB of weights and the custom Python code from the [pinned Mage-VL checkpoint](https://huggingface.co/microsoft/Mage-VL/tree/d88b153285f1633a61b2f693c59c8576693af185). It checks the downloads against `assets.sha256`. Inference runs this code locally with Transformers and can run offline. Rerun setup to resume an interrupted download.

The default device order is CUDA, Apple Metal (MPS), then CPU. Use `--device cpu` for a slower fallback that needs about 19 GB for the weights alone.
