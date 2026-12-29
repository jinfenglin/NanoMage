"""Decode NanoMage video payloads with Microsoft's original timestamp-aware processor."""

import base64
import io
import json
import math
from copy import copy

from PIL import Image
from sglang.srt.managers.req_types import MultimodalDataItem, MultimodalProcessorOutput
from sglang.srt.multimodal.modality import Modality
from sglang.srt.multimodal.processors.base_processor import BaseMultimodalProcessor

from .model import MageVLForConditionalGeneration


class _TimedProcessor:
    def __init__(self, processor, timestamps):
        self.processor = processor
        self.timestamps = timestamps

    def __getattr__(self, key):
        return getattr(self.processor, key)

    def __call__(self, **kwargs):
        batch = self.processor(**kwargs)
        if len(batch["frame_timestamps"][0]) != len(self.timestamps):
            raise ValueError("Unexpected video sampling")
        batch["frame_timestamps"] = [self.timestamps]
        return batch


class MageVideoProcessor(BaseMultimodalProcessor):
    models = [MageVLForConditionalGeneration]
    prefer_tokenized_input = False

    def __init__(self, hf_config, server_args, processor, *args, **kwargs):
        super().__init__(hf_config, server_args, processor, *args, **kwargs)
        self.mage = processor
        self.placeholder = hf_config.image_token_id

    async def process_mm_data_async(self, input_text, request_obj, **kwargs):
        videos = request_obj.video_data
        if not videos:
            return None
        if len(videos) != 1 or not isinstance(input_text, str):
            raise ValueError("Expected one timestamped video and one text prompt")
        video = json.loads(videos[0])
        times = video["timestamps"]
        if not (
            len(video["frames"]) == len(times) >= 2
            and all(math.isfinite(t) for t in times)
            and all(a < b for a, b in zip(times, times[1:]))
        ):
            raise ValueError("Inconsistent frame timestamps")
        frames = []
        for data in video["frames"]:
            with Image.open(
                io.BytesIO(base64.b64decode(data, validate=True)), formats=["PNG"]
            ) as im:
                frames.append(im.convert("RGB"))
        proc = copy(self.mage)
        proc.video_processor = _TimedProcessor(proc.video_processor, times)
        messages = [
            {"role": "user", "content": [{"type": "video"}, {"type": "text", "text": input_text}]}
        ]
        chat = proc.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        batch = proc(text=[chat], videos=[frames], return_tensors="pt", padding=True)
        ids = batch["input_ids"][0].tolist()
        spans = []
        for i, token in enumerate(ids):
            if token == self.placeholder:
                if spans and spans[-1][1] == i - 1:
                    spans[-1] = (spans[-1][0], i)
                else:
                    spans.append((i, i))
        if len(spans) != len(frames):
            raise ValueError("Inconsistent Mage video token spans")
        item = MultimodalDataItem(
            modality=Modality.IMAGE,
            feature=batch["pixel_values"],
            offsets=spans,
            model_specific_data={
                "patch_positions": batch["patch_positions"],
                "image_grid_thw": batch["image_grid_thw"],
                "frame_timestamps": times,
            },
        )
        item.set_pad_value()
        return MultimodalProcessorOutput(
            mm_items=[item], input_ids=ids, im_token_id=self.placeholder
        )
