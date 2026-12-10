"""
BIT: Bitemporal Image Transformer for Change Detection.
Chen & Shi, "Remote Sensing Image Change Detection with Transformers", TGRS 2021.

This version is corrected to match the paper's actual best-performing config
('base_transformer_pos_s4_dd8' in the official justchenhao/BIT_CD repo):
  - token dim = 32 (not 64)
  - token_len = 4 semantic tokens per image (not 8)
  - encoder depth = 1, decoder depth = 8   <- shallow encoder / deep decoder,
    this asymmetry is the paper's actual design, not a mistake to "balance out"
  - each image's spatial features cross-attend ONLY to that image's own
    tokens after the shared encoder splits them back apart (not to the
    combined token set of both images)

Pipeline:
  1. Dilated ResNet-18 backbone (layer3 uses dilation instead of stride, so
     it stays at stride-8 resolution with 256 channels) -> upsample x2 to
     stride-4 -> 1x1-ish conv_pred down to 32 channels.
  2. Semantic tokenizer: 1x1 conv produces 4 spatial-attention maps per
     image; softmax-weighted pooling -> 4 tokens (32-dim) per image.
  3. Concatenate both images' tokens, add learned positional embedding,
     run through a depth-1 Transformer encoder (shared spatio-temporal
     context), then split back into per-image tokens.
  4. Depth-8 Transformer decoder: each image's flattened spatial features
     cross-attend to *that image's own* token set (context-refinement).
  5. Absolute difference of the two refined feature maps -> upsample x4
     back to full resolution -> small 2-layer conv classifier.

Output: (B, 1, H, W) raw logits, forward(img_a, img_b). The paper uses a
2-channel softmax + CE; here the classifier's out_channels is 1 (sigmoid
via BCEWithLogitsLoss) to match every other model in this zoo -- this is
the only intentional deviation from the original.
"""

import torch
import torch.nn as nn
import torch.nn.functional as F
import torchvision.models as models


# ---------------------------------------------------------------------------
# Transformer building blocks (dim=32, dim_head=64 -> inner projections widen
# to heads*dim_head then project back down to dim, exactly as in the paper)
# ---------------------------------------------------------------------------

class Residual(nn.Module):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def forward(self, x, **kwargs):
        return self.fn(x, **kwargs) + x


class Residual2(nn.Module):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def forward(self, x, m, **kwargs):
        return self.fn(x, m, **kwargs) + x


class PreNorm(nn.Module):
    def __init__(self, dim, fn):
        super().__init__()
        self.norm = nn.LayerNorm(dim)
        self.fn = fn

    def forward(self, x, **kwargs):
        return self.fn(self.norm(x), **kwargs)


class PreNorm2(nn.Module):
    def __init__(self, dim, fn):
        super().__init__()
        self.norm = nn.LayerNorm(dim)
        self.fn = fn

    def forward(self, x, m, **kwargs):
        return self.fn(self.norm(x), self.norm(m), **kwargs)


class FeedForward(nn.Module):
    def __init__(self, dim, hidden_dim, dropout=0.):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(dim, hidden_dim), nn.GELU(), nn.Dropout(dropout),
            nn.Linear(hidden_dim, dim), nn.Dropout(dropout),
        )

    def forward(self, x):
        return self.net(x)


class SelfAttention(nn.Module):
    def __init__(self, dim, heads=8, dim_head=64, dropout=0.):
        super().__init__()
        inner_dim = dim_head * heads
        self.heads = heads
        self.scale = dim ** -0.5
        self.to_qkv = nn.Linear(dim, inner_dim * 3, bias=False)
        self.to_out = nn.Sequential(nn.Linear(inner_dim, dim), nn.Dropout(dropout))

    def forward(self, x):
        b, n, _ = x.shape
        h = self.heads
        q, k, v = self.to_qkv(x).chunk(3, dim=-1)
        q, k, v = (t.reshape(b, n, h, -1).transpose(1, 2) for t in (q, k, v))
        dots = torch.einsum('bhid,bhjd->bhij', q, k) * self.scale
        attn = dots.softmax(dim=-1)
        out = torch.einsum('bhij,bhjd->bhid', attn, v)
        out = out.transpose(1, 2).reshape(b, n, -1)
        return self.to_out(out)


