"""
TinyCD: Lightweight Change Detection with Dynamic Backbone Support.

Retains the core lightweight philosophy of the original design:
  1. Interleaved channel fusion to efficiently mix bitemporal features.
  2. Masking attention mechanism to highlight changed regions.
  3. Raw logit output for seamless integration with BCEWithLogitsLoss + DiceLoss.

Improvements applied:
  - Fixed spatial resolution: Dynamically interpolates the final features to match 
    the exact input resolution (e.g., 256x256), preventing the 128x128 output issue.
  - Dynamic channel calculation: Works flawlessly with ANY backbone without hardcoded 
    dimension crashes.
  - Enhanced final classifier: Uses a 3x3 convolution before the final 1x1 projection 
    to recover fine spatial boundaries lost during the final 2x upsample.
  - Proper Kaiming initialization for all custom layers.
"""

import torch
import torch.nn as nn
import torch.nn.functional as F
import timm


class InterleaveFusion(nn.Module):
    """Efficiently interleaves channels of two feature maps before fusion."""
    def __init__(self, ch_in, ch_out):
        super().__init__()
        self.conv = nn.Sequential(
            nn.Conv2d(ch_in * 2, ch_out, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(ch_out),
            nn.PReLU()
        )

    def forward(self, x, y):
        # Stack and reshape to interleave channels: (B, 2*C, H, W)
        mixed = torch.stack((x, y), dim=2).reshape(x.shape[0], -1, x.shape[2], x.shape[3])
        return self.conv(mixed)


class MixingMaskAttentionBlock(nn.Module):
    """Fuses features and applies a learned attention mask to highlight changes."""
    def __init__(self, ch_in, ch_out):
        super().__init__()
        self.fusion = InterleaveFusion(ch_in, ch_out)
        
        self.feature_proj = nn.Sequential(
            nn.Conv2d(ch_out, ch_out, 1, bias=False),
            nn.BatchNorm2d(ch_out),
            nn.PReLU()
        )
        
        self.mask_proj = nn.Sequential(
            nn.Conv2d(ch_out, ch_out, 1, bias=False),
            nn.BatchNorm2d(ch_out),
            nn.Sigmoid()
        )

    def forward(self, x, y):
        fused = self.fusion(x, y)
        features = self.feature_proj(fused)
        mask = self.mask_proj(fused)
        return features * mask


class UpBlock(nn.Module):
    """Robust upsampling block with skip connection concatenation."""
    def __init__(self, in_ch, out_ch):
        super().__init__()
        self.upsample = nn.Upsample(scale_factor=2, mode='bilinear', align_corners=False)
        self.conv = nn.Sequential(
            nn.Conv2d(in_ch + out_ch, out_ch, 3, padding=1, bias=False),
            nn.BatchNorm2d(out_ch),
            nn.PReLU(),
            nn.Conv2d(out_ch, out_ch, 3, padding=1, bias=False),
            nn.BatchNorm2d(out_ch),
            nn.PReLU()
        )

    def forward(self, x, skip):
        x = self.upsample(x)
        if x.shape[-2:] != skip.shape[-2:]:
            x = F.interpolate(x, size=skip.shape[-2:], mode='bilinear', align_corners=False)
        
        x = torch.cat([x, skip], dim=1)
        return self.conv(x)


class TinyCD(nn.Module):
    def __init__(self, bkbn_name: str = "efficientnet_b0", out_channels: int = 1, pretrained: bool = True):
        super().__init__()

        # 1. Dynamic Backbone -- default EfficientNet-B0, and we skip the
        # stride-2 stem-level feature (out_indices starts at 1, i.e.
        # strides 4/8/16/32). The original TinyCD's entire point is being
        # lightweight; EfficientNet-B4 through all 5 stages (the previous
        # default) was ~60x heavier than the real paper's ~300K params.
        # B0 + 4 stages keeps the same dynamic-backbone design but back in
        # a genuinely "tiny" parameter budget.
        self.encoder = timm.create_model(bkbn_name, features_only=True, out_indices=(1, 2, 3, 4), pretrained=pretrained)
        enc_chs = self.encoder.feature_info.channels() 
        
        # 2. Deep Mixing Mask Blocks
        self.mixing_blocks = nn.ModuleList()
        for ch in enc_chs:
            ch_out = max(ch // 2, 16) 
            self.mixing_blocks.append(MixingMaskAttentionBlock(ch, ch_out))
            
        # 3. Lightweight U-Net Decoder
        self.ups = nn.ModuleList()
        rev_chs = [max(ch // 2, 16) for ch in enc_chs]
        
        for i in range(len(rev_chs) - 1):
            in_ch = rev_chs[-(i+1)]
            skip_ch = rev_chs[-(i+2)]
            self.ups.append(UpBlock(in_ch, skip_ch))
            
        # 4. Final Classification Head
        # Uses a 3x3 conv to refine spatial details after the final resolution upsample
        final_ch = rev_chs[0]
        mid_ch = max(final_ch // 2, 8)
        self.classifier = nn.Sequential(
            nn.Conv2d(final_ch, mid_ch, 3, padding=1, bias=False),
            nn.BatchNorm2d(mid_ch),
            nn.PReLU(),
            nn.Conv2d(mid_ch, out_channels, 1, bias=True) 
        )
        
        for name, module in self.named_children():
            if name == 'encoder':
                continue
            module.apply(self._init_weights)

    def _init_weights(self, m):
        if isinstance(m, (nn.Conv2d, nn.Linear)):
            nn.init.kaiming_normal_(m.weight, mode='fan_out', nonlinearity='relu')
            if m.bias is not None:
                nn.init.constant_(m.bias, 0)
        elif isinstance(m, nn.BatchNorm2d):
            nn.init.constant_(m.weight, 1.0)
            nn.init.constant_(m.bias, 0.0)

    def forward(self, img_a: torch.Tensor, img_b: torch.Tensor) -> torch.Tensor:
        # 1. Extract multi-scale features
        feats_a = self.encoder(img_a)
        feats_b = self.encoder(img_b)
        
        # 2. Fuse at each level using interleaved masking attention
        fused_feats = []
        for i in range(len(feats_a)):
            fused_feats.append(self.mixing_blocks[i](feats_a[i], feats_b[i]))
            
        # 3. Decode from deepest level to the highest encoder level
        x = fused_feats[-1]
        for i in range(len(self.ups)):
            x = self.ups[i](x, fused_feats[-(i+2)])
            
        # 4. CRITICAL FIX: Upsample to exact original input resolution (e.g., 256x256)
        if x.shape[-2:] != img_a.shape[-2:]:
            x = F.interpolate(x, size=img_a.shape[-2:], mode='bilinear', align_corners=False)
            
        # 5. Classify to raw logits
        return self.classifier(x)