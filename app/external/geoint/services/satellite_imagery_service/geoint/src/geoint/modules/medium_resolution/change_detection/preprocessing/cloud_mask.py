"""
Cloud/haze segmentation for change-detection inputs.

Wraps the standalone hybrid RGB+HSV ResNet34-UNet checkpoint
(weights/cloud/best_model.pt, trained separately from the change-detection
zoo in models/) so serve/app.py can classify each of the pre/post images
*before* running change detection: pixels the model calls "cloud" are
unreliable for change detection (a cloud can either hide a real change or
get misread as one), so they're excluded from the change mask and reported
separately in the GeoJSON's metadata.cloud block (see postprocess.py's
_structured_metadata()).

Kept as a standalone module (not folded into models/__init__.py's registry)
because this model's calling convention is different from every change model
there -- one 5-channel image in, not two 3-channel images -- and it isn't a
"change detector" itself.
"""

import logging
import os

import cv2
import numpy as np
import torch

logger = logging.getLogger(__name__)

CLOUD_IMG_SIZE = 256
_CLOUD_OVERLAP = 16

# Must match the training script's normalization exactly (mean/std per
# channel group): RGB channels use ImageNet stats, the two physical-feature
# channels (HSV saturation + value/brightness) use a plain [-1, 1] rescale.
_MEAN_RGB = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_STD_RGB = np.array([0.229, 0.224, 0.225], dtype=np.float32)
_MEAN_SB = np.array([0.5, 0.5], dtype=np.float32)
_STD_SB = np.array([0.5, 0.5], dtype=np.float32)


def build_cloud_model():
    """Builds the 5-channel (R, G, B, Saturation, Brightness) ResNet34-UNet
    cloud segmentation model. encoder_weights=None because build_cloud_model()
    is always followed by load_cloud_checkpoint(), which overwrites every
    weight (including the backbone) anyway -- matching
    inference/model_loader.py's build_model() for the same reason."""
    import segmentation_models_pytorch as smp

    return smp.Unet(
        encoder_name='resnet34',
        encoder_weights=None,
        in_channels=5,
        classes=1,
        activation=None,
    )


def load_cloud_checkpoint(model, checkpoint_path: str, device: torch.device):
    """Loads a checkpoint saved as {'model_state_dict': ..., 'val_iou': ...,
    'epoch': ..., 'optimizer_state_dict': ...} (this model's own training
    format) or a bare state_dict."""
    if not os.path.isfile(checkpoint_path):
        raise FileNotFoundError(f'Cloud checkpoint not found: {checkpoint_path}')

    ckpt = torch.load(checkpoint_path, map_location=device)
    if isinstance(ckpt, dict) and 'model_state_dict' in ckpt:
        model.load_state_dict(ckpt['model_state_dict'])
        # optimizer_state_dict is large (one entry per trainable tensor) and
        # never used at inference time -- drop it rather than hold it in the
        # server's long-lived model registry for no reason.
        meta = {k: v for k, v in ckpt.items() if k not in ('model_state_dict', 'optimizer_state_dict')}
    else:
        model.load_state_dict(ckpt)
        meta = {}

    model.to(device)
    model.eval()
    return model, meta


def _hybrid_tensor(image_rgb_256: np.ndarray) -> torch.Tensor:
    """image_rgb_256: 256x256x3 uint8 RGB. Returns a (1, 5, 256, 256) float
    tensor: normalized RGB + normalized HSV saturation/brightness, channel
    order [R, G, B, Sat, Bright] -- exactly what the checkpoint was trained
    on."""
    hsv = cv2.cvtColor(image_rgb_256, cv2.COLOR_RGB2HSV)
    sat = hsv[:, :, 1].astype(np.float32) / 255.0
    bright = hsv[:, :, 2].astype(np.float32) / 255.0

    img_norm = image_rgb_256.astype(np.float32) / 255.0
    img_norm = (img_norm - _MEAN_RGB) / _STD_RGB

    sb_norm = np.dstack([sat, bright])
    sb_norm = (sb_norm - _MEAN_SB) / _STD_SB

    hybrid = np.concatenate([img_norm, sb_norm], axis=-1)
    return torch.from_numpy(hybrid).permute(2, 0, 1).float().unsqueeze(0)


def _window_starts(length: int, window: int, stride: int) -> list[int]:
    """Return complete, deterministic sliding-window origins for one axis."""
    if length <= window:
        return [0]
    starts = list(range(0, length - window + 1, stride))
    last = length - window
    if starts[-1] != last:
        starts.append(last)
    return starts