class CrossAttention(nn.Module):
    def __init__(self, dim, heads=8, dim_head=64, dropout=0.):
        super().__init__()
        inner_dim = dim_head * heads
        self.heads = heads
        self.scale = dim ** -0.5
        self.to_q = nn.Linear(dim, inner_dim, bias=False)
        self.to_k = nn.Linear(dim, inner_dim, bias=False)
        self.to_v = nn.Linear(dim, inner_dim, bias=False)
        self.to_out = nn.Sequential(nn.Linear(inner_dim, dim), nn.Dropout(dropout))

    def forward(self, x, m):
        b, n, _ = x.shape
        h = self.heads
        q = self.to_q(x).reshape(b, n, h, -1).transpose(1, 2)
        k = self.to_k(m).reshape(b, m.shape[1], h, -1).transpose(1, 2)
        v = self.to_v(m).reshape(b, m.shape[1], h, -1).transpose(1, 2)
        dots = torch.einsum('bhid,bhjd->bhij', q, k) * self.scale
        attn = dots.softmax(dim=-1)
        out = torch.einsum('bhij,bhjd->bhid', attn, v)
        out = out.transpose(1, 2).reshape(b, n, -1)
        return self.to_out(out)


class Transformer(nn.Module):
    """Encoder: depth=1 by default (paper's shallow spatio-temporal encoder)."""

    def __init__(self, dim, depth, heads, dim_head, mlp_dim, dropout=0.):
        super().__init__()
        self.layers = nn.ModuleList([
            nn.ModuleList([
                Residual(PreNorm(dim, SelfAttention(dim, heads=heads, dim_head=dim_head, dropout=dropout))),
                Residual(PreNorm(dim, FeedForward(dim, mlp_dim, dropout=dropout))),
            ]) for _ in range(depth)
        ])

    def forward(self, x):
        for attn, ff in self.layers:
            x = attn(x)
            x = ff(x)
        return x


class TransformerDecoder(nn.Module):
    """Decoder: depth=8 by default (paper's deep pixel<-token cross-attention)."""

    def __init__(self, dim, depth, heads, dim_head, mlp_dim, dropout=0.):
        super().__init__()
        self.layers = nn.ModuleList([
            nn.ModuleList([
                Residual2(PreNorm2(dim, CrossAttention(dim, heads=heads, dim_head=dim_head, dropout=dropout))),
                Residual(PreNorm(dim, FeedForward(dim, mlp_dim, dropout=dropout))),
            ]) for _ in range(depth)
        ])

    def forward(self, x, m):
        for attn, ff in self.layers:
            x = attn(x, m)
            x = ff(x)
        return x


