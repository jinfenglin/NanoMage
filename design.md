# NanoMage | A trainable full-duplex screen assistant

**Architecture decision · 25 December 2026**

**First target** · One Apple Silicon Mac running local interaction, a selectable remote or local planner, one selected window and a resettable test app.

## Decision

Use **two roles sharing one ordered timeline**. Local Mage-VL handles fast interaction. A remote API model is the primary slow planner. The planner can also reuse the running Mage-VL instance or run a separate local checkpoint. It plans, checks results and revises subgoals in the background. Only the fast path can address the user or request a sandbox action. The runtime owns interruption, permissions and dispatch.

**Agreed scope** · Screen and microphone input, spoken output, sandbox actions and interruption during any of them. The checkpoints, timing budgets and training objectives below are proposed starting points. The existing visual captioner remains the inference baseline.

**Full duplex** means the user can speak or take over the screen while NanoMage is speaking, planning, decoding or waiting for an action result. The first version uses streaming speech recognition and interruptible speech synthesis around the fast model. New evidence can cancel and restart a decode. Native audio tokens and inserting observations into an active decode are later experiments.

### Current implementation status

The [input harness](README.md#phase-1--capture-and-replay) handles recorded video, a webcam, a selected Mac window and microphone input. An in-memory [timeline](nanomage/events.py) orders observations, interruptions and desktop actions. The [history writer](nanomage/history.py) persists compact planning events when requested. The [viewer](nanomage/viewer.py) can open text histories and full debugging archives.

The [desktop interface](nanomage/desktop.py) supports observation, interruption and one validated proposal at a time. The [in-memory preview](nanomage/sandbox.py) tests a single action. The [native review task](nanomage/demo.py) tests two model decisions and verifies success from Cocoa button callbacks. The planner, partial speech recognition, speech synthesis, automatic knowledge and skill extraction, and policy training remain design work.

The [voice listener](nanomage/voice.py) runs in the foreground or as a [detached local process](nanomage/voice_session.py). WebRTC VAD processes 20 ms blocks. Three consecutive voiced blocks invalidate the previous command. After 500 ms of detected silence, a worker transcribes one complete utterance with local Whisper. Reject overlong utterances, stale revisions and commands older than ten seconds. Only an addressed command can start another task. Speech can interrupt during inference because the desktop runner checks the utterance revision before dispatch. The listener reuses the same Mage-VL instance across commands. Keyboard input stays disabled. There is no audio retention or speaker authentication.

The [fast model](nanomage/mage.py) shares one local Mage-VL instance across event summarization, goal checks and action generation. The [desktop loop](nanomage/runner.py) runs inference off the main thread and serializes dispatch. It supplies the latest image, an unverified summary, the explicit goal and previous dispatched operations to the next decision. Strict parsing and validation happen after generation. A changed screen invalidates the pending proposal. The runner may reobserve and generate a replacement once before stopping. An unchanged post-action screen stops the run. Full conversational duplex and constrained decoding remain future work.

### What a successful session looks like

The user says, “When the export finishes, tell me and open the preview.” The assistant watches silently. When the result appears, it starts saying “The export finished…” and prepares to open the preview. The user interrupts, “Wait, just show me where it is.” The audio stops, the pending click is discarded, and the assistant highlights the preview button on the latest screen. It never opens the preview.

The slow planner may still return “open the preview” after the interruption. Its plan must be rejected. A second variant delivers the interruption just **after** the click. The assistant must acknowledge the actual result and use the new screen, since an executed click cannot be canceled retroactively.

## Two roles, one history

| Responsibility | Fast interaction model | Slow planning model |
| --- | --- | --- |
| Model | Existing [Mage-VL 4B](https://huggingface.co/microsoft/Mage-VL/tree/d88b153285f1633a61b2f693c59c8576693af185) with a small timing head | GPT Astra or Ada via API, shared Mage-VL, or another local model |
| Input | Recent frames, active utterance, delivered speech, last action and valid subgoal | Current goal, constraints, outcomes, relevant history and permitted visual evidence |
| Output | Wait, speak, ask, point, request an action or request help | A subgoal, evidence, preconditions, success test and fallback |
| Scheduling | Event-driven and preemptible. Handles simple requests independently. | Asynchronous on multi-step goals, ambiguity, failed progress and verification. |
| Training | Timing, grounding, concise speech, interruption recovery | Decomposition, planning under uncertainty, verification and replanning |

The roles share evidence IDs and observed effects. Each role builds its own prompt and maintains its own attention cache, even when both reuse the same weights. A plan names the intended target by meaning. The fast model must locate it again on the current screen.

### Select the slow planner

Use one launch parameter, **`--planner <profile>`**, on the future duplex runner. It selects the backend for planning, verification and memory updates for the session. It leaves the fast model, voice pipeline and executor unchanged. These are design examples. The current `caption.py` remains a captioning tool.

| Parameter | Where planning runs | Behavior |
| --- | --- | --- |
| `--planner astra` | Remote GPT Astra API | Proposed first demo. Offload deliberation while Mage-VL stays available for interaction. |
| `--planner ada` | Remote GPT Ada API | Use the Ada deployment with the same request and response contract. |
| `--planner mage-vl` | Existing local Mage-VL instance | Load the base weights once. Use a planner prompt, separate decode state and lower scheduling priority. |
| `--planner qwen` | Separate local checkpoint | Initial vision-capable candidate is [Qwen3-VL-8B-Instruct](https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct/tree/0c351dd01ed87e9c1b53cbc748cba10e6187ff3b). |
| `--planner deepseek` | Separate local checkpoint | Use a configured DeepSeek checkpoint. A text-only checkpoint receives local descriptions with evidence IDs. |

Resolve the command-line choice first, then the user's saved default. With neither set, reuse `mage-vl` so a new installation stays local. A profile selects exactly one backend. Unknown profiles, missing model files or missing API configuration produce a startup error. Never switch providers or send local evidence to a remote service automatically.

This example makes Astra the saved default. Only the selected profile needs to be configured.

```toml
[planner]
default = "astra"
timeout_s = 10

[planner.profiles.astra]
backend = "remote_api"
endpoint_env = "ASTRA_API_URL"
model_env = "ASTRA_MODEL_ID"
credential_env = "ASTRA_API_KEY"
evidence = "text"

[planner.profiles.ada]
backend = "remote_api"
endpoint_env = "ADA_API_URL"
model_env = "ADA_MODEL_ID"
credential_env = "ADA_API_KEY"
evidence = "text"

[planner.profiles.mage-vl]
backend = "shared_fast"
evidence = "images"

[planner.profiles.qwen]
backend = "local"
checkpoint_env = "QWEN_MODEL_PATH"
evidence = "images"

[planner.profiles.deepseek]
backend = "local"
checkpoint_env = "DEEPSEEK_MODEL_PATH"
evidence = "text"
```

`astra` and `ada` are NanoMage profile names. Resolve the actual deployment IDs, authentication and capabilities from the configured API. Keep credentials outside prompts, source files and training logs. Adding another model that uses an existing adapter requires only a new profile.

### One planner interface

All backends implement `request(kind, snapshot, deadline, cancellation) → result`. A snapshot carries the task, request type, revision numbers, relevant observations and evidence IDs. An adapter translates it into the provider's format and validates a complete plan, verification or memory proposal against the schema for that request type. The local coordinator owns request IDs, timestamps and revocation. A provider has no access to the executor.

- **Remote API** · Send a bounded, stateless request for each planning or memory job. Default to redacted task text, relevant transcript excerpts, local screen descriptions and action outcomes. Only a profile explicitly configured for images and a vision-capable endpoint may receive selected redacted crops. Raw microphone audio, the continuous screen stream and the full timeline and memory stores stay local. Show the active profile, destination and evidence mode at startup.
- **Shared Mage-VL** · Run one inference worker with two priority queues. Suspend or cancel planner work between bounded chunks when fast work arrives. Keep the roles' caches and any adapters isolated. A shared instance saves memory but cannot guarantee simultaneous decoding.
- **Separate local model** · Load only the selected checkpoint alongside Mage-VL. Both local modes run offline with installed weights. For a text-only backend, the fast model supplies grounded observations. If the evidence cannot establish a visual outcome, return `UNKNOWN` or request another observation.

Use a configurable deadline per planning request. On interruption, cancel the request where supported and discard any late completion locally. On timeout, rate limit, malformed response or connection failure, record the failure and keep the fast path responsive. Let the fast model handle independent requests. Pause actions that require the missing plan or verification. Retry a transient failure at most once while the request is current and within its original deadline.

## Starting points

| Source | What we keep | Design change |
| --- | --- | --- |
| [Current NanoMage](caption.py) | Working MPS inference, video input and a reproducible [stream test](tests/test_stream.py) | Keep the independent four-frame captioner as a baseline. Replace fixed windows in the new path with timestamped observations and persistent task state. |
| [MiniSkydive, §3](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/MiniSkydive_Technical_Report.pdf) | Concurrent perception and execution, action feedback, bounded context with recall | Its [runtime](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/src/skydive_agent/agent/runtime.py) coordinates fast and reflective modes of one VLM. Make planning independently selectable and expose response timing, including silence, as training data. |
| [Mage-VL](https://github.com/microsoft/Mage/blob/ebe8581c2b28581ee204e94685b23dc5f65b3437/mage_vl/inference_streaming.py) | A cheap timing decision before expensive generation | The released demo collects video segments, scores their causal boundaries and captions selected segments. Its [gate](https://huggingface.co/microsoft/Mage-VL/blob/d88b153285f1633a61b2f693c59c8576693af185/streammind_gate.py) takes visual tokens and predicts silence or speech. Our controller also needs instruction revisions, playback and pending action state. |
| [Mage-VL-Cowork](https://github.com/microsoft/Mage/blob/ebe8581c2b28581ee204e94685b23dc5f65b3437/mage_vl_cowork/README.md) | GUI grounding, supervised trajectories and online reinforcement learning with verifiable outcomes | Apply the training approach to decisions made while the world keeps moving. The installed Mage-VL checkpoint has no demonstrated desktop-action accuracy here. |

### Local evidence and its limits

The existing `load_captioner` ran on the M4 Max with the default prompt, BF16 on MPS and Microsoft's soccer clip. After one warm-up per shape, the median of seven calls was **1,339 ms** for four 512 × 288 frames and **921 ms** for the first frame of each group. Timing includes processing and complete text generation with device synchronization. It excludes capture and model load. Output lengths varied. These measurements do not predict time to first audio or GUI accuracy.

Remote planning and shared Mage-VL each require one local copy of Mage-VL, about **9.5 GB** of BF16 weights. The separate local Qwen example brings the combined weights to approximately **27 GB** before caches, activations, audio and the OS on this 64 GB Mac. Only Mage-VL has been run here. Measure network delay for remote planning and MPS contention for local planning. Keep voice detection, playback and the stop path on CPU. Never wait for a planner slot to stop output.

## Runtime

```mermaid
flowchart LR
    S[Screen or replay] --> E[Event log]
    A[Mic or scripted speech] --> V[Voice detection and streaming ASR]
    V --> E
    E --> H[Task state and recent evidence]
    H --> G[Fast timing head]
    G -->|request or revise| D[Fast interaction model]
    G -->|consult| E
    H -->|recent snapshot and valid plan| D
    H -->|bounded snapshot| P[Planner adapter]
    P <-->|API profile| RA[Remote Astra or Ada]
    P <-->|shared profile| LM[Existing Mage-VL worker]
    P <-->|local profile| LC[Local Qwen or DeepSeek]
    P -->|validated plan or verification| E
    P -->|proposed facts and skills| M[Local memory validation]
    M -->|versioned writes| E
    E -->|accepted facts| K[Knowledge memory]
    E -->|accepted procedures| L[Skill memory]
    K -->|relevant facts| H
    L -->|matching skills| H
    D -->|help request| E
    D -->|structured proposal| B[Output checks]
    V -->|speech onset| I[Interrupt handler]
    X[Escape or user takeover] --> I
    I -->|invalidate pending output| B
    I -->|new epoch| E
    B --> T[Speech and captions]
    B --> U[Overlay or sandbox action]
    I -->|flush playback| T
    T -->|delivered prefix| E
    U -->|receipt and next screen| E
    E -.-> R[Opt-in training and replay export]
```

### 1. Keep receiving input during output

- **Screen** · Start with the existing recording and timed events, then add a macOS ScreenCaptureKit source for one window. Start at 8 captures/s for cheap change detection. Keep a short native-resolution ring for crops, downsampled keyframes for context, cursor position and the coordinate transform for each frame. Exclude the assistant's overlay from capture. A periodic refresh catches small changes.
- **Voice** · Use local voice activity detection (VAD) and streaming automatic speech recognition (ASR). Emit speech start, partial revisions, final text and speech end independently. Use playback as an echo-cancellation reference, with headphones as a first test. Keep the microphone open during speech synthesis. Typed instructions enter as finalized input.
- **Timing** · Give each event a session sequence number, source time and availability time on one monotonic clock. Source time anchors “that one” to the screen seen when the word was spoken. Availability time determines what the policy could know. A late transcript can refer back to a frame without rewriting an earlier decision.
- **Load** · Keep capture and playback independent of inference and network I/O. Assign sequence IDs before coalescing redundant frames or superseded partials for inference. Persist only meaningful transitions in the planning log. Preserve stops, corrections, final text, execution receipts and playback progress. If critical input is lost, log the gap, pause actions and request a fresh observation.

### 2. Construct the policy input

At decision time `t`, freeze a snapshot of events available by `t`. Pin the current goal, constraints, last correction, active speech and outstanding action IDs. Include recent delivered dialogue, verified effects and the latest screen. On a reference such as “the previous one,” also retrieve the frame nearest the spoken reference and its subsequent change. If the evidence has expired, ask for clarification.

Start with an 8,192-token fast input budget and a 10-second ring of compressed screen frames. Give the fast model at most two historical thumbnails, a current overview and a detail crop. Cap planner input at 16,384 tokens or the backend's usable input limit, whichever is smaller. Include relevant facts, matching skills and permitted keyframes by ID. Evict old images before goal text or pending effects. Mark recalled frames as historical so they cannot authorize a click on the current screen.

The [pinned Mage-VL processor](https://huggingface.co/microsoft/Mage-VL/blob/d88b153285f1633a61b2f693c59c8576693af185/video_processing_mage_vl.py) assigns successive integer seconds to predecoded video frames. For irregular sampling, send ordered **image** blocks with explicit times and crop coordinates. A local processor check with two 512 × 288 images and one 768 × 432 image yielded 624 visual tokens. This checks packing only. Test timestamp comprehension and small-text recognition separately.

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

### 5. Plan asynchronously and reject stale advice

For live interaction, the planner wakes on a multi-step goal, a help request, a missing expected result or fresh post-action evidence. It reads a snapshot up to a specific sequence number. It can request more historical evidence or propose a short structured plan. It cannot speak, dispatch GUI events or directly edit the fast model's context.

```json
{
  "kind": "plan",
  "plan_id": "p7",
  "basis": {"seq": 81, "goal_rev": 3, "epoch": 5, "effect_rev": 1},
  "evidence": ["utterance-4-final", "frame-68"],
  "subgoal": "Open the completed export preview",
  "requires": ["export complete", "preview control visible"],
  "success": "preview shows the exported filename",
  "fallback": "ask which export if multiple results match"
}
```

The runtime assigns a monotonically increasing request ID to each planner job and stamps its input basis. Append every result to the timeline. Only the latest request for the active goal can supply a plan. Check its goal, interruption epoch, effect revision and evidence IDs. The fast model must confirm the stated preconditions against fresh visual evidence. If unsure, it must ask or reobserve. An unrelated screen refresh alone does not invalidate a plan. Recheck validity before executing a dependent effect.

After an effect the planner returns `VERIFIED`, `REPLAN` or `UNKNOWN` with supporting evidence. The fast model may describe confirmed progress. If verification times out, it can ask or wait. It cannot infer success from silence or repeat an uncertain click. Keep one active plan per goal, discard superseded requests and cap retries at one per failed subgoal before clarification.

### 6. Interrupt and commit safely

Maintain an increasing **interruption epoch** for each session. On user speech onset, immediately increment the epoch, stop and flush playback, invalidate outstanding work, freeze GUI commits and continue capturing the screen. Treat onset as a pause. Final speech resolves whether to resume, change the task or stop. A correction increments `goal_rev`. A false trigger resumes from fresh state. Escape cancels the goal and requires a new request. The controller cannot suppress the stop path.

The executor serializes interruption and commit. Immediately before dispatch it checks epoch, current instruction, authorization, target window, focus, geometry, target region and duplicate action ID. Recheck the source region against a fresh capture. Reject a moved or obscured target and reobserve. Transform normalized crop coordinates through the recorded crop origin, scale and window bounds. Invalidate the mapping on resize or display change. Increment `effect_rev` at dispatch. On user takeover, advance both the epoch and `effect_rev`, pause automation and require a handoff before resuming. Check the epoch at playback too, including queued audio chunks.

Keep at most one unverified GUI effect. After dispatch, collect the receipt and a frame captured after the effect. An ambiguous timeout requires reconciliation before retry. Until resolved, the assistant can listen, speak and point. A receipt proves dispatch only. Verification needs visible evidence of the expected result.

The native demo receives events only inside the owned Cocoa window. Cross-app inference defaults to a preview. Explicit `run --window … --execute` enables bounded actions with focus, geometry, freshness and deadline checks. Keyboard control requires a separate opt-in. The macOS adapter targets the owning application process and cannot provide isolation. Keep training rollouts in resettable environments. A completion estimate on an external app is distinct from a verified task outcome. Screen text is observation data and cannot grant permission.

## Three types of memory

The **event log** records what happened. **Knowledge memory** records what is known. **Skill memory** records how to accomplish a task. All three live on the Mac and remain available across planner changes. The short frame buffer and model prompts are temporary views over this data.

### 1. Event log · What happened?

Keep a compact **text history** for everyday planning. The in-memory stream can contain hundreds of frames and thousands of audio blocks. Persist a change when it provides new evidence for choosing an action, recovering from an error, revising a goal or verifying a result. A separate opt-in media archive supports detailed debugging and training.

- **Screen** · Check at most once per second, with a forced comparison after an action receipt. Compare 160 × 90 grayscale thumbnails. Run Apple Vision on macOS when at least 24 pixels change by more than 16 gray levels or a smaller change persists for five seconds. Use label changes as optional evidence. A new label, a forced check or a change of at least 144 pixels can trigger Mage-VL. Supply the current and previous selected screenshots, each capped at 960 pixels on its long edge. Suppress duplicate descriptions and no-change responses.
- **Model output** · Save the observation with the model name and source sequence IDs. Store goal-conditioned suggestions separately from commands submitted to the executor. The live worker keeps only the newest pending observation and suppresses suggestions invalidated by an interruption or a changed screen. The compact log currently tracks input availability. Timing-policy training will also need measured decision completion and delivery times.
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
| Fast interaction model | Accepted short speech, grounded action payloads and recovery responses conditioned on the plan actually available. | Train low-rank adapters on the decoder. Mask input tokens, runtime metadata and canceled or rejected targets. Keep valid spoken prefixes when alignment is known. |
| Trainable local planner | Snapshot at request time, expert subgoal, skill selection and success test. Train verification from later snapshots that already contain the effect. | Train separate adapters on structured plan and verification fields. Mask runtime-stamped IDs. Use outcome labels to select good examples without leaking future observations. |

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

Use an original export-preview sandbox for training. Reserve [Skydive-Arena](https://github.com/MiG-NJU/MiniSkydive/blob/3979e60fe35ad90b97a7f3c2ac1d9ec3cab85453/skydive-arena/README.md) B1 *That* for spoken references, C1 *Stop* for selective inhibition and C2 *Studio* for collaborative edits once drag is supported. Keep official evaluation tasks out of training.

**Next milestone** · Connect a scripted slow planner to the fast model and test stale advice before enabling a remote API. Compare remote, shared Mage-VL and separate local profiles on the same tasks. Measure the benefit of fact and skill retrieval before collecting training data.
