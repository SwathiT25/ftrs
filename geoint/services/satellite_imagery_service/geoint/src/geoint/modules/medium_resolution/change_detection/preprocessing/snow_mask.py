"""
Snow segmentation for change-detection inputs (the second "preprocess" model, next to cloud_mask.py).

The checkpoint is the ED-CNN snow segmenter (ResNet50 encoder + ASPP + FPN-style decoder, 2-class softmax) that was trained in Keras
(``best_edcnn_snow_4444.weights.h5``). This service is PyTorch-only, so the network is re-implemented here layer for layer and the
Keras weights are converted ONCE into ``weights/snow/best_model.pt`` (see ``tools/convert_snow_weights.py``, which also checks the port
against the Keras model). Nothing in this module needs TensorFlow.

Like the cloud model it is a *preprocess* step, not a change detector: pixels it calls snow (and pixels the cloud model calls cloud) are
unreliable for change detection (snow cover appearing or melting is a seasonal change, not a built-up change), so they are excluded from
the change mask and reported on their own layers.

Calling convention (same as cloud_mask.predict_cloud_mask): one RGB image in, one mask out, found on overlapping 256 px windows that are
stitched back onto the original pixel grid, so the result keeps the source world file's alignment.
"""

import logging
import os

import cv2
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from geoint.modules.medium_resolution.change_detection.preprocessing.cloud_mask import _window_starts

logger = logging.getLogger(__name__)

SNOW_IMG_SIZE = 256
_SNOW_OVERLAP = 16

# keras.applications.resnet50.preprocess_input ("caffe" mode): RGB -> BGR, then subtract the ImageNet channel means (no scaling).
_CAFFE_MEAN_BGR = np.array([103.939, 116.779, 123.68], dtype=np.float32)

_BACKBONE_BN_EPS = 1.001e-5      # keras.applications.ResNet50
_HEAD_BN_EPS = 1e-3              # keras BatchNormalization default (the decoder's own layers)


