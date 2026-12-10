"""
Universal Siamese Attention U-Net (SOTA CNN Baseline).

Uses the `timm` library to dynamically load any modern backbone (EfficientNet, 
ConvNeXt, ResNet) and automatically builds a perfectly aligned Attention U-Net decoder.

Why this is the best approach:
  1. No hardcoded channel dimensions. The decoder adapts to the backbone automatically.
  2. Elite 3-way fusion: cat([f1, f2, |f1-f2|]) at every skip level.
  3. Attention Gates suppress unchanged background noise.
  4. Raw logit output for seamless BCEWithLogitsLoss + DiceLoss integration.
"""

import torch
import torch.nn as nn
import timm


class AttentionGate(nn.Module):
    def __init__(self, F_g: int, F_l: int, F_int: int):
        super().__init__()
        self.W_g = nn.Sequential(nn.Conv2d(F_g, F_int, 1, bias=False), nn.BatchNorm2d(F_int))
        self.W_x = nn.Sequential(nn.Conv2d(F_l, F_int, 1, bias=False), nn.BatchNorm2d(F_int))
        self.psi = nn.Sequential(nn.Conv2d(F_int, 1, 1, bias=False), nn.BatchNorm2d(1), nn.Sigmoid())
        self.relu = nn.ReLU(inplace=True)

    def forward(self, g: torch.Tensor, x: torch.Tensor) -> torch.Tensor:
        psi = self.relu(self.W_g(g) + self.W_x(x))
        return x * self.psi(psi)


class TimmEncoder(nn.Module):
    """Dynamic wrapper for any timm backbone."""
    def __init__(self, model_name = "convnext_tiny", pretrained=True):
        super().__init__()
        # Probe feature count, then pick the last 4 levels (skip stride-2 if present)
        probe = timm.create_model(model_name, features_only=True, pretrained=False)
        n_levels = len(probe.feature_info)
        del probe
        if n_levels >= 5:
            out_indices = (1, 2, 3, 4)  # strides 4, 8, 16, 32
        else:
            out_indices = tuple(range(n_levels))  # all available levels
        self.backbone = timm.create_model(
            model_name, features_only=True, out_indices=out_indices, pretrained=pretrained
        )
        self.channels = self.backbone.feature_info.channels() 

    def forward(self, x):
        return self.backbone(x)


class SiameseTimmUNet(nn.Module):
    def __init__(self, model_name: str = 'convnext_tiny', out_channels: int = 1, pretrained: bool = True):
        super().__init__()
        
        # 1. Dynamic Encoder
        self.encoder = TimmEncoder(model_name, pretrained)
        enc_chs = self.encoder.channels  # e.g., [32, 48, 96, 136] for EfficientNet-B3
        
        # 2. Elite 3-way Fusion Modules (cat([f1, f2, |f1-f2|]) -> project back to enc_ch)
        self.fusions = nn.ModuleList([
            self._make_block(ch * 3, ch) for ch in enc_chs
        ])
        
        # 3. Bottleneck
        bottleneck_ch = enc_chs[-1] // 2
        self.bottleneck = nn.Sequential(
            self._make_block(enc_chs[-1], bottleneck_ch),
            nn.Dropout2d(0.1)
        )
        
        # 4. Dynamic Decoder with Attention Gates
        self.ups = nn.ModuleList()
        self.atts = nn.ModuleList()
        self.blocks = nn.ModuleList()
        
        rev_chs = enc_chs[::-1]  # Reverse encoder channels for decoder
        
        for i in range(len(rev_chs) - 1):
            in_ch = bottleneck_ch if i == 0 else rev_chs[i]
            skip_ch = rev_chs[i+1]
            out_ch = skip_ch
            
            self.ups.append(nn.ConvTranspose2d(in_ch, out_ch, kernel_size=2, stride=2))
            self.atts.append(AttentionGate(out_ch, skip_ch, out_ch // 2))
            self.blocks.append(self._make_block(out_ch * 2, out_ch))
            
        # 5. Final Upsampling to original resolution (Stride 4 -> Stride 1)
        final_ch = rev_chs[-1] // 2
        self.final_up = nn.Sequential(
            nn.ConvTranspose2d(rev_chs[-1], final_ch, kernel_size=2, stride=2),
            nn.BatchNorm2d(final_ch), nn.ReLU(inplace=True),
            nn.ConvTranspose2d(final_ch, final_ch, kernel_size=2, stride=2),
            nn.BatchNorm2d(final_ch), nn.ReLU(inplace=True)
        )
        self.final_conv = nn.Conv2d(final_ch, out_channels, kernel_size=1)
        
        # Initialize custom layers
        for name, module in self.named_children():
            if name == 'encoder':
                continue
            module.apply(self._init_weights)

    def _make_block(self, in_ch, out_ch):
        return nn.Sequential(
            nn.Conv2d(in_ch, out_ch, 3, padding=1, bias=False),
            nn.BatchNorm2d(out_ch), nn.ReLU(inplace=True),
            nn.Conv2d(out_ch, out_ch, 3, padding=1, bias=False),
            nn.BatchNorm2d(out_ch), nn.ReLU(inplace=True)
        )

    def _init_weights(self, m):
        if isinstance(m, (nn.Conv2d, nn.ConvTranspose2d)):
            nn.init.kaiming_normal_(m.weight, mode='fan_out', nonlinearity='relu')
            if m.bias is not None: nn.init.constant_(m.bias, 0)
        elif isinstance(m, nn.BatchNorm2d):
            nn.init.constant_(m.weight, 1.0)
            nn.init.constant_(m.bias, 0)

    def forward(self, x1: torch.Tensor, x2: torch.Tensor) -> torch.Tensor:
        # Shared encoding
        feats1 = self.encoder(x1)
        feats2 = self.encoder(x2)
        
        # 3-way fusion at each skip level
        skips = []
        for i in range(len(feats1)):
            fused = torch.cat([feats1[i], feats2[i], torch.abs(feats1[i] - feats2[i])], dim=1)
            skips.append(self.fusions[i](fused))
            
        # Bottleneck
        x = self.bottleneck(skips[-1])
        
        # Decoder with Attention Gates
        for i in range(len(self.ups)):
            x = self.ups[i](x)
            skip = skips[-(i+2)]  # Get corresponding skip connection
            x = self.atts[i](g=x, x=skip)
            x = self.blocks[i](torch.cat([x, skip], dim=1))
            
        # Final upsample and classify
        x = self.final_up(x)
        return self.final_conv(x)