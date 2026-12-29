"""WSL SGLang engine for the Windows grid. No network listener for model requests."""

import json
import os
from pathlib import Path
import sys
import traceback


MODEL = Path(__file__).resolve().parents[1] / ".runtime" / "Mage-VL"


def register_config():
    # The Mage processor calls AutoTokenizer without forwarding trust_remote_code.
    # Spawned SGLang processes need their own local AutoConfig registration.
    from transformers import AutoConfig

    config = AutoConfig.from_pretrained(MODEL, trust_remote_code=True, local_files_only=True)
    AutoConfig.register(config.model_type, type(config), exist_ok=True)


def load_engine():
    os.environ.update(
        HF_HUB_OFFLINE="1",
        TOKENIZERS_PARALLELISM="false",
        SGLANG_EXTERNAL_MODEL_PACKAGE="inference.mage",
        SGLANG_EXTERNAL_MM_MODEL_ARCH="MageVLForConditionalGeneration",
        SGLANG_EXTERNAL_MM_PROCESSOR_PACKAGE="inference.mage",
    )
    from sglang import Engine

    register_config()
    # One grid decision at a time. Bound KV allocation and capture only batch
    # size one to leave room for the vision tower on a 12 GB desktop GPU.
    return Engine(
        model_path=str(MODEL),
        trust_remote_code=True,
        device="cuda",
        attention_backend="triton",
        sampling_backend="pytorch",
        grammar_backend="llguidance",
        context_length=3072,
        max_total_tokens=3072,
        max_running_requests=1,
        mem_fraction_static=0.96,
        chunked_prefill_size=-1,
        mm_processor_worker_num=1,
        disable_prefill_cuda_graph=True,
        cuda_graph_bs_decode=[1],
        log_level="error",
    )


def generate(engine, item):
    # The same local Mage processor and regex grammar are used by the Mac server.
    grammar = item["grammar"]
    sampling = {"temperature": 0, "max_new_tokens": 0 if grammar is None else 320}
    if grammar is not None:
        sampling["regex"] = grammar
    video = json.dumps(dict(frames=item["frames"], timestamps=item["times"]))
    result = engine.generate(
        prompt=item["prompt"], video_data=[video], sampling_params=sampling
    )
    meta = result["meta_info"]
    if meta["finish_reason"]["type"] not in ("stop", "length"):
        raise RuntimeError("SGLang generation interrupted")
    if grammar is None and (meta["completion_tokens"] or result["text"]):
        raise RuntimeError("Unexpected output from a prefill-only request")
    return dict(text=result["text"].strip(), cached_tokens=meta["cached_tokens"])


def main():
    # Keep native and subprocess logging out of the line-delimited protocol.
    output = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="ascii")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    engine = load_engine()
    try:
        print(json.dumps({"ready": True}), file=output, flush=True)
        for line in sys.stdin.buffer:
            try:
                response = generate(engine, json.loads(line))
            except Exception as exc:
                traceback.print_exc()
                response = {"error": f"SGLang generation failed ({type(exc).__name__})."}
            print(json.dumps(response), file=output, flush=True)
    finally:
        engine.shutdown()


if __name__ == "__main__":
    main()
elif __name__ == "__mp_main__":
    register_config()