class _ConvBnElu(nn.Module):
    """Conv (no bias) -> BatchNorm -> ELU, the decoder's building block."""

    def __init__(self, cin: int, cout: int, kernel: int = 1, dilation: int = 1):
        super().__init__()
        self.conv = nn.Conv2d(cin, cout, kernel, padding=dilation * (kernel // 2), dilation=dilation, bias=False)
        self.bn = nn.BatchNorm2d(cout, eps=_HEAD_BN_EPS)

    def forward(self, x):
        return F.elu(self.bn(self.conv(x)))


def _up(x, scale):
    return F.interpolate(x, scale_factor=scale, mode='bilinear', align_corners=False)


class SnowEDCNN(nn.Module):
    """ED-CNN snow segmenter. Input: (N, 3, H, W) caffe-preprocessed (BGR, mean-subtracted) float, H = W = 256. Output: (N, 2, H, W) logits
    (channel 0 = background, 1 = snow). Layer names of the ResNet50 part are the Keras ones, which is what the weight converter writes."""

    def __init__(self):
        super().__init__()
        self.conv1_conv = nn.Conv2d(3, 64, 7, stride=2, padding=3)
        self.conv1_bn = nn.BatchNorm2d(64, eps=_BACKBONE_BN_EPS)
        self.pool = nn.MaxPool2d(3, stride=2, padding=1)
        self.stages = (3, 4, 6, 3)
        cin = 64
        self.blocks = nn.ModuleDict()
        for si, (blocks, width) in enumerate(zip(self.stages, (64, 128, 256, 512)), start=2):
            for b in range(1, blocks + 1):
                stride = 2 if (b == 1 and si > 2) else 1
                self.blocks[f'conv{si}_block{b}'] = _Bottleneck(cin if b == 1 else width * 4, width, stride, shortcut=(b == 1))
            cin = width * 4
        self.c5 = _ConvBnElu(2048, 256, 1)
        self.c4 = _ConvBnElu(1024, 256, 1)
        self.c3 = _ConvBnElu(512, 256, 1)
        self.c1 = _ConvBnElu(256, 256, 1)
        self.aspp_1x1 = _ConvBnElu(1024, 256, 1)
        self.aspp_r6 = _ConvBnElu(1024, 256, 3, 6)
        self.aspp_r12 = _ConvBnElu(1024, 256, 3, 12)
        self.aspp_r18 = _ConvBnElu(1024, 256, 3, 18)
        self.aspp_gap_dense = nn.Linear(1024, 256)
        self.aspp_gap_bn = nn.BatchNorm1d(256, eps=_HEAD_BN_EPS)
        self.aspp_project = _ConvBnElu(1280, 256, 1)
        self.head = _ConvBnElu(512, 256, 3)
        self.classifier = nn.Conv2d(256, 2, 3, padding=1)

    def forward(self, x):
        x = self.pool(F.relu(self.conv1_bn(self.conv1_conv(x))))
        feats = {}
        for si in range(2, 6):
            for b in range(1, self.stages[si - 2] + 1):
                x = self.blocks[f'conv{si}_block{b}'](x)
            feats[si] = x
        stage1, stage3, stage4, stage5 = feats[2], feats[3], feats[4], feats[5]

        d = _up(self.c5(stage5), 2) + self.c4(stage4)
        d = _up(d, 2) + self.c3(stage3)
        d = _up(d, 2) + self.c1(stage1)

        gap = F.elu(self.aspp_gap_bn(self.aspp_gap_dense(stage4.mean(dim=(2, 3)))))
        gap = gap[:, :, None, None].expand(-1, -1, stage4.shape[2], stage4.shape[3])
        aspp = torch.cat([self.aspp_1x1(stage4), self.aspp_r6(stage4), self.aspp_r12(stage4), self.aspp_r18(stage4), gap], dim=1)
        aspp = _up(self.aspp_project(aspp), 4)

        out = self.classifier(F.dropout(self.head(torch.cat([d, aspp], dim=1)), 0.1, training=self.training))
        return _up(out, 4)


class _Bottleneck(nn.Module):
    """Keras ResNet50 (v1) bottleneck: the stride sits on the first 1x1 conv, and the first block of a stage has a projection shortcut."""

    def __init__(self, cin: int, width: int, stride: int, shortcut: bool):
        super().__init__()
        cout = width * 4
        self.c0 = nn.Conv2d(cin, cout, 1, stride=stride) if shortcut else None
        self.b0 = nn.BatchNorm2d(cout, eps=_BACKBONE_BN_EPS) if shortcut else None
        self.c1 = nn.Conv2d(cin, width, 1, stride=stride)
        self.b1 = nn.BatchNorm2d(width, eps=_BACKBONE_BN_EPS)
        self.c2 = nn.Conv2d(width, width, 3, padding=1)
        self.b2 = nn.BatchNorm2d(width, eps=_BACKBONE_BN_EPS)
        self.c3 = nn.Conv2d(width, cout, 1)
        self.b3 = nn.BatchNorm2d(cout, eps=_BACKBONE_BN_EPS)

    def forward(self, x):
        y = F.relu(self.b1(self.c1(x)))
        y = F.relu(self.b2(self.c2(y)))
        y = self.b3(self.c3(y))
        return F.relu(y + (self.b0(self.c0(x)) if self.c0 is not None else x))


def build_snow_model() -> SnowEDCNN:
    return SnowEDCNN()


def load_snow_checkpoint(model: SnowEDCNN, checkpoint_path: str, device: torch.device):
    """Loads ``weights/snow/best_model.pt`` ({'model_state_dict': ..., plus provenance fields}) or a bare state_dict."""
    if not os.path.isfile(checkpoint_path):
        raise FileNotFoundError(f'Snow checkpoint not found: {checkpoint_path}')
    ckpt = torch.load(checkpoint_path, map_location=device)
    if isinstance(ckpt, dict) and 'model_state_dict' in ckpt:
        model.load_state_dict(ckpt['model_state_dict'])
        meta = {k: v for k, v in ckpt.items() if k != 'model_state_dict'}
    else:
        model.load_state_dict(ckpt)
        meta = {}
    model.to(device)
    model.eval()
    return model, meta


def _snow_tensor(patch_rgb: np.ndarray) -> torch.Tensor:
    """256x256x3 uint8 RGB -> (1, 3, 256, 256) float, preprocessed exactly like keras' resnet50.preprocess_input."""
    bgr = patch_rgb[..., ::-1].astype(np.float32) - _CAFFE_MEAN_BGR
    return torch.from_numpy(np.ascontiguousarray(bgr)).permute(2, 0, 1).unsqueeze(0)


def predict_snow_mask(model, device: torch.device, image_rgb: np.ndarray, threshold: float = 0.5) -> dict:
    """Predict snow at native resolution with overlapping 256 px windows (same scheme as predict_cloud_mask). The result has the same keys
    as the cloud one ('mask' 0/255, 'prob', 'snow_pixels', 'total_pixels', 'snow_pct', ...)."""
    rgb = np.asarray(image_rgb)
    if rgb.ndim != 3 or rgb.shape[2] < 3:
        raise ValueError(f"Snow input must be HxWx3 RGB, got {rgb.shape}")
    rgb = np.ascontiguousarray(rgb[..., :3].astype(np.uint8, copy=False))
    orig_h, orig_w = rgb.shape[:2]
    stride = max(1, SNOW_IMG_SIZE - _SNOW_OVERLAP)
    if orig_h == 0 or orig_w == 0:
        return {'mask': np.zeros((orig_h, orig_w), dtype=np.uint8), 'prob': np.zeros((orig_h, orig_w), dtype=np.float32),
                'snow_pixels': 0, 'total_pixels': 0, 'snow_pct': 0.0, 'window_size': SNOW_IMG_SIZE, 'stride': stride, 'patch_count': 0}

    padded_h, padded_w = max(orig_h, SNOW_IMG_SIZE), max(orig_w, SNOW_IMG_SIZE)
    pad_bottom, pad_right = padded_h - orig_h, padded_w - orig_w
    if pad_bottom or pad_right:
        border = cv2.BORDER_REFLECT_101 if orig_h > 1 and orig_w > 1 else cv2.BORDER_REPLICATE
        padded = cv2.copyMakeBorder(rgb, 0, pad_bottom, 0, pad_right, border)
    else:
        padded = rgb

    ys = _window_starts(padded.shape[0], SNOW_IMG_SIZE, stride)
    xs = _window_starts(padded.shape[1], SNOW_IMG_SIZE, stride)
    patches = [padded[y:y + SNOW_IMG_SIZE, x:x + SNOW_IMG_SIZE] for y in ys for x in xs]
    probability = np.zeros(padded.shape[:2], dtype=np.float32)
    weights = np.zeros_like(probability)
    batch_size = max(1, int(os.environ.get('GEOINT_CD_SNOW_BATCH_SIZE', '16' if device.type == 'cuda' else '4')))
    with torch.inference_mode():
        for offset in range(0, len(patches), batch_size):
            batch = torch.cat([_snow_tensor(p) for p in patches[offset:offset + batch_size]], dim=0).to(device)
            logits = model(batch)
            snow_prob = torch.softmax(logits.float(), dim=1)[:, 1].detach().cpu().numpy()
            for local, patch_prob in enumerate(snow_prob):
                index = offset + local
                y, x = ys[index // len(xs)], xs[index % len(xs)]
                probability[y:y + SNOW_IMG_SIZE, x:x + SNOW_IMG_SIZE] += patch_prob
                weights[y:y + SNOW_IMG_SIZE, x:x + SNOW_IMG_SIZE] += 1.0

    prob_full = np.divide(probability[:orig_h, :orig_w], weights[:orig_h, :orig_w],
                          out=np.zeros((orig_h, orig_w), dtype=np.float32), where=weights[:orig_h, :orig_w] > 0)
    mask = (prob_full >= threshold).astype(np.uint8) * 255
    snow_pixels = int(np.count_nonzero(mask))
    total = orig_w * orig_h
    return {'mask': mask, 'prob': prob_full, 'snow_pixels': snow_pixels, 'total_pixels': total,
            'snow_pct': round(100.0 * snow_pixels / total, 2) if total else 0.0,
            'window_size': SNOW_IMG_SIZE, 'stride': stride, 'patch_count': len(patches)}
