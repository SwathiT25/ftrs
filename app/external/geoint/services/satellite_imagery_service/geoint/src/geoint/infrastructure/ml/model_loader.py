"""
Model-building + checkpoint-loading helper shared by predict.py and
batch_predict.py. Kept separate from models/__init__.py so the inference
tool works standalone regardless of what the training registry looks like.
"""

import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import torch

from geoint.modules.medium_resolution.change_detection.models.fc_ef_res import FC_EF_Res
from geoint.modules.medium_resolution.change_detection.models.siamese import SiameseTimmUNet
from geoint.modules.medium_resolution.change_detection.models.siamese_resnet import SiameseResNetUNet
from geoint.modules.medium_resolution.change_detection.models.snunet import SNUNet_ECAM
from geoint.modules.medium_resolution.change_detection.models.tinycd import TinyCD
from geoint.modules.medium_resolution.change_detection.models.changeformer import ChangeFormer
from geoint.modules.medium_resolution.change_detection.models.bit import BIT
from geoint.modules.medium_resolution.change_detection.models.stanet import STANet
from geoint.modules.medium_resolution.change_detection.models.mccanet import MCCANet

MODEL_NAMES = [
    'fc_ef_res',
    'siamese',
    'siamese_resnet',
    'snunet',
    'tinycd',
    'changeformer',
    'bit',
    'stanet',
    'mccanet',
]

# Models whose forward() returns (main_logits, aux_logits) for deep supervision.
DEEP_SUPERVISION_MODELS = {'snunet', 'mccanet'}


def build_model(name: str, pretrained: bool = False):
    """Build a model by name, with backbone pretrained-weight downloads
    disabled by default. This is correct for inference: build_model() is
    always followed by load_checkpoint(), which overwrites every weight
    (including the backbone) with the trained checkpoint anyway -- so
    downloading ImageNet weights first is wasted time and an unnecessary
    network dependency. Pass pretrained=True only if you want a fresh,
    non-checkpoint-loaded model for some other purpose."""
    name = name.lower()
    
    if name == 'fc_ef_res':
        return FC_EF_Res(input_nbr=6, label_nbr=1)
    elif name == 'siamese':
        return SiameseTimmUNet(model_name='convnext_tiny', out_channels=1, pretrained=pretrained)
    elif name == 'siamese_resnet':
        # SiameseResNetUNet hardcodes weights=ResNet50_Weights.IMAGENET1K_V2 with
        # no constructor toggle, so temporarily patch torchvision's resnet50
        # loader to skip the download for this one construction call.
        import torchvision.models as tv_models
        if not pretrained:
            _orig_resnet50 = tv_models.resnet50
            tv_models.resnet50 = lambda weights=None, **kw: _orig_resnet50(weights=None, **kw)
            try:
                return SiameseResNetUNet(in_channels=3, out_channels=1)
            finally:
                tv_models.resnet50 = _orig_resnet50
        return SiameseResNetUNet(in_channels=3, out_channels=1)
    elif name == 'snunet':
        return SNUNet_ECAM(in_ch=3, num_classes=1)
    elif name == 'tinycd':
        return TinyCD(bkbn_name='efficientnet_b0', out_channels=1, pretrained=pretrained)
    elif name == 'changeformer':
        return ChangeFormer(in_channels=3, out_channels=1)
    elif name == 'bit':
        return BIT(in_channels=3, out_channels=1, pretrained=pretrained)
    elif name == 'stanet':
        return STANet(model_name='resnet34', out_channels=1, pretrained=pretrained)
    elif name == 'mccanet':
        # Match the binary-only checkpoint shipped from MCCA-Net.  In
        # particular, binary=True omits semantic decoder weights that are not
        # present in best_model.pth.
        return MCCANet(
            backbone='resnet50',
            pretrained=pretrained,
            binary=True,
            decoder_dim=128,
            deep_supervision=True,
        )
    else:
        raise ValueError(f"Unknown model '{name}'. Choose from: {MODEL_NAMES}")


def load_checkpoint(model, checkpoint_path: str, device: torch.device):
    """Loads a checkpoint saved by train.py (a dict with 'model_state' plus
    metadata) OR a bare state_dict, whichever this checkpoint file is."""
    if not os.path.isfile(checkpoint_path):
        raise FileNotFoundError(f"Checkpoint not found: {checkpoint_path}")

    ckpt = torch.load(checkpoint_path, map_location=device, weights_only=False)
    if isinstance(ckpt, dict):
        # GeoInt's zoo checkpoints use model_state; the supplied MCCA-Net
        # training script uses model_state_dict.  Accept both formats while
        # preserving checkpoint metadata such as best_threshold/best_f1.
        state_key = next(
            (key for key in ('model_state', 'model_state_dict', 'state_dict') if key in ckpt),
            None,
        )
        if state_key is not None:
            model.load_state_dict(ckpt[state_key])
            meta = {k: v for k, v in ckpt.items() if k != state_key}
        else:
            model.load_state_dict(ckpt)
            meta = {}
    else:
        model.load_state_dict(ckpt)
        meta = {}

    model.to(device)
    model.eval()
    return model, meta
