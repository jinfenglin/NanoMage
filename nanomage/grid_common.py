"""Shared layout, scoring loop and reporting for both native grid windows."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

from .latency import mage_trial
from .mage import MageVL
from .video import VideoStream

WIDTH, HEIGHT = 800, 588
BOARD = 448
INK, SUBTLE, MINT, AMBER = 0xF4F7FC, 0xADB7C9, 0x67F6B2, 0xFFB580


def cell_rect(index, size):
    row, col = divmod(index, size)
    pitch = (BOARD + 8) / size
    return ((28 + col * pitch, 84 + row * pitch), (pitch - 8, pitch - 8))


def ms(value):
    return "—" if value is None else f"{value:,.0f} ms"


def draw_grid(test, automatic, box, label):
    stats = test.summary()
    count = stats["scored"]
    box(0, 0, WIDTH, HEIGHT, 0, 0x101319)
    label("NanoMage", 28, 24, 23, INK, "bold")
    label("/    Click latency", 164, 28, 18, SUBTLE)
    status = (
        "Complete"
        if test.done
        else (f"Trial {len(test.rows)} of {test.trials}" if test.rows else "Warm-up")
    )
    label(status, 524, 29, 17)
    box(28, 64, 744, 3, 1, 0x303846)
    if count:
        box(28, 64, 744 * count / test.trials, 3, 1, 0xAE9AFB)

    for i in range(test.size**2):
        (x, y), (w, h) = cell_rect(i, test.size)
        active = i == test.target
        box(x, y, w, h, 9, MINT if active else 0x252C38)
        if active:
            for r, ink in ((0.19, 0x10322B), (0.145, MINT), (0.075, 0x10322B)):
                radius = r * w
                box(
                    x + w / 2 - radius,
                    y + h / 2 - radius,
                    2 * radius,
                    2 * radius,
                    radius,
                    ink,
                )

    box(500, 84, 272, BOARD, 14, 0x1A202A)
    label("Average latency", 524, 108, 15, SUBTLE)
    label(ms(stats["mean_ms"]), 522, 133, 31, INK, "semibold")
    last = test.rows[-1] if count else None
    result = (
        "—"
        if not last
        else (
            ms(last["elapsed_ms"])
            if last["outcome"] == "hit"
            else last["outcome"].replace("_", " ")
        )
    )
    for i, (title, value) in enumerate(
        (
            ("Median", ms(stats["p50_ms"])),
            ("P95", ms(stats["p95_ms"])),
            ("Hits", f'{stats["hits"]} / {count}'),
            ("Under 2 s", f'{stats["under_2s"]} / {count}'),
            ("Misses", stats["misses"]),
            ("Timeouts", stats["timeouts"]),
        )
    ):
        y = 196 + 39 * i
        label(title, 524, y, 15, SUBTLE)
        label(str(value), 646, y, 15)
    box(524, 438, 224, 1, 0, 0x363F4C)
    label("Last trial", 524, 454, 14, SUBTLE)
    failed = last and last["outcome"] != "hit"
    label(result, 524, 478, 19, AMBER if failed else INK)
    hint = (
        "Click the lit cell once per target."
        if test.rows
        else "Click the lit cell to begin. Warm-up is unscored."
    )
    if automatic:
        hint = "Mage-VL is playing. Click to interrupt."
    label(
        "Run complete. Results are in the terminal." if test.done else hint,
        28,
        551,
        14,
        SUBTLE,
    )
    label("Esc   Close", 678, 551, 14, SUBTLE)


def run_trials(args, test, timeline, view, draw, pump, window):
    with ExitStack() as stack:
        if args.mage:
            model = MageVL(args.device)
            worker = stack.enter_context(ThreadPoolExecutor(max_workers=1))
            stream = stack.enter_context(VideoStream(window, timeline))
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            output = stack.enter_context(args.output.open("x", encoding="utf-8"))
        try:
            while not test.done:
                view.click = None
                draw()
                test.present(timeline.elapsed())
                if args.mage:
                    window.click = None
                    mage_trial(test, window, timeline, model, worker, pump, stream)
                else:
                    while view.click is None and not test.expired(timeline.elapsed()):
                        pump(0.01)
                    when, cell = view.click or (timeline.elapsed(), None)
                    test.finish(when, cell)
                print(json.dumps(test.rows[-1]), file=sys.stderr, flush=True)
        finally:
            report = dict(
                agent="Mage-VL" if args.mage else "external",
                size=args.size,
                seed=test.seed,
                trials=test.trials,
                timeout_s=args.timeout,
                complete=test.done,
                summary=test.summary(),
                rows=test.rows,
            )
            if args.output:
                json.dump(report, output, indent=2)
                output.write("\n")
                output.flush()
            print(json.dumps({k: v for k, v in report.items() if k != "rows"}), flush=True)
        if not args.mage:
            draw()
            try:
                while True:
                    view.click = None
                    pump(0.1)
            except KeyboardInterrupt:
                pass  # The completed results have already been printed and saved.
