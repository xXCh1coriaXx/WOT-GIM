"""Classical texture filters. No inference runtime or model files needed."""
import numpy as np
from PIL import Image

from textures.scripts.dds_pipeline import _normalize_dxt5nm


def upscale_rgb_fast(rgb_im, scale=2, *, wrap=False, sharpen=True):
    im = rgb_im.convert("RGB")
    w, h = im.size
    if wrap:
        im = Image.fromarray(np.pad(np.asarray(im), ((4, 4), (4, 4), (0, 0)), mode="wrap"))
    im = im.resize((im.width * scale, im.height * scale), Image.Resampling.LANCZOS)
    if wrap:
        im = im.crop((4 * scale, 4 * scale, (w + 4) * scale, (h + 4) * scale))
    if not sharpen:
        return im

    # Process strips to bound the floating-point working set on 8K maps.
    src = np.pad(np.asarray(im), ((1, 1), (1, 1), (0, 0)), mode="wrap" if wrap else "edge")
    result = np.empty((im.height, im.width, 3), dtype=np.uint8)
    for y in range(0, im.height, 128):
        rows = src[y:y + 130].astype(np.float32)
        center = rows[1:-1, 1:-1]
        low, high, total = center.copy(), center.copy(), np.zeros_like(center)
        for dy in range(3):
            for dx in range(3):
                neighbor = rows[dy:dy + len(center), dx:dx + im.width]
                np.minimum(low, neighbor, out=low)
                np.maximum(high, neighbor, out=high)
                total += neighbor
        sharp = center + 0.35 * (center - total / 9)
        result[y:y + 128] = np.rint(sharp.clip(low, high))
    return Image.fromarray(result)


def upscale_dxt5nm_fast(rgba_im, target_size):
    red, green, _, alpha = rgba_im.convert("RGBA").split()
    return _normalize_dxt5nm(Image.merge("RGBA", (
        red.resize(target_size, Image.Resampling.NEAREST),
        green.resize(target_size, Image.Resampling.LANCZOS),
        Image.new("L", target_size),
        alpha.resize(target_size, Image.Resampling.LANCZOS),
    )))
