"""
Unified model registry for the change-detection zoo.

All 7 models share the same calling convention:
    logits = model(img_a, img_b)          # img_a, img_b: (B, 3, H, W)
    # logits: (B, 1, H, W) raw logits      -- EXCEPT snunet, which
    # returns (main_logits, aux_logits) for deep supervision. train.py
    # already handles this automatically (see `is_deep_supervision`).

Usage:
    from models import get_model, MODEL_NAMES
    model = get_model('changeformer', in_channels=3, num_classes=1, pretrained=True)
"""

from geoint.modules.medium_resolution.change_detection.models.fc_ef_res import FC_EF_Res
from geoint.modules.medium_resolution.change_detection.models.siamese import SiameseTimmUNet
from geoint.modules.medium_resolution.change_detection.models.snunet import SNUNet_ECAM
from geoint.modules.medium_resolution.change_detection.models.tinycd import TinyCD
from geoint.modules.medium_resolution.change_detection.models.changeformer import ChangeFormer
from geoint.modules.medium_resolution.change_detection.models.bit import BIT
from geoint.modules.medium_resolution.change_detection.models.stanet import STANet
from geoint.modules.medium_resolution.change_detection.models.siamese_resnet import SiameseResNetUNet
from geoint.modules.medium_resolution.change_detection.models.mccanet import MCCANet

MODEL_NAMES = [
    'fc_ef_res',
    'siamese',
    'snunet',
    'tinycd',
    'changeformer',
    'bit',
    'stanet',
    'siamese_resnet',
    'mccanet',
]

# Models whose forward() returns (main_logits, aux_logits) for deep supervision.
DEEP_SUPERVISION_MODELS = {'snunet', 'mccanet'}

# Recommended starting hyperparameters per model (used as defaults in train.py
# when --lr / --weight-decay / --optimizer / --batch-size aren't explicitly
# passed on the command line). These are sane, literature-informed defaults
# for 256x256 bitemporal RGB change detection trained from scratch/fine-tuned.
RECOMMENDED_HPARAMS = {
    'fc_ef_res':           dict(lr=1e-3,               weight_decay=1e-4,   optimizer='adam',  batch_size=16),
    'siamese':             dict(lr=1e-4,               weight_decay=1e-4,   optimizer='adamw', batch_size=8),
    'snunet':             dict(lr=1e-3,               weight_decay=1e-4,   optimizer='adamw', batch_size=16),
    'tinycd':              dict(lr=0.00356799066427741, weight_decay=0.009449677083344786, optimizer='adamw', batch_size=8),
    'changeformer':        dict(lr=1e-4,               weight_decay=1e-2,   optimizer='adamw', batch_size=8),
    'bit':                 dict(lr=1e-4,               weight_decay=1e-4,   optimizer='adamw', batch_size=16),
    'stanet':              dict(lr=1e-4,               weight_decay=1e-4,   optimizer='adamw', batch_size=8),
    'siamese_resnet':      dict(lr=1e-4,               weight_decay=1e-4,   optimizer='adamw', batch_size=4),
    'mccanet':             dict(lr=1e-4,               weight_decay=1e-4,   optimizer='adamw', batch_size=4),
}


def get_model(name: str, in_channels: int = 3, num_classes: int = 1, pretrained: bool = True):
    """Build a model by registry name."""
    name = name.lower()

    if name == 'fc_ef_res':
        return FC_EF_Res(input_nbr=in_channels * 2, label_nbr=num_classes)

    elif name == 'siamese':
        return SiameseTimmUNet(out_channels=num_classes, pretrained=pretrained)

    elif name == 'snunet':
        return SNUNet_ECAM(in_ch=in_channels, num_classes=num_classes)

    elif name == 'tinycd':
        return TinyCD(pretrained=pretrained)

    elif name == 'changeformer':
        return ChangeFormer(in_channels=in_channels, out_channels=num_classes)

    elif name == 'bit':
        return BIT(in_channels=in_channels, out_channels=num_classes, pretrained=pretrained)

    elif name == 'stanet':
        return STANet(out_channels=num_classes, pretrained=pretrained)

    elif name == 'siamese_resnet':
        return SiameseResNetUNet(in_channels=in_channels, out_channels=num_classes)

    elif name == 'mccanet':
        # This is the binary-CD configuration used by the supplied
        # mccanet_binarycd checkpoint.  Do not construct the semantic heads:
        # their parameters are not present in that checkpoint.
        return MCCANet(
            backbone='resnet50',
            pretrained=pretrained,
            binary=True,
            decoder_dim=128,
            deep_supervision=True,
        )

    else:
        raise ValueError(f"Unknown model '{name}'. Choose from: {MODEL_NAMES}")
