# NanoMage v2

## Module boundaries

| Module | Responsibility | Status |
| --- | --- | --- |
| [Audio and video input](streams/) | Publish timestamped video frames and 200 ms microphone chunks. Segment speech and update transcripts on the same timeline. | Shared by the [monitor](observe/) and [desktop agent](fast/session.py). |
| Inference service | Serve Mage-VL and Qwen through independent local SGLang workers. Accept text and timestamped clips. | Running |
| [Fast model loop](fast/) | Read video clips and user commands. Answer, hold, propose a burst or review a result and update the queue. | Implemented with local Mage-VL. |
| Slow model loop | Use Qwen to plan complex tasks and update context asynchronously. | Planned |
| [Harness](harness/) | Validate target-relative actions, dispatch native events and return receipts. | macOS implemented. Windows and Linux planned. |
| [Focus manager](harness/focus/manager.py) | Resolve the intended keyboard recipient, monitor focus, recover once and verify text edits before dependent input. | Implemented with macOS Accessibility and the AppKit demo. |
| [Action queue](harness/action_queue.py) | Accept atomic batches, order pending actions, enforce holds and wait for optional effect checks. | One target per queue. The controller holds the provisional plan and submits each reviewed input just before dispatch. |
| [Desktop workspace](workspace/) | Show the selected display, conversation, current task, queue and activity. Accept user instructions and interruptions. | Implemented with a shared [local server](chat/web.py) and compact view. |

