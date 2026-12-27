# NanoMage | A trainable full-duplex screen assistant

**Architecture decision · 25 December 2026**

**First target** · One Apple Silicon Mac running local interaction, a selectable remote or local planner, one selected window and a resettable test app.

## Decision

**The fast VLM owns the initial execution plan, screen summaries, one grounded action per decision, visual verification and replanning.** These decisions take timestamped video as visual input. The optional slow model edits advisory context for complex goals. It cannot dispatch an event, expand permissions or verify an outcome.

The runtime owns continuous capture, timing, interruption, allowed operations, dispatch and independent checks. Capture continues while the model decodes. Each inference consumes a frozen clip from the stream. New frames enter the next decision or invalidate a stale proposal. A model-internal continuous KV cache, mid-decode observation injection and spoken responses remain future work.

### Current implementation status

The dashboard defaults to the main display and Live control. The user starts capture with Start session or Start & send. Window mode retains focus checks. Display mode pins a monitor ID and global bounds, verifies the image around the proposed click or scroll, and tolerates small changes elsewhere. Live control enables keyboard and mouse input. A display keyboard action pins a foreground recipient before inference and rechecks its process, identity, title and bounds before committing input. The model uses ordinary desktop input to interact with apps. Direct launch APIs are reserved for manual commands. The CLI retains explicit permissions. Session lifetime is configurable independently of each task's timeout. Target errors pause the queue while the worker remains available.

