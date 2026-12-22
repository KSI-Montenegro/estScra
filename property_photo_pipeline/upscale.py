"""Upscaling for photos that a portal only serves below GRADEN's minimum size.

Patuljak serves photos at most 500 px tall (its 740xAuto copies), so portrait photos arrive about 230-375 px wide and
fail the 320 px minimum; some Oglasi ads only have 640x480 or 300x180 photos. Such photos are upscaled with
Real-ESRGAN's compact general model (realesr-general-x4v3, BSD-3-Clause, about 1.2M parameters: light enough for the
laptop CPU, ~1-3 s a photo), and the feed releases the upscaled copy.

Upscaling never changes what a photo shows: it runs only on a file that already passed every watermark and quality
check except size, and the upscaled copy is tied to that file by its sha256 (a new source or a new clean makes the
copy stale, and the smaller file is released, or held, again).
"""
import io
import json
import math
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from pipeline import sha

POLICY = 'realesr-general-x4v3-v1'
CONFIG = Path(__file__).resolve().parent / 'upscale_model.json'
# A photo needing more than this is a thumbnail: blowing it up would show mush, so it stays held.
MAX_FACTOR = 2.5


def factor_needed(width, height, min_long, min_short):
    return max(1., min_long / max(width, height), min_short / min(width, height))


def target_size(width, height, min_long, min_short):
    """2x when that is enough, otherwise just enough to reach both minimums. None when the photo is too small."""
    need = factor_needed(width, height, min_long, min_short)
    if need > MAX_FACTOR:
        return None
    factor = 2. if need <= 2 else need
    return math.ceil(width * factor), math.ceil(height * factor)


def network(num_feat=64, num_conv=32, upscale=4):
    """Real-ESRGAN's SRVGGNetCompact (BSD-3-Clause), with the layer names of the published weights."""
    import torch
    from torch import nn
    from torch.nn import functional as F

    class SRVGGNetCompact(nn.Module):
        def __init__(self):
            super().__init__()
            self.upscale = upscale
            layers = [nn.Conv2d(3, num_feat, 3, 1, 1), nn.PReLU(num_parameters=num_feat)]
            for _ in range(num_conv):
                layers += [nn.Conv2d(num_feat, num_feat, 3, 1, 1), nn.PReLU(num_parameters=num_feat)]
            layers.append(nn.Conv2d(num_feat, 3 * upscale * upscale, 3, 1, 1))
            self.body = nn.ModuleList(layers)
            self.upsampler = nn.PixelShuffle(upscale)

        def forward(self, x):
            out = x
            for layer in self.body:
                out = layer(out)
            return self.upsampler(out) + F.interpolate(x, scale_factor=self.upscale, mode='nearest')

    return SRVGGNetCompact()


class Upscaler:
    def __init__(self, model_path=None, config_path=CONFIG):
        import torch
        config = json.loads(Path(config_path).read_text())
        path = Path(model_path) if model_path else Path(config_path).parent / config['file']
        data = path.read_bytes()
        if sha(data) != config['sha256']:
            raise ValueError('Upscaler model checksum mismatch')
        weights = torch.load(io.BytesIO(data), map_location='cpu', weights_only=True)
        self.model = network()
        self.model.load_state_dict(weights.get('params', weights))
        self.model.eval()
        self.model_sha256 = config['sha256']

    def run(self, rgb):
        """4x upscale of an RGB uint8 array."""
        import torch
        tensor = torch.from_numpy(np.array(rgb, dtype=np.uint8)).permute(2, 0, 1).float().div(255).unsqueeze(0)
        with torch.inference_mode():
            out = self.model(tensor).clamp(0, 1)
        return (out[0].permute(1, 2, 0).numpy() * 255).round().astype(np.uint8)

    def upscale(self, data, min_long, min_short):
        """PNG bytes of the photo at target_size, and a record of what was done; (None, reason) when not possible."""
        with Image.open(io.BytesIO(data)) as image:
            image = ImageOps.exif_transpose(image).convert('RGB')
            width, height = image.size
            rgb = np.asarray(image)
        size = target_size(width, height, min_long, min_short)
        if size is None:
            return None, {'reason': 'too_small_to_upscale', 'factor_needed': round(factor_needed(width, height, min_long, min_short), 3)}
        result = Image.fromarray(self.run(rgb)).resize(size, Image.Resampling.LANCZOS)
        out = io.BytesIO()
        result.save(out, format='PNG')
        return out.getvalue(), {'policy': POLICY, 'model_sha256': self.model_sha256, 'input_sha256': sha(data),
                                'input_dimensions': [width, height], 'output_dimensions': list(size),
                                'factor': round(size[0] / width, 3)}


@lru_cache(maxsize=1)
def default_upscaler():
    """The installed upscaler, or None when its model file is missing or does not match the pinned checksum."""
    try:
        return Upscaler()
    except (OSError, ValueError, KeyError, RuntimeError):
        return None