Ordinary chat can use either text model. [Desktop mode](README.md#desktop-agent) creates a separate agent session bound to one browser connection and the fast worker. The slow planning loop and shared long-term context remain future work.

## Desktop workspace

[NanoMage Desktop](README.md#desktop-workspace) uses the same origin, capture library, microphone controls, local WebSocket and action policy as the original chat client. The workspace renders actual proposals and receipts. It never submits a native operation directly. A compact window mirrors the session and shares its draft. Switching views keeps a single agent connection.

The [question handler](fast/questions.py) reads a task snapshot and a recent clip when available. It returns plain text and has no way to submit an action. Questions can share model capacity with a running task. The desktop loop continues processing interruptions while inference is in progress.

Pausing revokes the current revision and discards uncommitted steps. Resume captures fresh video. If a successful receipt still needs verification, the loop retains the pre-input frame and compares it with the new clip before any subsequent dispatch. An interruption inside a native operation requires user clarification. A task stop clears these references.

## Rolling conversation

[ConversationWindow](fast/context.py) collects user and assistant pairs in submission order. Read-only questions, commands, previews, unsuccessful attempts, clarifications and completed tasks share the same window. The active goal and its delivery log remain separate from this rolling text. Each new decision takes a snapshot of earlier completed turns. That snapshot stays fixed for its visual reviews, so an overlapping question can inform a later command without changing an action already in progress.

The window has a 12-turn ceiling and a 3,600-byte serialized history budget in desktop prompts. It drops older pairs first and shortens an oversized latest exchange. The browser supplies recent text when starting a desktop session and receives updated pairs with completed responses. Reconnecting transfers only text. It cannot restore a target, authorize a retry, resume a queue or reuse an old clip. Reloading the tab clears the window.

## Stream input

Each session has a [capture rate controller](streams/cadence.py). Idle capture starts at 4 FPS and falls to 2 FPS after one second of identical frames. Any pixel or size change restores 4 FPS. Speech raises the target to 8 FPS. An accepted command or resume selects 10 FPS through planning, dispatch and verification. Pausing, waiting for clarification, finishing or cancelling returns capture to idle. The native timer wakes on rate changes and measures the next interval from the last capture start. Browser producers receive the new target only when it changes. The grid also samples immediately at each decision boundary. Capture pacing leaves model clip limits, post-input settling time and pre-dispatch checks independent.

Live control binds [ScreenCaptureKit](streams/macos.py) and the input harness to one macOS display ID and its logical bounds. It samples sRGB images with a maximum edge of 768 pixels. Each frame is timestamped at capture start on the server. The session rejects browser video and clock messages. The original chat monitor can request a 384-pixel JPEG once a second. The desktop workspace displays a JPEG at the capture resolution up to twice per second. Hiding the preview stops the JPEG feed. Both views receive frame notifications. The workspace uses macOS window titles to exclude recognized NanoMage controllers from the video and block pointer targets they cover. Disconnect stops the capture task and clears the frame buffer.

Preview and the standalone activity monitor use [browser capture](streams/capture.js). The browser also supplies the optional microphone in Live control. A local WebSocket transports bounded JPEG frames and 16 kHz mono PCM. Each packet begins with its channel and elapsed seconds. The microphone worklet uses the audio sample clock so delayed callbacks do not change the reported speech times.

[FrameBuffer](streams/screen.py) retains up to 24 frames. While Mage-VL describes a clip, capture continues. The next clip samples two to four real frames, keeping the previous endpoint when available. Relative frame times go to the vision processor. [SpeechBuffer](streams/speech.py) uses 20 ms voice activity decisions inside each 200 ms packet. The monitor and grid use WebRTC voice detection with 200 ms of pre-roll and 500 ms of silence. Provisional transcripts are produced about every 1.5 seconds.

Hands-free chat uses [Silero](streams/voice_activity.py) on the CPU. Each session keeps its own recurrent state and passes 512 new samples and 64 context samples to the local ONNX model. The buffer retains 500 ms of pre-roll to include the start of the wake word. At the eight-second buffer limit the session discards unfinished speech and waits for 900 ms of uninterrupted quiet before listening again. This prevents one continuous sound from repeatedly cancelling transcription or triggering actions.

[The monitor](observe/session.py) runs visual inference and local CPU transcription independently. The UI orders events by capture time and replaces interim speech by utterance start time. Stopping releases the browser tracks, drains pending analysis and makes the microphone recording available for playback and export. The monitor does not use the action queue.

## Fast control loop

1. [AgentSession](fast/session.py) receives frames and microphone packets while inference runs. A typed message, hands-free speech onset or a hold-to-talk press invalidates the current proposal and cancels pending input. Hands-free desktop mode uses 140 ms of voiced frames and 900 ms of silence to tolerate a pause after “Computer”. Only a final addressed transcript can issue a hands-free command. Hold-to-talk streams audio from the button press to release, which explicitly submits a single utterance without a wake word. Cancelled or expired recordings are discarded. Stale transcripts cannot override newer typed commands.
2. [FastLoop](fast/loop.py) buffers up to 16 frames as desktop capture runs. Each decision establishes a capture-time boundary, waits for at least two newer frames and sends a clip with relative times to SGLang. Live control takes the boundary from the server monotonic clock. For browser video, the server requests a missing clock acknowledgment or another sample once per second for up to nine seconds. Preview can sample the same shared track with ImageCapture when its regular reader stalls. Samples are timestamped before capture and late results are discarded. The grid starts streaming its board as soon as a round is ready, before the user gives a command.
3. [MagePolicy](fast/policy.py) receives the user goal, clarifications, recent dialogue and fresh frames. It can return a reply, a question or up to three ordered inputs. All entries must pass the same operation grammar and argument validation. The grid is limited to one click per round.
4. [FastLoop](fast/loop.py) owns the provisional queue. Only its head enters the native action queue, so focus, coordinates and permission checks are applied at execution time. A new command or speech interruption invalidates the whole old plan and any in-flight model response. Recent inputs from an interrupted task can inform the new request but pending operations cannot transfer. A clarification preserves the current goal and observed effects.
5. Preview ends after one simulated receipt. Live control [confirms the target window](fast/handoff.py) before collecting fresh video. It monitors Escape and compares the decision frame with the latest native frame. Before rendering a proposal it samples the same display again and checks for changes in the view, pointer target and keyboard focus. It rechecks the video before dispatch. Ordinary physical input does not cancel a decision. The controller checks the pinned target and Escape during dispatch and verification. A revision check at dispatch prevents a cancelled proposal from posting new events. A blocked first display check preserves the goal for one explicit retry. Cancellation, disconnection or another command clears it.
6. After each dispatch, Mage-VL receives a before-and-after clip, the current goal, earlier inputs, the last sent input and the unsent queue. A single constrained review returns evidence and a status. Only success permits a queue decision. The model can keep the remaining steps, replace them with a new list or finish. An empty queue cannot be kept. The response is bounded by the remaining action budget. An unchanged frame vetoes success based solely on video. For a verified native edit the field value is independent evidence of text delivery.
7. The next input uses the review clip and is checked again against the current target before dispatch. A pending or uncertain result gets a second observation without repeating the input. Only a pending result on the second review allows a third full review. It uses a new stable pair of frames when the screen has changed or there is no queued action. Each review cycle allows at most three full reviews and one readiness check. A negative readiness answer ends the cycle. For a pending step with a stable view and a queued action, Mage-VL compares the original frame, the latest pending observation and two fresh frames. It must confirm both the immediate effect and readiness for that specific next input. This check can only retain the existing queue or hold it. A changed view or empty queue requires a full review while the review budget allows. The final readiness check cannot replan or approve a changed view. Visual checks alone cannot confirm progress on identical frames. Failure, unresolved evidence or a question clears pending work and holds the task for a reply. Each goal is limited to six actions and each turn to two minutes. A successful run of N actions normally uses N + 1 foreground model calls, with additional checks for activation after typing.

### Verified text entry

A complete, dispatched native type receipt with verified text and a matching character count is tied to the current input. The monitor receives a confirmation flag. The controller checks the original recipient and field fingerprint before and after model review. The model evaluates the current interface using the latest frames. A failed visual check of the next step does not offer to retype an already confirmed edit.

When the proposed next input is Return, Mage-VL first reads the selected target without seeing the requested name in its prompt. If its answer echoes the typed query, an independent check must confirm a visible selection. The model then judges whether that target matches the goal. Missing or mismatched selections cannot release Return. Native focus, value, screen and revision checks still apply at dispatch.

### Explicit retries

A failed or unconfirmed visual check clears the pending plan. A retry keeps the goal, previous successful steps and the delivery log. The retry button belongs to one specific wait revision. The model receives a fresh clip and excludes the superseded attempt from completed steps. Only the first proposed input can repeat the selected operation. A different first input consumes the permission as well. All dispatch checks and the six-action limit still apply. Automatic duplicates and inconclusive results require an explicit **Retry step** confirmation.

If a retry is blocked before native dispatch, the same goal goes back on hold with a new retry button revision. A subsequent decision receives the original goal, completed steps, the prior failed input and observation, and the most recent blocking reason. The loop consumes authorization at dispatch and records an attempt as superseded only after a delivery receipt. A standalone retry with no eligible task produces a local explanation and no model call.

### Window handoff and follow-up context

The live session registers the visible NanoMage controller window IDs and processes when it connects. The first command proceeds immediately if an eligible window has focus. Otherwise the session shows which display needs focus and waits on capture and cancellation events for up to 12 seconds. A transient disagreement between Quartz and AppKit triggers a bounded retry. The main thread services Cocoa activation notifications before checking both sources again.

The controller associates a verified effect with the normal window observed on the selected display. It discards text-field handles, unverified targets and windows selected by physical input during that observation. When a registered NanoMage window takes focus, macOS Accessibility can raise the saved window once, including a second window of the same application. The PID, window ID, bounds and title must still match. An ambiguous Accessibility match, modal dialog, physical takeover or cancellation prevents further focus changes. After a raise, the controller confirms the foreground window and requires fresh video before deciding. It never switches tabs within one window.

For a follow-up in the same verified window, the decision prompt can reference the last completed request and its visible result. It receives no reusable coordinates or executable steps from that completed task. A reply to an open clarification gets its own labeled turn. Cancel and disconnect clear the saved window and task context.

If the view changes before a queued continuation can run, the controller can reassess once per dispatched action. It looks for two matching fresh frames in up to three samples of the video stream. It combines these with the original pre-action frame and asks Mage-VL to review the last effect and unsent queue again. The controller replaces the prior assessment without repeating the input or consuming another action slot. A new goal invalidates the reassessment.

All applications use the same decision grammar. The harness can reject unsafe or stale input. Only the model supplies actions. For keyboard actions, the controller pins the focused window and field from observation through dispatch. Return immediately after a verified edit also requires the same field and unchanged value across decisions. A panel may resize between observations if its process, window ID, title and focused control still match and it remains within the selected display.

The [monitor](chat/monitor.js) renders the same connection's state in chat and an optional floating window. It tracks microphone power, video freshness, the elapsed time in the current phase and a bounded in-memory event list. A rejected transcript appears in the status area. Only the rejection reason enters the activity list. The floating window shares the main session's cancellation and disconnect controls.

The [queue API](README.md#driving-the-queue-from-python) treats `waitOp` as a revisioned hold in front of pending work. Only the controller changes the hold. An operation from the FIFO cannot remove it. If a hold arrives before the first event, the action returns to the front. If an operation has already started, it releases pressed inputs and reports partial delivery. A hold never restores cancelled work or clears a user pause.

Each platform implements the `Adapter` contract. The [dispatcher](harness/core.py) validates arguments, maps coordinates, binds the target and guards each native commit through the queue. The macOS implementation uses self-contained gestures and keeps application input separate from click-through annotations. It has no runtime dependency on v1. The controller can provide a verification callback to `ActionQueue.run()` or drive one action at a time with `step()`. The native demo verifies control state in-process.

## Visual prefill

[VisualPrefill](fast/prefill.py) watches incoming frames while the agent is idle, listening or waiting for the user to switch apps. Two consecutive pixel-identical captures form a candidate clip. Mage-VL processes that clip and the fixed decision instructions in a background request with `max_new_tokens=0`. The request contains no transcript, generates no action and has no path to the input queue. SGLang keeps the shared prefix in its normal KV cache.

A command still requires at least two fresh frames past its capture boundary. If all of them match the candidate exactly, the decision uses the candidate's original video and relative times. This preserves the same cache identity even with irregular capture intervals. The foreground request can share the prefix of an in-flight prefill. Cache eviction simply makes SGLang recompute the prefix. A changed pixel, resize, cancellation, disconnect, dispatch or failed prefill discards the candidate. The guard and post-input verification always use the actual fresh frames.

Each client process allows one speculative request at a time. Each session starts at most one every three seconds and skips repeated work for an unchanged view. A moving scene uses normal inference. The optimization trades background work for less waiting on stable views. A request already submitted to the single model slot can still delay a command if the view changes.

## Inference

The public Python interface lives in `inference`. Clients use `stream_chat` for conversation and `describe_video` for timestamped clips. Only the service plugin imports SGLang and the custom Mage model. The processes own the weights and KV caches independently of client sessions.

SGLang's standard Apple MPS path currently checks a list of tested multimodal architectures. Setup adds `MageVLForConditionalGeneration` to that list in the pinned, isolated source tree. The plugin uses Microsoft's original video processor and vision tower. It preserves per-frame timestamps, spatial grids and temporal patch positions, then uses SGLang's Qwen3 implementation with the **Mage checkpoint's own decoder weights**. The slow worker loads its own Qwen3 Instruct checkpoint.

A whole clip is one multimodal cache item with multiple token spans. SGLang derives its identity from the processed features and metadata. The same clip can be reused across prompts. A change in frame content or timing needs a distinct visual cache identity.
