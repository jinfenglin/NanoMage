"""Mage vision tower and SGLang's native Qwen3 decoder for a single device."""

import torch
from transformers.dynamic_module_utils import get_class_from_dynamic_module
from sglang.srt.managers.mm_utils import general_mm_embed_routine, pad_mm_tokens
from sglang.srt.models.qwen3 import Qwen3ForCausalLM


class MageVLForConditionalGeneration(Qwen3ForCausalLM):
    def __init__(self, config, quant_config=None, prefix=""):
        super().__init__(config.text_config, quant_config=quant_config, prefix=prefix)
        vision = get_class_from_dynamic_module(
            "modeling_mage_vl.MageVLVisionPretrainedModel",
            config.name_or_path,
            local_files_only=True,
        )
        self.visual = vision._from_config(config.vision_config, attn_implementation="sdpa")

    def load_weights(self, weights):
        # The decoder packs attention and MLP projections. The checkpoint's
        # vision projections already match the original tower's layout.
        vision = dict(self.visual.named_parameters())

        def decoder_weights():
            for name, weight in weights:
                if name.startswith("model.visual."):
                    vision.pop(name.removeprefix("model.visual.")).data.copy_(weight)
                else:
                    yield name.replace("model.language_model.", "model.", 1), weight

        super().load_weights(decoder_weights())
        if vision:
            raise ValueError("Incomplete Mage-VL vision weights")

    def pad_input_ids(self, input_ids, mm_inputs):
        return pad_mm_tokens(input_ids, mm_inputs)

    def get_image_feature(self, items):
        # Mage's native video path uses image-token spans but temporal patch
        # positions. Keep each clip intact across the vision transformer.
        weight = self.visual.embeddings.patch_embedding.weight
        features = []
        for item in items:
            encoded = self.visual(
                item.feature.to(weight),
                grid_thw=item.image_grid_thw.to(weight.device),
                patch_positions=item.patch_positions.to(weight.device),
            ).last_hidden_state
            features.append(encoded.reshape(-1, encoded.shape[-1]))
        return torch.cat(features, dim=0)

    @torch.no_grad()
    def forward(self, input_ids, positions, forward_batch, **kwargs):
        hidden = general_mm_embed_routine(
            input_ids=input_ids,
            forward_batch=forward_batch,
            language_model=self.model,
            multimodal_model=self,
            positions=positions,
        )
        return self.logits_processor(input_ids, hidden, self.lm_head, forward_batch)


EntryClass = MageVLForConditionalGeneration
