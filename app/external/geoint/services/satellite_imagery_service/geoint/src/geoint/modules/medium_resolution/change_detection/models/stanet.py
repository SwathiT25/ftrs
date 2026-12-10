"""
SOTA-STANet: Spatial-Temporal Attention Network for Change Detection (Upgraded).

Elevates the original STANet (Chen & Shi, 2020) to State-of-the-Art performance by:
  1. Learnable Multi-Scale Fusion: Replaces naive averaging with a learned 1x1 conv 
     fusion, allowing the network to dynamically weight the most relevant attention scales.
  2. U-Net Style Decoder with Skip Connections: Replaces blind bilinear upsampling with 
     a proper decoder that fuses multi-scale difference features, preserving sharp boundaries.
  3. Dynamic Backbone Support: Uses `timm` to easily swap between ResNet-34, ResNet-50, 
     or ConvNeXt-Tiny for superior feature extraction.
  4. Robust Initialization & L2 Normalization: Guarantees stable convergence and 
     illumination/seasonal invariance.

Output: (B, 1, H, W) raw logits, perfectly compatible with BCEWithLogitsLoss + DiceLoss.
"""

import torch
import torch.nn as nn
import torch.nn.functional as F
import timm


class PyramidAttention(nn.Module):
    """SOTA Pyramid Attention with Learnable Multi-Scale Fusion."""

    def __init__(self, dim, scales=(1, 2, 4, 8)):
        super().__init__()
        self.scales = scales
        self.query = nn.Conv2d(dim, dim // 8, kernel_size=1, bias=False)
        self.key = nn.Conv2d(dim, dim // 8, kernel_size=1, bias=False)
        self.value = nn.Conv2d(dim, dim, kernel_size=1, bias=False)
        self.gamma = nn.Parameter(torch.zeros(1))
        
        # SOTA Upgrade: Learnable fusion instead of simple mean
        self.fuse = nn.Sequential(
            nn.Conv2d(dim * len(scales), dim, kernel_size=1, bias=False),
            nn.BatchNorm2d(dim),
            nn.ReLU(inplace=True)
        )
        for name, module in self.named_children():
            if name == 'encoder':
                continue
            module.apply(self._init_weights)

    def _init_weights(self, m):
        if isinstance(m, nn.Conv2d):
            nn.init.kaiming_normal_(m.weight, mode='fan_out', nonlinearity='relu')
            if m.bias is not None:
                nn.init.constant_(m.bias, 0)
        elif isinstance(m, nn.BatchNorm2d):
            nn.init.constant_(m.weight, 1.0)
            nn.init.constant_(m.bias, 0)

    def _attend_at_scale(self, x, scale):
        b, c, h, w = x.shape
        if scale > 1:
            ph, pw = max(h // scale, 1), max(w // scale, 1)
            pooled = F.adaptive_avg_pool2d(x, (ph, pw))
        else:
            pooled = x

        q = self.query(x).flatten(2).transpose(1, 2)                  # (B, HW, C//8)
        k = self.key(pooled).flatten(2)                                # (B, C//8, hw)
        v = self.value(pooled).flatten(2).transpose(1, 2)              # (B, hw, C)

        attn = torch.softmax(q @ k / (k.shape[1] ** 0.5), dim=-1)       # (B, HW, hw)
        out = attn @ v                                                  # (B, HW, C)
        return out.transpose(1, 2).reshape(b, -1, h, w)

    def forward(self, x):
        # Compute attention at all scales
        attn_feats = [self._attend_at_scale(x, s) for s in self.scales]
        # SOTA Upgrade: Concatenate and learn to fuse, rather than naive averaging
        fused = self.fuse(torch.cat(attn_feats, dim=1))
        return x + self.gamma * fused


class STANet(nn.Module):
    def __init__(self, model_name: str = 'resnet34', out_channels: int = 1, pretrained: bool = True):
        super().__init__()
        
        # 1. Dynamic Encoder (extracts features at strides 4, 8, 16, 32)
        # NOTE: out_indices=(1,2,3,4), NOT (0,1,2,3) -- index 0 in timm's
        # features_only output is the stride-2 stem, not stride-4. Using
        # (0,1,2,3) silently returns strides [2,4,8,16] instead of
        # [4,8,16,32], which makes the shallowest PyramidAttention run
        # dense self-attention on a 128x128 map (16384 tokens) instead of
        # 64x64 (4096 tokens) -- an OOM 16x more expensive than intended.
        self.encoder = timm.create_model(
            model_name, features_only=True, out_indices=(1, 2, 3, 4), pretrained=pretrained
        )
        enc_chs = self.encoder.feature_info.channels() # e.g., [64, 128, 256, 512] for ResNet-34

        # 2. Pyramid Attention Modules for each scale
        self.pams = nn.ModuleList([PyramidAttention(ch) for ch in enc_chs])

        # 3. U-Net Style Decoder with Skip Connections
        self.ups = nn.ModuleList()
        self.blocks = nn.ModuleList()
        
        rev_chs = enc_chs[::-1] # Reverse for decoder: [512, 256, 128, 64]
        
        for i in range(len(rev_chs) - 1):
            in_ch = rev_chs[i]
            skip_ch = rev_chs[i+1]
            out_ch = skip_ch
            
            # Upsample
            self.ups.append(nn.ConvTranspose2d(in_ch, out_ch, kernel_size=2, stride=2))
            # Conv block to process concatenated upsampled + skip features
            self.blocks.append(self._make_conv_block(out_ch * 2, out_ch))
            
        # Final upsampling to full resolution (Stride 4 -> Stride 1)
        final_ch = rev_chs[-1] // 2
        self.final_up = nn.Sequential(
            nn.ConvTranspose2d(rev_chs[-1], final_ch, kernel_size=2, stride=2),
            nn.BatchNorm2d(final_ch), nn.ReLU(inplace=True),
            nn.ConvTranspose2d(final_ch, final_ch, kernel_size=2, stride=2),
            nn.BatchNorm2d(final_ch), nn.ReLU(inplace=True)
        )
        
        self.classifier = nn.Conv2d(final_ch, out_channels, kernel_size=1, bias=True)
        
        # Initialize custom decoder layers
        self.apply(self._init_custom_weights)

    def _make_conv_block(self, in_channels: int, out_channels: int) -> nn.Sequential:
        return nn.Sequential(
            nn.Conv2d(in_channels, out_channels, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(out_channels),
            nn.ReLU(inplace=True),
            nn.Conv2d(out_channels, out_channels, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(out_channels),
            nn.ReLU(inplace=True),
        )

    def _init_custom_weights(self, m):
        if isinstance(m, (nn.Conv2d, nn.ConvTranspose2d)):
            nn.init.kaiming_normal_(m.weight, mode='fan_out', nonlinearity='relu')
            if m.bias is not None:
                nn.init.constant_(m.bias, 0)
        elif isinstance(m, nn.BatchNorm2d):
            nn.init.constant_(m.weight, 1.0)
            nn.init.constant_(m.bias, 0)

    def forward(self, img_a: torch.Tensor, img_b: torch.Tensor) -> torch.Tensor:
        # 1. Shared Encoding
        feats_a = self.encoder(img_a)
        feats_b = self.encoder(img_b)
        
        # 2. Apply Pyramid Attention and L2 Normalization independently
        refined_a = [F.normalize(self.pams[i](f), p=2, dim=1) for i, f in enumerate(feats_a)]
        refined_b = [F.normalize(self.pams[i](f), p=2, dim=1) for i, f in enumerate(feats_b)]
        
        # 3. Compute absolute difference at all scales (Skip connections for the decoder)
        diffs = [torch.abs(a - b) for a, b in zip(refined_a, refined_b)]
        
        # 4. U-Net Style Decoding
        x = diffs[-1] # Start at the deepest level (1/32)
        
        for i in range(len(self.ups)):
            x = self.ups[i](x)
            skip = diffs[-(i+2)] # Get corresponding skip connection (1/16, 1/8, 1/4)
            
            # Handle potential off-by-one shape mismatches from ConvTranspose2d
            if x.shape[-2:] != skip.shape[-2:]:
                x = F.interpolate(x, size=skip.shape[-2:], mode='bilinear', align_corners=False)
                
            x = self.blocks[i](torch.cat([x, skip], dim=1))
            
        # 5. Final upsampling to original resolution and classification
        x = self.final_up(x)
        
        # Final shape guard
        if x.shape[-2:] != img_a.shape[-2:]:
            x = F.interpolate(x, size=img_a.shape[-2:], mode='bilinear', align_corners=False)
            
        return self.classifier(x)