def predict_cloud_mask(model, device: torch.device, image_rgb: np.ndarray, threshold: float = 0.5) -> dict:
    """Predict clouds at native image resolution using overlapping 256 px tiles.

    The previous implementation resized a complete mosaic to 256x256. That
    erased small clouds and made the result depend on the overall mosaic size.
    The checkpoint is trained on 256 px patches, so keep that input size but
    stitch overlapping predictions back onto the original pixel grid. This
    preserves the source PGW alignment and works for both a single tile and a
    multi-tile mosaic without inventing a second georeference.
    """
    rgb = np.asarray(image_rgb)
    if rgb.ndim != 3 or rgb.shape[2] < 3:
        raise ValueError(f"Cloud input must be HxWx3 RGB, got {rgb.shape}")
    rgb = np.ascontiguousarray(rgb[..., :3].astype(np.uint8, copy=False))
    orig_h, orig_w = rgb.shape[:2]
    if orig_h == 0 or orig_w == 0:
        return {'mask': np.zeros((orig_h, orig_w), dtype=np.uint8),
                'prob': np.zeros((orig_h, orig_w), dtype=np.float32),
                'cloud_pixels': 0, 'total_pixels': 0, 'cloud_pct': 0.0,
                'window_size': CLOUD_IMG_SIZE, 'stride': CLOUD_IMG_SIZE - _CLOUD_OVERLAP,
                'patch_count': 0}

    stride = max(1, CLOUD_IMG_SIZE - _CLOUD_OVERLAP)
    padded_h = max(orig_h, CLOUD_IMG_SIZE)
    padded_w = max(orig_w, CLOUD_IMG_SIZE)
    pad_bottom = padded_h - orig_h
    pad_right = padded_w - orig_w
    if pad_bottom or pad_right:
        # Reflecting is less likely than zero padding to be classified as an
        # artificial dark cloud at the image boundary. A one-pixel dimension
        # cannot be reflected, so use edge padding for that rare case.
        border = cv2.BORDER_REFLECT_101 if orig_h > 1 and orig_w > 1 else cv2.BORDER_REPLICATE
        padded = cv2.copyMakeBorder(rgb, 0, pad_bottom, 0, pad_right, border)
    else:
        padded = rgb

    ys = _window_starts(padded.shape[0], CLOUD_IMG_SIZE, stride)
    xs = _window_starts(padded.shape[1], CLOUD_IMG_SIZE, stride)
    patches = [padded[y:y + CLOUD_IMG_SIZE, x:x + CLOUD_IMG_SIZE] for y in ys for x in xs]
    probability = np.zeros((padded.shape[0], padded.shape[1]), dtype=np.float32)
    weights = np.zeros_like(probability)
    batch_size = int(os.environ.get(
        'GEOINT_CD_CLOUD_BATCH_SIZE', '16' if device.type == 'cuda' else '4'
    ))
    batch_size = max(1, batch_size)
    with torch.inference_mode():
        for offset in range(0, len(patches), batch_size):
            batch = torch.cat([_hybrid_tensor(patch) for patch in patches[offset:offset + batch_size]], dim=0)
            logits = model(batch.to(device))
            if isinstance(logits, (tuple, list)):
                logits = logits[0]
            patch_prob = torch.sigmoid(logits).detach().float().cpu().numpy()
            if patch_prob.ndim == 4:
                patch_prob = patch_prob[:, 0]
            for local_index, patch_probability in enumerate(patch_prob):
                index = offset + local_index
                y = ys[index // len(xs)]
                x = xs[index % len(xs)]
                probability[y:y + CLOUD_IMG_SIZE, x:x + CLOUD_IMG_SIZE] += patch_probability
                weights[y:y + CLOUD_IMG_SIZE, x:x + CLOUD_IMG_SIZE] += 1.0

    prob_full = np.divide(
        probability[:orig_h, :orig_w],
        weights[:orig_h, :orig_w],
        out=np.zeros((orig_h, orig_w), dtype=np.float32),
        where=weights[:orig_h, :orig_w] > 0,
    )
    mask = (prob_full >= threshold).astype(np.uint8) * 255

    cloud_pixels = int(np.count_nonzero(mask))
    total_pixels = orig_w * orig_h
    return {
        'mask': mask,
        'prob': prob_full,
        'cloud_pixels': cloud_pixels,
        'total_pixels': total_pixels,
        'cloud_pct': round(100.0 * cloud_pixels / total_pixels, 2) if total_pixels else 0.0,
        'window_size': CLOUD_IMG_SIZE,
        'stride': stride,
        'patch_count': len(patches),
    }


def classify_cloud_scenario(before_pct: float, after_pct: float, negligible_pct: float) -> str:
    """Which of the 3 scenarios this pre/post pair falls into, per
    negligible_pct (cloud cover at or below this is treated as noise, not a
    real cloud):
      'clear'       -- neither image has meaningful cloud cover
      'one_cloudy'  -- exactly one of the two images does
      'both_cloudy' -- both do
    """
    before_cloudy = before_pct > negligible_pct
    after_cloudy = after_pct > negligible_pct
    if not before_cloudy and not after_cloudy:
        return 'clear'
    if before_cloudy and after_cloudy:
        return 'both_cloudy'
    return 'one_cloudy'


def classify_data_quality(scenario: str, worst_pct: float, severe_pct: float) -> str:
    """A single overall label for how much to trust this run's change
    result, driven off the scenario and the worse of the two images' cloud
    cover:
      'good'    -- clear scenario, nothing excluded
      'partial' -- one or both images have some cloud, but below severe_pct
      'poor'    -- the worse image is at/above severe_pct cloud cover -- a
                   large share of the change result may be unreliable
    """
    if worst_pct >= severe_pct:
        return 'poor'
    if scenario != 'clear':
        return 'partial'
    return 'good'