class TwoLayerConv2d(nn.Sequential):
    def __init__(self, in_channels, out_channels, kernel_size=3):
        super().__init__(
            nn.Conv2d(in_channels, in_channels, kernel_size=kernel_size, padding=kernel_size // 2, bias=False),
            nn.BatchNorm2d(in_channels),
            nn.ReLU(),
            nn.Conv2d(in_channels, out_channels, kernel_size=kernel_size, padding=kernel_size // 2),
        )


# ---------------------------------------------------------------------------
# BIT
# ---------------------------------------------------------------------------

class BIT(nn.Module):
    def __init__(self, in_channels: int = 3, out_channels: int = 1,
                 token_len: int = 4, resnet_stages_num: int = 4,
                 enc_depth: int = 1, dec_depth: int = 8,
                 dim_head: int = 64, decoder_dim_head: int = 64,
                 pretrained: bool = True):
        super().__init__()
        # torchvision's BasicBlock rejects dilation>1 passed via the constructor's
        # replace_stride_with_dilation arg, so we build a standard resnet18 and then
        # manually convert layer3's stride-2 convs to stride-1 + dilation-2 (the
        # exact effect BIT_CD's ResNet(replace_stride_with_dilation=[False,True,True])
        # achieves): layer3 stays at stride-8 instead of downsampling to stride-16.
        resnet = models.resnet18(weights=models.ResNet18_Weights.IMAGENET1K_V1 if pretrained else None)
        self.conv1, self.bn1, self.relu, self.maxpool = resnet.conv1, resnet.bn1, resnet.relu, resnet.maxpool
        self.layer1, self.layer2, self.layer3 = resnet.layer1, resnet.layer2, resnet.layer3
        self.resnet_stages_num = resnet_stages_num

        for m in self.layer3.modules():
            if isinstance(m, nn.Conv2d) and m.stride == (2, 2):
                if m.kernel_size == (3, 3):
                    m.stride, m.dilation, m.padding = (1, 1), (2, 2), (2, 2)
                else:  # 1x1 downsample conv in the residual shortcut
                    m.stride = (1, 1)

        self.upsamplex2 = nn.Upsample(scale_factor=2)
        self.upsamplex4 = nn.Upsample(scale_factor=4, mode='bilinear', align_corners=False)

        backbone_ch = 256 if resnet_stages_num == 4 else 128
        self.conv_pred = nn.Conv2d(backbone_ch, 32, kernel_size=3, padding=1)
        self.classifier = TwoLayerConv2d(in_channels=32, out_channels=out_channels)

        dim = 32
        mlp_dim = 2 * dim
        self.token_len = token_len
        self.conv_a = nn.Conv2d(32, token_len, kernel_size=1, padding=0, bias=False)
        self.pos_embedding = nn.Parameter(torch.randn(1, token_len * 2, dim))

        self.transformer = Transformer(dim=dim, depth=enc_depth, heads=8, dim_head=dim_head,
                                       mlp_dim=mlp_dim, dropout=0.)
        self.transformer_decoder = TransformerDecoder(dim=dim, depth=dec_depth, heads=8,
                                                       dim_head=decoder_dim_head, mlp_dim=mlp_dim, dropout=0.)

    def forward_backbone(self, x):
        x = self.conv1(x)
        x = self.bn1(x)
        x = self.relu(x)
        x = self.maxpool(x)
        x = self.layer1(x)
        x = self.layer2(x)
        if self.resnet_stages_num == 4:
            x = self.layer3(x)   # dilated -> stays at stride-8, 256 channels
        x = self.upsamplex2(x)   # stride-8 -> stride-4
        x = self.conv_pred(x)    # -> 32 channels
        return x

    def semantic_tokens(self, x):
        b, c, h, w = x.shape
        attn = self.conv_a(x).view(b, self.token_len, -1)
        attn = torch.softmax(attn, dim=-1)
        feat = x.view(b, c, -1)
        return torch.einsum('bln,bcn->blc', attn, feat)  # (B, L, C)

    def forward(self, img_a: torch.Tensor, img_b: torch.Tensor) -> torch.Tensor:
        x1 = self.forward_backbone(img_a)
        x2 = self.forward_backbone(img_b)

        token1 = self.semantic_tokens(x1)
        token2 = self.semantic_tokens(x2)

        tokens = torch.cat([token1, token2], dim=1) + self.pos_embedding
        tokens = self.transformer(tokens)
        token1, token2 = tokens.chunk(2, dim=1)   # split back -- each image keeps its own tokens

        b, c, h, w = x1.shape
        x1_flat = x1.flatten(2).transpose(1, 2)
        x2_flat = x2.flatten(2).transpose(1, 2)
        x1_flat = self.transformer_decoder(x1_flat, token1)   # attends ONLY to its own tokens
        x2_flat = self.transformer_decoder(x2_flat, token2)
        x1 = x1_flat.transpose(1, 2).reshape(b, c, h, w)
        x2 = x2_flat.transpose(1, 2).reshape(b, c, h, w)

        x = torch.abs(x1 - x2)
        x = self.upsamplex4(x)
        x = self.classifier(x)
        if x.shape[-2:] != img_a.shape[-2:]:
            x = F.interpolate(x, size=img_a.shape[-2:], mode='bilinear', align_corners=False)
        return x