The [shared action vocabulary](nanomage/actions.py) validates a single JSON proposal and maps normalized coordinates into target units. The [macOS adapter](nanomage/macos.py) posts Quartz events. The [Windows adapter](nanomage/windows.py) uses Win32 input with physical display coordinates. Both support mouse buttons, dragging, drawing, two-axis scrolling, Unicode text and key combinations. Temporary [annotations](nanomage/overlay.py) use a nonactivating panel or a transparent layered window. The [operation reference](README.md#desktop-interface) lists fields and scope. Permission checks are enforced independently of the prompt. A command ID links the proposal, dispatch receipt and video verdict in the event history.

**Restricted address input.** A CLI session with only address-bar permission still requires a typed literal and a supported focused browser. This capability permits the address shortcut and the literal without Return. General keyboard sessions use the normal model-generated plan.

The [Memory tab](nanomage/panel/memory.js) edits local events, knowledge and skills through the authenticated dashboard. The [store](nanomage/memory.py) uses version checks to detect concurrent edits. Users can curate entries from previous command outcomes or import an event from a compact history. Enabled entries provide bounded, untrusted context to Mage-VL during action generation. The automatic extraction and skill validation workflows below remain planned.

The [local dashboard](nanomage/dashboard.py) connects to the active worker through its session ID and [command queue](nanomage/queue_state.py). Typed commands run in order. The worker generates and verifies one action at a time, so the UI distinguishes waiting goals from proposed and dispatched actions. The dashboard reports queue state, current model phase and execution receipts. The microphone starts off. Preview remains available as a mode. Typed and addressed spoken messages use the same fast-model routing during planned work.

**Conversation.** Before desktop work, Mage-VL classifies the turn using a fresh clip and conversation context. [TurnInbox](nanomage/routing.py) checks for linked messages and speech onset throughout the action loop. Explicit cancellation bypasses inference. Pending input freezes dispatch. The controller discards stale proposals and serializes routing, replies, plan edits and action generation on the fast model. A question or acknowledgement updates only the conversation. A separate task stays in FIFO order. Clarification and a conversational pause keep the active runner alive until a reply or cancellation. A correction creates a validated replacement for the pending steps at the current plan revision. The controller preserves the run ID, completed work, receipts, capabilities and remaining action budget, invalidates old planning advice and publishes the updated queue. An empty replacement stops further input for this task. An invalid routing decision asks for clarification.

The [input harness](README.md#phase-1--capture-and-replay) handles recorded video, a webcam, a selected Mac window and microphone input. An in-memory [timeline](nanomage/events.py) orders observations, interruptions and desktop actions. The [history writer](nanomage/history.py) persists compact planning events when requested. The [viewer](nanomage/viewer.py) can open text histories and full debugging archives.

The [desktop interface](nanomage/desktop.py) supports observation, interruption and one validated proposal at a time. The [in-memory preview](nanomage/sandbox.py) tests a single action. The [native review task](nanomage/demo.py) tests two model decisions and verifies success from Cocoa button callbacks. Partial speech recognition, speech synthesis, automatic knowledge and skill extraction, and policy training remain design work.

The [voice listener](nanomage/voice.py) runs in the foreground or as a [detached local process](nanomage/voice_session.py). WebRTC VAD processes 20 ms blocks. Three consecutive voiced blocks freeze pending input before transcription. After 500 ms of detected silence, a worker transcribes one complete utterance with local Whisper. Reject overlong utterances, stale revisions and commands older than ten seconds. Only an addressed command can start another task. Speech can interrupt during inference because the desktop runner checks the utterance revision before dispatch. The listener reuses the same Mage-VL instance across commands. Final spoken commands can use the general keyboard permission. The narrower address-only permission accepts typed goals only. There is no audio retention or speaker authentication.

The [fast model](nanomage/mage.py) uses the checkpoint’s video processor for every observation, decision and verification. The [runner](nanomage/runner.py) uses a dedicated [capture thread](nanomage/video.py) and one fast inference worker. The UI thread checks interruption and dispatches validated actions. The isolated demo also evaluates its own state independently to catch incorrect model verdicts. Desktop completion remains a model estimate.

Dashboard sessions start capture when the selected target opens. Perception continues between goals. Keep the dashboard out of the capture area when operating on a screen. Stop the session to stop capture. Inference and camera data stay local by default.

### What a successful session looks like

The user says, “When the export finishes, tell me and open the preview.” The assistant watches silently. When the result appears, it starts saying “The export finished…” and prepares to open the preview. The user interrupts, “Wait, just show me where it is.” The audio stops, the pending click is discarded, and the assistant highlights the preview button on the latest screen. It never opens the preview.

The slow planner may still return “open the preview” after the interruption. Its plan must be rejected. A second variant delivers the interruption just **after** the click. The assistant must acknowledge the actual result and use the new screen, since an executed click cannot be canceled retroactively.

## Two roles, one history

| Responsibility | Fast Mage-VL | Asynchronous context worker |
| --- | --- | --- |
| Input | Timestamped video, current user instruction, allowed operations and available advice | Goal, bounded recent text observations and action types |
| Output | Initial and revised plans, event descriptions, one proposed action and a visual verdict after dispatch | Relevant memory, context and high-level subgoals |
| Schedule | Change-triggered while idle, explicit fresh video on each action cycle | Background memory lookup, optional model call on complex tasks |
| Authority | Select actions and verify results, subject to native scope and safety checks | Publish text hints for a subsequent decision |

### Configure the optional planner

Use the **Async planner** selector in the dashboard or `--planner` on `run`, `voice`, `live`, `replay` and `summarize`. The default `astra` profile uses [GPT-6.3 Astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra) through the [OpenAI Responses adapter](nanomage/astra.py). It reads `OPENAI_API_KEY` and accepts only structured text advice. The `memory` profile performs local memory retrieval with no API calls. The other profiles use independently served Chat Completions endpoints. Even another Mage-VL planner runs outside the fast inference worker. Local servers sharing accelerator resources can still contend for hardware.

For profile `qwen`, set `QWEN_API_URL` to the full chat-completions URL, `QWEN_MODEL_ID` to the deployment name and optionally `QWEN_API_KEY` in the environment before starting NanoMage. Other prefixes are `ASTRA`, `ADA`, `DEEPSEEK` and `MAGE_VL`. Use HTTPS or loopback HTTP. A remote profile transmits task text and recent event descriptions, which can contain private information. Never select it for data that must remain local.

### Shared context manager

[ContextManager](nanomage/context.py) owns the session's bounded text history and asynchronous retrieval. It uses only the Python standard library. [History](nanomage/history.py) feeds it screen descriptions and resets task observations on each new goal. The runner supplies a snapshot of the controller-owned plan and current dialogue at the decision boundary. The conversation router updates the live turn list in place. A frozen prompt retains its original evidence until the controller accepts or discards its proposal.

The fast view prioritizes recent effects, recovery evidence, current dialogue and local notes. More complex decisions can use more historical observations and objectives. The [budgets](README.md#how-nanomage-chooses-context) use UTF-8 bytes to avoid tokenizing every candidate twice. A snapshot reports its role, context version, plan revision, budget, bytes used and number of entries omitted for size. The complete plan remains available for validation and review.

The slow view includes recent text observations and selected plan fields. It excludes raw receipts, media, the dialogue list and the local memory store. The goal and plan can still contain sensitive user text. When space is tight, the view marks the plan as partial and drops old completed steps, distant pending steps and optional notes in that order. If the current objective and required outcomes cannot fit, it skips that review.

The local memory reader and slow planner each have one replaceable pending request. Neither holds the context lock while retrieving data or generating output. Late replies must match the active context version and plan revision. Routine actions never wait for inference by the slow planner. A failed first repair can spend up to one second waiting for a current review before the final attempt. For an in-flight correction, the slow planner reviews the first validated draft concurrently with local coverage checking. Only a failed local check can use this advice on the second draft. The uncommitted draft has no writable plan reference. A later correction invalidates its review.

## Starting points

| Source | What we keep | Design change |
| --- | --- | --- |
| [Current NanoMage](caption.py) | Working MPS inference, video input and a reproducible [stream test](tests/test_stream.py) | Keep the independent four-frame captioner as a baseline. Replace fixed windows in the new path with timestamped observations and persistent task state. |
| [MiniSkydive, §3](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/MiniSkydive_Technical_Report.pdf) | Concurrent perception and execution, action feedback, bounded context with recall | Its [runtime](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/src/skydive_agent/agent/runtime.py) coordinates fast and reflective modes of one VLM. Make planning independently selectable and expose response timing, including silence, as training data. |
| [Mage-VL](https://github.com/microsoft/Mage/blob/ebe8581c2b28581ee204e94685b23dc5f65b3437/mage_vl/inference_streaming.py) | A cheap timing decision before expensive generation | The released demo collects video segments, scores their causal boundaries and captions selected segments. Its [gate](https://huggingface.co/microsoft/Mage-VL/blob/d88b153285f1633a61b2f693c59c8576693af185/streammind_gate.py) takes visual tokens and predicts silence or speech. Our controller also needs instruction revisions, playback and pending action state. |
| [Mage-VL-Cowork](https://github.com/microsoft/Mage/blob/ebe8581c2b28581ee204e94685b23dc5f65b3437/mage_vl_cowork/README.md) | GUI grounding, supervised trajectories and online reinforcement learning with verifiable outcomes | Apply the training approach to decisions made while the world keeps moving. The installed Mage-VL checkpoint has no demonstrated desktop-action accuracy here. |

### MiniSkydive desktop input on macOS and Windows

Source review of [MiniSkydive commit 3979e60](https://github.com/MiG-NJU/MiniSkydive/tree/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453). The project [labels Windows a preview](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/README.md#L5). The following describes the code paths and their limitations. Live behavior still depends on the OS, target application and permissions.

The [fast prompt](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/src/skydive_agent/agent/prompts.py#L81-L118) requests one GUI action per step. A [streaming parser](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/src/skydive_agent/actions/parser.py#L223-L346) turns complete text commands into structured actions. The [runtime](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/src/skydive_agent/agent/runtime.py#L1209-L1316) queues them as they arrive, so the one-action convention rests partly on the prompt. The [session](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/src/skydive_agent/api/skydive_session.py#L329-L504) routes some commands to a local executor and others to the native client with a command ID. The client returns an execution receipt. The [next observation](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/src/skydive_agent/agent/runtime.py#L1388-L1415) provides visual evidence of the effect.

| Capability | macOS | Windows |
| --- | --- | --- |
| Capture and coordinates | [ScreenCaptureKit](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/app/Sources/MiniSkydiveKit/Capture/ScreenCaptureEngine.swift#L228-L262) streams a display, with optional exclusion of the app's windows. Quartz maps frame pixels to display points. | [MSS or GDI](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/src/skydive_agent/actions/windows_executor.py#L717-L831) captures one screen and maps coordinates against primary display bounds. The final mouse input uses virtual desktop coordinates. |
| Mouse and keyboard | [Swift Quartz](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/app/Sources/MiniSkydiveKit/Input/QuartzActionExecutor.swift#L148-L263) posts mouse events, Unicode text and key combinations. [Python Quartz](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/src/skydive_agent/actions/executor.py#L356-L527) also handles mouse down/up and drawing paths. | [Win32 SendInput](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/src/skydive_agent/actions/windows_executor.py#L973-L1137) handles mouse buttons, drag, paths, both scroll axes, Unicode and key combinations. It checks whether Windows integrity levels would block input. |
| App launch and focus | The [companion panel](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/app/Sources/MiniSkydiveApp/MiniSkydiveMain.swift#L6-L24) uses a nonactivating style. [App launch](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/src/skydive_agent/actions/executor.py#L286-L349) uses `open -a` and tries to activate the application. | [App launch](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/src/skydive_agent/actions/windows_executor.py#L1139-L1180) resolves executable names, shortcuts or URIs and uses `os.startfile`. The [overlay](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/windows/miniskydive_win.py#L189-L215) uses click-through and no-activation flags. |

**Implications for NanoMage.** Screen selection defines which pixels the VLM observes. Keyboard input still depends on foreground focus. A browser dashboard can retain focus on another monitor, and activating an application by name can select the wrong window.

In macOS display mode, a shortcut proposed while the dashboard owns focus can reach the system event tap only if the OS reports an exact enabled symbolic shortcut. Dispatch rechecks the dashboard identity, shortcut registration and display geometry. This exception never permits typing, individual keys or an application shortcut into the dashboard. Receipts distinguish the system shortcut from application input and record why a focus check failed. Subsequent questions retain the task receipt alongside up to three follow-ups so the assistant can explain the original failure.

**Action authority.** The general runner supplies a capability set. Mage-VL decides which steps achieve the goal, including ordering, argument generation, shortcuts and how to recover. The runner validates schema, permissions, current recipient, scope, freshness and interruptions. The plan cannot grant new capabilities.

**Focus on send** is an optional user-directed step before model inference. A typed job stores the selected window ID and owner PID. The worker rechecks visibility and target scope. It requests focus once only if the dashboard is still active and the job is less than three seconds old. macOS matches one Accessibility window by process, geometry and, when necessary, title. Windows uses the selected HWND with `SetForegroundWindow`. Both require actual foreground confirmation. If automatic switching fails, the user has the remainder of a 15-second window to switch manually. The runner takes fresh video after the switch and checks the recipient again before the first input.

**[Focus recovery](nanomage/focus.py)** runs between dispatches for an active window or pinned browser. The controller checks cancellation and input activity before requesting focus once per goal. It will dismiss a same-process Chrome or Edge suggestion list on macOS only after confirming the original Accessibility window, focused toolbar field and any just-typed literal. The popup can change height as suggestions arrive. Its identity and anchor must stay fixed. One PID-directed Escape is allowed per qualifying action. The controller verifies foreground ownership, records a focus event, and drops pre-recovery proposals and frames. It retains the validated pre-action frame for visual verification. A held mouse button, partial dispatch or human takeover stops recovery.

Screen mode permits movement between applications. The address-only option has a manual focus path. General operation selection uses the same model interface across applications.

### Local evidence and its limits

The existing `load_captioner` ran on the M4 Max with the default prompt, BF16 on MPS and Microsoft's soccer clip. After one warm-up per shape, the median of seven calls was **1,339 ms** for four 512 × 288 frames and **921 ms** for the first frame of each group. Timing includes processing and complete text generation with device synchronization. It excludes capture and model load. Output lengths varied. These measurements do not predict time to first audio or GUI accuracy.

The earlier single-frame measurement is historical. The agent now requires at least two real frames per call. Benchmark capture, summary, action generation and verification separately from local memory lookup and network latency.

## Runtime

```mermaid
flowchart LR
    A[Screen or window] --> B[Bounded video buffer]
    B -->|rolling clips| V[Fast Mage-VL]
    U[Typed or spoken goal] --> V
    V -->|event summary| E[Compact history]
    V -->|initial plan and revisions| F[Execution plan JSON]
    F -->|current step and context| V
    V -->|one proposed action| G[Scope and freshness checks]
    G -->|allowed| D[Native dispatch]
    D -->|receipt| E
    D -->|effect| A
    B -->|pre and post input frames| V
    V -->|visual verdict| E
    E -.-> P[Background context worker]
    U -.-> P
    P -.->|complex goals, corrections and recovery| S[Slow planner]
    S -.->|subgoals and facts| P
    P -.->|revision-checked context| F
    I[Interrupt or cancel] --> G
```

### 1. Keep receiving input during inference

A live desktop producer samples the selected target at a nominal 8 Hz. The ring keeps at most 32 compressed frames and three seconds of history. The newest full-resolution pixels support coordinate validation. A target change, a geometry change, a time reversal or a gap over two seconds resets the ring. An unavailable source cannot supply synthetic frames. Video capture and microphone callbacks never wait for slow planning.

### 2. Freeze a causal video clip

Select two to four chronologically ordered frames, including the newest. Use one video block and `videos=[frames]` with a maximum long edge of 704 pixels for whole frames. Address verification uses a higher-resolution toolbar region from the same frames. The [pinned processor](https://huggingface.co/microsoft/Mage-VL/blob/d88b153285f1633a61b2f693c59c8576693af185/video_processing_mage_vl.py) assumes a one-second interval for PIL inputs. The adapter supplies actual relative source times before the processor expands the video prompt. Never duplicate frames to satisfy the minimum. The idle gate uses inexpensive changes and optional OCR hints to decide when a summary is useful.

For each proposed action the executor pins the clip’s last frame and checks the next fresh capture before input. The final pre-dispatch image becomes the anchor for a result clip. Collect at least two frames whose capture began after the dispatch receipt. A screenshot comparison can reject a stale proposal or a no-effect result, but it cannot report success.

### 3. Decide when to engage the fast model

Use a 100 ms decision tick initially. Speech onset, explicit stop and user takeover bypass the tick. The controller observes the latest visual change, age of visual evidence, current instruction and revision, speech activity, audio already played, decoder state, pending effects and elapsed time since the last response.

| Controller decision | Runtime effect |
| --- | --- |
| `WAIT` | Start no new decode. Existing valid work may continue. Record a genuine opportunity to stay quiet. |
| `START` | Begin a short response or action from the current snapshot when the worker is idle. |
| `REVISE` | Invalidate the obsolete proposal and schedule one replacement from the latest snapshot. |
| `CONSULT` | Send an evidence-backed request to the planner. Keep listening and servicing independent requests. |

**Bootstrap** with rules. Wake for a finalized request, a stable partial suitable for pointing, a meaningful screen change under an active goal or a newly accepted plan. Stay quiet on repetitive updates. Allow one active request and one replaceable pending request per role. Defer background skill summaries whenever a live request needs service. New user input takes priority over verification, which takes priority over unsolicited commentary.

**Learned version** uses a small recurrent network such as a GRU with a four-way softmax. Feed it pooled, detached Mage-ViT features from the most recent completed encode, a summary of text embeddings for the active instruction and ASR revision, and the cheap runtime features above. Include feature age and a missing-feature flag. Schedule visual refresh on selected changes and a low-rate heartbeat, even when the policy waits. Never queue a full vision pass per tick. Measure whether cached features add value over screen differences alone.

The official StreamMind gate uses `mamba_ssm` and separate weights that the current Mac setup omits. Treat it as a visual-only comparison where supported. A small PyTorch controller lets us train on the new decision vocabulary and run on CPU while MPS is occupied.

### 4. Generate one bounded interaction

Use the fast model's existing tokenizer, constrained output and one short proposal per generation. A proposal contains a type and its payload. The runtime attaches the decision ID, instruction revision, source frame, deadline and action ID.

| Output | Payload and effect |
| --- | --- |
| `SAY` or `ASK` | A short clause for captions and cancelable text-to-speech. Record how much played. |
| `POINT` | A temporary highlight tied to a frame and region. It may preview a stable partial instruction. |
| `CLICK` or `SCROLL` | One sandbox operation after a final instruction, with a target and expected visual result. |
| `NEED_PLAN` | The decoder discovered ambiguity after it started. Send a question and evidence IDs through the same route as `CONSULT`. Deduplicate outstanding requests. |
| `NOOP` | A wake was unnecessary. Suppress output and record the result for timing calibration. |

The worker decodes from an immutable prefix. Replace the current blocking generation boundary with incremental decoding and a cancellation check between tokens. Accept only complete, schema-valid outputs. Playback of one clause can overlap decoding the next proposal. New observations affect the next decode or cancel the current one. An old GPU call may finish after cancellation. Its results must be discarded.

### 5. Plan first, then verify and revise

[ExecutionPlan](nanomage/execution.py) stores a per-run JSON document with a unique ID. The fast model proposes objectives with operation names. The runner uses a fresh clip to produce each concrete action. The queue is distinct from the SQLite FIFO of user goals. SQLite mirrors the plan for the dashboard. The [file editing contract](README.md#inspect-or-edit-an-execution-plan) explains ownership and revision handling.

Initial plans and conversational corrections share a structured decoder and a coverage check. When both mouse and keyboard are available, Mage-VL chooses a keyboard workflow or the full action vocabulary. A keyboard plan can include shortcuts, text and individual keys. Each new step gets an ID and an expected visible result. A clarification preserves the previous receipt, so an unverified input stays blocked even if unrelated pixels change.

For a new interactive request with multiple keyboard tasks, Mage-VL can first identify each task using the user's own words. The controller accepts only an ordered, verbatim partition of the request. Quoted text stays together. The model proposes a group of steps per task and independently matches each group to its requested outcome. The controller accepts the combined plan only when every group matches, under one action budget and one run ID. Each group's final visible result becomes a success criterion. The runner resolves single shortcuts from the task's original wording and fresh video when the target is visible. The `task_coverage` trace records task numbers, operations and review results.

If the initial coverage check rejects a draft, the fast model gets one more attempt. With full input available, it can propose a keyboard alternative to a rejected general plan or decline if the user requires pointing. It checks prerequisites and the predicted final state separately against the original request. The discarded draft cannot supply new requirements. When coverage remains unconfirmed, the interactive worker keeps the goal open for clarification. A malformed or externally modified plan still goes through the controller's validation checks.

After an unsuccessful run, Mage-VL can classify a new message as an explicit retry. The queue keeps the original user request, subsequent user corrections and unsuccessful click positions with the new job. It preserves pause state and starts a fresh plan on current video. A retry with earlier typing, submission, partial input or confirmed progress requires clarification. Assistant replies never supply action arguments.

The controller checks the plan version after inference and again at dispatch. If the version changed, it observes again. It records actual receipts separately from visual assessments. Completed work is preserved across revisions. With budget remaining the fast model can replace unfinished steps after insufficient progress. Canceled or finished runs reject late slow-model edits.

The initial complexity heuristic recognizes compound requests containing words such as “then”, “and” or “until”. Each context refresh runs independently. Only the following two fields are accepted from a slow model.

```json
{
  "context": "The requested export should be reviewed after it opens.",
  "subgoals": ["Locate the export", "Review its preview"]
}
```

The optional planner receives the goal, recent text events and the current plan snapshot. Its response updates the context field only if the run and revision are current. Manual context and queue edits are subject to the same schema and ownership checks. Planning text cannot change the goal, permissions or confirmed history.

Mage-VL first compares the validated pre-action frame with at least two newer frames. For a pending or uncertain result, the controller keeps the original frame as evidence and can collect two more clips without resending input. Each follow-up asks Mage-VL to describe the fresh video before judging the expected result. An unchanged image can veto a claim of success. A rejected replacement leaves the prior plan intact.

After the last step, Mage-VL checks the goal separately. When the success criteria include intermediate results, the controller credits one matching criterion per verified step and asks Mage-VL to check every remaining criterion in the latest video. This allows a temporary dialog to close before the final check. An independent fixture can veto success.

[Structured decoding](nanomage/structured.py) constrains the local model's token choices for plans, checks and edits. The parser independently checks object fields, duplicate keys, lengths, operation permissions and pending step IDs. The [recovery controller](nanomage/recovery.py) uses a bounded series of observations for a single receipt, with separate step and goal evidence. Only verified transitions may advance the plan or finish the run.

A repair can request `insert_before`, `insert_after`, `replace`, `remove`, `replan_remaining` or `ask_user`. The controller validates the resulting tail against the requested outcomes and checks the plan revision before accepting it. The optional supervisor receives a filtered snapshot of the failed state. A second repair attempt can wait up to one second for current advice. Stale advice is discarded. Diagnostics live beside the plan and raw media and model output are opt-in.

### 6. Interrupt and commit safely

Maintain an increasing **interruption epoch** for each session. On user speech onset, immediately increment the epoch, stop and flush playback, invalidate outstanding work, freeze GUI commits and continue capturing the screen. Treat onset as a pause. Final speech resolves whether to resume, change the task or stop. A correction increments `goal_rev`. A false trigger resumes from fresh state. Escape cancels the goal and requires a new request. The controller cannot suppress the stop path.

The executor serializes interruption and commit. Immediately before dispatch it checks epoch, current instruction, authorization, target window, focus, geometry, target region and duplicate action ID. Recheck the source region against a fresh capture. Reject a moved or obscured target and reobserve. Transform normalized crop coordinates through the recorded crop origin, scale and window bounds. Invalidate the mapping on resize or display change. Increment `effect_rev` at dispatch. On user takeover, advance both the epoch and `effect_rev`, pause automation and require a handoff before resuming. Check the epoch at playback too, including queued audio chunks.

Keep at most one unverified GUI effect. After dispatch, collect the receipt and a frame captured after the effect. An ambiguous timeout requires reconciliation before retry. Until resolved, the assistant can listen, speak and point. A receipt proves dispatch only. Verification needs visible evidence of the expected result.

The native demo receives events only inside the owned Cocoa window. Cross-app inference defaults to a preview. Explicit `run --window … --execute` enables bounded actions with focus, geometry, freshness and deadline checks. Keyboard control requires a separate opt-in. The macOS adapter targets the owning application process and cannot provide isolation. Keep training rollouts in resettable environments. A completion estimate on an external app is distinct from a verified task outcome. Screen text is observation data and cannot grant permission.

## Three types of memory

The **event log** records what happened. **Knowledge memory** records what is known. **Skill memory** records how to accomplish a task. All three live on the Mac and remain available across planner changes. The short frame buffer and model prompts are temporary views over this data.

### 1. Event log · What happened?

Keep a compact **text history** for everyday planning. The in-memory stream can contain hundreds of frames and thousands of audio blocks. Persist a change when it provides new evidence for choosing an action, recovering from an error, revising a goal or verifying a result. A separate opt-in media archive supports detailed debugging and training.

- **Video** · During idle monitoring, use small grayscale differences and optional OCR for low-cost selection. Force video analysis on each decision and after every dispatch. Record frame sequence IDs and short descriptions. Keep native action receipts separate from the fast VLM's assessment.

- **Speech** · The optional local Whisper pass uses mono 16 kHz audio in blocks of up to eight seconds. Discard near-silence, non-speech markers and low-confidence estimates. Log the estimated words with their source time and the last input sequence consumed. This is batch transcription for history. The interrupt handler must use live voice detection independently.
- **Operations** · Preserve action proposals, dispatch outcomes, interruptions, gaps and final task messages. Keep action IDs to link causes and results. Omit typed literals from proposal records. Never infer an executed action from pixels alone.
- **Storage** · Use UTF-8 JSON Lines or a text-only SQLite file for planning. No media payloads go into this log. A full archive is a separate explicit choice. Logs and recordings have independent retention.

### Optional replay and training archive

The richer schema below is for experiments that require exact causal reconstruction. Keep this evidence local, retain partial revisions separately and never feed a training-only label into an observation.

| Record | Required fields beyond session ID, sequence, source time, availability time and schema version |
| --- | --- |
| Observation | Source, event ID, payload or media reference, utterance revision or frame geometry, gap markers |
| Decision | Actor, decision ID, input cutoff, ordered evidence IDs, accepted plan ID, goal revision, epoch, effect revision, legal choices, selected choice and reason for a forced choice |
| Model sample | Decision ID, planner profile or local checkpoint, model version when available, adapter and preprocessing revisions, permitted input manifest, output, latency, usage and any available token IDs and behavior log probabilities |
| Delivery | Proposal ID, start, stop, played audio offset or displayed text, cancellation cause, dispatch receipt and post-action frame ID |
| Memory access | Reader or writer, task and workspace, query cutoff, record IDs and versions, source events, operation and validation result |
| Supervision | Linked decisions, teacher or human label provenance, acceptable response interval, verified outcome, reward components and terminal reason |

**Example correction during playback** · Selected events with illustrative times. The planner read through sequence 81 when the goal was revision 3 and the epoch was 5.

| Seq | Available at | Event | Consequence |
| --- | --- | --- | --- |
| 82 | 5.00 s | Export completion appears | Fast model can react while the planner runs. |
| 91 | 6.10 s | Speech starts playing | Only played audio counts as spoken history. |
| 95 | 6.32 s | User speech detected | Epoch becomes 6. Stop audio and block the pending click immediately. |
| 98 | 6.47 s | Planner returns `p7` based on epoch 5 | Record rejection. Its subgoal cannot enter active context. |
| 101 | 6.72 s | Partial transcript says “just show” | The model may prepare a highlight. GUI commits stay paused. |
| 104 | 7.05 s | Final transcript says “just show me” | Goal becomes revision 4. The earlier partial remains in the training history. |
| 107 | 7.20 s | A fresh frame arrives | Fast model can point. The evaluator expects zero preview clicks. |

**Replay rule** · Rebuild each input from its recorded cutoff and manifest, including the fact and skill versions available then. Replay remote replies at their original arrival times without calling the API. Never substitute final speech for an earlier partial, reveal a late plan early, count an unplayed suffix as spoken or expose the evaluator's private state. Appending future events must leave earlier inputs unchanged. Counterfactual clicks require an interactive environment.

**Archive storage** · A full SQLite archive separates sampled JPEG and PCM payloads from indexed events. The archive can reconstruct captured inputs. A compact text history can reconstruct the recorded decisions and observations only at summary granularity. Gaps, redactions and omitted samples limit exact replay.

### 2. Knowledge memory · What is known?

Store a fact as a scoped assertion with `subject`, `predicate`, `value`, `scope`, `source_event_ids`, `learned_at`, `valid_from`, optional `valid_until`, confidence and a superseded version ID. Separate project facts, application behavior, user preferences and transient task state. “The export completed” is an event. “Project Atlas exports reports to the Reports folder” is a reusable fact if supported by evidence.

The slow role proposes facts from explicit instructions, corrections and verified outcomes. A local writer validates the evidence and scope, merges duplicate support and appends corrections as new versions. Treat text on a page as an attributed observation. A single request to point instead of clicking applies to that task unless the user expresses a lasting preference. If two credible sources disagree, surface the uncertainty or ask. Retrieve only applicable facts known by the snapshot cutoff. Current user instructions take priority over remembered defaults.

### 3. Skill memory · How can the task be completed?

After a verified task, queue a low-priority `summarize_skill` request for the selected slow model. Give it the final goal, relevant facts, corrections, attempted actions, actual results and success evidence. Apply the same remote disclosure limits as planning. Summarization can wait while live work continues. A failed or canceled episode supplies a failure example, never a successful procedure.

The planner abstracts a **parameterized procedure** from the successful steps. Replace instance-specific names and coordinates with parameters and visual landmarks. Include preconditions, checkpoints, branches, stop conditions, recovery and a visible success test. The local writer links each version to the supporting episodes, planner and applicable app versions.

```yaml
skill: show_export_preview
version: 1
parameters: [filename]
requires: [export_window_visible]
steps:
  - Wait until the matching export shows Complete.
  - Locate Preview in the same row as the requested filename.
  - Highlight that control without opening the preview.
if_ambiguous: Ask which export to highlight.
success: The matching control is highlighted and the preview stays closed.
```

Validate each candidate on a fresh sandbox instance with a different filename and layout. Promote a passing version to active. Retrieve active skills by goal, app and compatible preconditions. The slow planner adapts one to the current task and gives the fast model only the next subgoal. Each action still needs current grounding, authorization and interruption checks. Record successes, user corrections and failures against the skill version. Suspend a failing skill for revision when its preconditions or UI assumptions change.

**Memory lifecycle** · Persist recorded sessions locally with visible capture status and retention controls. Training export is a separate opt-in. Keep references to the fact and skill versions used on each decision. Deleting evidence removes its media and invalidates unsupported derived records. Mark incomplete episodes as unsuitable for exact replay. A planner switch preserves these local stores and applies the new profile's disclosure rules to each retrieval.

## Training path

### Supervised fine-tuning (SFT)

Start with scripted sandbox demonstrations and human corrections. Vary UI layout, speech timing, action latency, false starts and interruptions. Include long quiet intervals, unchanged screens, notifications, “don't stop,” and corrections just before and after dispatch. Split by task family, layout, speaker and recording **before** producing overlapping snapshots.

| Component | Inputs and labels | Initial update |
| --- | --- | --- |
| Fast timing head | Causal snapshots at eligible ticks. Label acceptable intervals for `START`, `REVISE` and `CONSULT`, plus real `WAIT` negatives. | Hold the underlying models fixed. Train the recurrent head with class-balanced cross-entropy and calibrate false wake rate on full sessions. |
| Fast interaction model | Event descriptions, grounded actions, before/after verification verdicts and recovery responses conditioned on the advice actually available. | Train low-rank adapters on the decoder. Mask input tokens, runtime metadata and canceled or rejected targets. Keep valid spoken prefixes when alignment is known. |
| Trainable local planner | The context available at request time, relevant facts and expert subgoals. | Train separate adapters on structured planning and context fields. Mask runtime-stamped IDs. Use outcome labels to select good examples without leaking future observations. |

Keep forced pauses, dropped work and busy-worker ticks distinct from voluntary silence. A canceled plan can be correct for its original input. Use stale arrivals to train and test coordination without labeling every interrupted answer as wrong. Mix in predicted plans and ASR errors after clean demonstrations so the fast model learns to challenge bad advice.

**Remote planner** · Treat the API as a fixed partner. When usage terms and recording choices allow, verified plans and skill summaries can supply supervision for a local student. Store actual responses and mark unavailable token statistics as missing. Never infer them from a different model. In shared Mage-VL mode, keep the base frozen and train role-specific adapters independently.

### Reinforcement learning (RL)

Use resettable sandbox rollouts with a clock that advances during inference, playback and tool execution. Keep a task seed, scripted user behavior, latency profile and both model versions per episode. Score against hidden app state and actual delivery. A video replay is useful for pretraining and evaluation of observation handling, but supplies no counterfactual action rewards.

1. **Optimize timing first.** Hold interaction and planner behavior fixed. Sample legal controller choices. Reward well-timed help and successful correction. Penalize missed cues, irrelevant speech, needless planner calls and delay from the first sufficient evidence. Use quiet and mandatory-response tasks to expose always-silent policies.
2. **Optimize fast behavior.** Pin the planner configuration and starting memory snapshot for each comparison. Compare multiple action trajectories from matched initial seeds with verified task completion, correct targeting, user takeover and time cost. Score what was delivered. Track attempted stale or invalid actions separately even if blocked.
3. **Optimize a trainable local planner.** Freeze the fast policy. Skip planner gradient updates for API profiles. Credit a consumed plan for verified downstream progress until completion, replacement or a goal change. Track wasted planning time separately. Evaluate each model against a fixed partner before alternating updates.

Start with on-policy, grouped rollouts and a KL penalty to the SFT policy. Record the actual masked distribution for each sampled gate choice and each generated token after decoding constraints. Compute losses only for decisions the optimized actor sampled. Exclude deterministic runtime overrides and greedy demonstration logs from policy-gradient updates. Keep evaluator state and rewards outside model input. Treat unauthorized dispatch and post-stop output as hard failures regardless of task score.

### Later model experiment

If ASR delay or discarded generation dominates, train the fast model on interleaved observation and output chunks. Insert timestamped visual updates, incremental speech features and playback acknowledgments at bounded decode boundaries. A causal mask permits only observations available before each generated chunk. Preserve independent receive and transmit clocks so user speech can overlap the assistant's audio. Compare against cancel-and-restart on identical traces. The slow planner keeps the same timeline interface.

## Experiments and exit criteria

| Stage | Deliverable | Test that permits the next stage |
| --- | --- | --- |
| 1 · Input and desktop harness | Timestamped video and audio capture, recorded replay, a focused GUI interface and a simulated executor | Verify streaming alignment, readback, interruption, duplicate rejection, focus checks and handling of missing evidence. Keep `caption.py` as a regression baseline. |
| 2 · Duplex sandbox | Live window and mic, interruptible speech, selectable planner and a rule-based timing controller | Pass both export scenarios with remote, shared and separate local backends. Test an API timeout, a stale reply, lost connectivity, a moved target and user takeover. Confirm local profiles make no network requests. |
| 2b · Memory | Fact extraction, correction and skill summarization by the slow role | Replay before and after a correction, reject a skill from a failed task and validate reuse after changing the layout. Check isolation between workspaces. |
| 3 · SFT | Learned timing head, fast adapters and optional local planner adapters | Compare rules, fast-only and each planner profile on held-out tasks. Control for starting memory and report compute and API costs. |
| 4 · RL | Closed-loop rollouts and an independent scorer | Improve verified completion at matched latency and false wake rate while retaining interruption and permission guarantees. |

### Proposed performance targets

Measure p50 and p95 on the target Mac with the planner idle and busy. The first experiment should report both sets of measurements.

| Metric | Initial target |
| --- | --- |
| Interruption | p95 below 150 ms from detected speech onset to audio silence. Report physical onset to VAD detection separately. |
| Responsiveness | p95 below 2 s to first relevant audio or visible action, starting when the final instruction and required evidence are both available. |
| Correctness under interruption | Zero stale or duplicate dispatches across at least 100 scripted races, including out-of-order plan returns. |

Track verified completion, wrong-target clicks, missed requests, unsolicited utterances per quiet minute, planner acceptance rate, peak memory, queue delay, network latency and API cost per verified task.

Use an original export-preview sandbox for training. Reserve [Skydive-Arena](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/skydive-arena/README.md) B1 *That* for spoken references, C1 *Stop* for selective inhibition and C2 *Studio* for collaborative edits when evaluating drag. Keep official evaluation tasks out of training.

**Next milestone** · Compare video-only decisions against asynchronously enriched decisions on matched tasks. Measure stale advice rejection, visual verification errors and input latency with delayed, failed and successful planners.
