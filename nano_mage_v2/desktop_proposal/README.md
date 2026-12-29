# NanoMage desktop agent · UX proposal

**Recommendation**\
Give the desktop agent its own workspace. Use it to start a session, test a command and diagnose a problem. When the user returns to the target app, collapse NanoMage into a small floating controller. Both views share one task and one stop control.

[Open the interactive study](index.html) · [Workspace screenshot](workspace.jpg) · [Compact screenshot](compact.jpg)

This prototype runs a fixed example in the browser. The screen, microphone, model outputs, timings and actions are simulated. It does not request permissions, send commands to the Mac or contact the agent service. The bottom strip is for reviewing this proposal. The production app would omit it.

## Try the design

1. Click **Play demo**. Watch the address field, the current step and the queued Return key. The check mark appears after the visible result is verified.
2. Click **Compact view**. Try **Pause**, **Resume**, or the conversation button. Press `/` to open chat. Click the NanoMage mark to expand the workspace.
3. Choose **Clarification**. Pick a tab or type a reply. The answer belongs to this task.
4. Choose **Missed voice**. Review what was heard and use **Edit transcript** to send it as text. The mic button plays a simulated command.
5. Choose **Timeout**. Check which stage failed and whether any input was sent. **Retry capture** demonstrates recovery before the first action. Open **Activity** to filter events by source.

## Conversation

Under the screen, type **What are you doing?** or **Why are you waiting?** during the address check. The simulated reply appears in the thread while the task keeps its place. Press Enter to send or Shift + Enter for a new line. A mic icon identifies a spoken instruction.

Use **Expand chat** to read a longer exchange alongside the action queue. **Show screen** restores the preview. Workspace and Compact view share the same messages and unsent draft. Opening Activity keeps both intact. Choosing a different demo scenario or reloading the page resets the thread.

The prototype uses scripted replies. Only the example task, clarifications and task controls change the simulated desktop.

## Everyday use

| Moment | What the user sees | What happens |
| --- | --- | --- |
| First run | Target display, Preview or Live control, voice choice, selected microphone | Start in Preview with the main display selected and mic off. Check permissions and fresh video before enabling Live control. |
| Giving a task | A conversation with typed and spoken messages, plus the accepted instruction on the task card | A new goal supersedes pending work. Questions leave the current goal intact. During a clarification, the same field is labeled as an answer. |
| Working in another app | Compact controller with target, current step, keyboard, microphone, pause and stop | Keep the target focused. The user can expand for the full queue. Never let a progress update steal focus. |
| Checking a result | Last sent action, visual evidence and proposed next input | Show “Sent” until a later frame verifies the outcome. Revisions replace only pending steps. |
| Taking over | Pause, Stop task, Escape and End session | Pause holds pending work. Resume reacquires the target and rechecks the screen. Stop clears unsent work. End session also releases capture and microphone. |

### Two display arrangements

- **One display** — Use the compact controller after handoff. A native panel should stay out of the agent's capture and input targets. If the controller overlaps a proposed click, move it or block the click. A quick text field temporarily takes focus. Restore and verify the original recipient before sending desktop input.
- **Two displays** — Keep the workspace on the other display. Show the selected target with the agent pointer, next action and verification side by side. Let users hide the preview while retaining session status.

## What to show when something goes wrong

| Situation | Feedback | Safe recovery |
| --- | --- | --- |
| No microphone signal | Selected device and a flat level meter | Check input source or use text. |
| Speech ignored | Last transcript, rejection reason and whether a task was interrupted | Edit the transcript, hold to talk or retry. No automatic execution. |
| Missing detail | One focused question, choices and a reply box | Preserve the goal and hold the queue. |
| Screen capture stalled | Age of the last frame, model status, inputs sent | Reconnect the stream. Retry explicitly if no input was sent. |
| Keyboard focus changed | Intended app and the blocked operation | Return to the intended window and verify it again. |
| Action sent, outcome unclear | The exact input already sent and the last visible evidence | Recheck the screen or ask the user. Never replay the input automatically. |

**Diagnostics** keeps capture rate, total frames, model latency and input device details one click away. The workspace shows how recently the screen updated. Activity is a time-ordered list of significant events. Keep raw media and rejected speech out of persistent history.

## Implementation path after review

1. Add a separate workspace to the local v2 app. Share the existing session, capture, actions and verification events with the chat client. Keep regular chat available for model testing.
2. Build the task view from the actual proposal, input receipt and visual check. The example shows four steps accumulated over time. A plan may grow or change. Show a completion count for known steps only. Add stage-specific timers, explicit delivery state and an end-of-session summary.
3. Add a macOS menu-bar controller to test global shortcuts, safe focus handoff and capture exclusion. The prototype's Pause and keyboard behavior illustrate the intended interaction. These need integration with the queue and native focus manager before real execution.
4. Validate on one and two displays. Test a missed wake word, a task interrupted after typing, a timeout before action, and an ambiguous result after action. Confirm that the user can identify what happened and stop further input without bringing the workspace forward.

**Review decision**\
I recommend keeping the workspace visible on a second display and switching to compact controls by default on a single display. The current study lets you compare both manually.
