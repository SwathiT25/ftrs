"""
Siamese ResNet-50 UNet with Attention Gates for Change Detection.

UPGRADED for maximum accuracy: Uses a deeper ResNet-50 backbone (instead of ResNet-34)
to capture richer, high-level semantic changes, while maintaining the proven 
Attention U-Net decoder architecture.

Dual-stream ResNet-50 encoder (shared weights) with:
  - Fusion via cat([f1, f2, |f1-f2|]) + 1x1 projection at each skip level
  - Attention-gated decoder skip connections to suppress background noise
  - Single-channel raw logit output for unified script compatibility
"""

import torch
import torch.nn as nn
import torchvision.models as models


class AttentionGate(nn.Module):
    def __init__(self, F_g: int, F_l: int, F_int: int):
        super().__init__()
        # bias=False is best practice before BatchNorm
        self.W_g = nn.Sequential(
            nn.Conv2d(F_g, F_int, kernel_size=1, bias=False),
            nn.BatchNorm2d(F_int),
        )
        self.W_x = nn.Sequential(
            nn.Conv2d(F_l, F_int, kernel_size=1, bias=False),
            nn.BatchNorm2d(F_int),
        )
        self.psi = nn.Sequential(
            nn.Conv2d(F_int, 1, kernel_size=1, bias=False),
            nn.BatchNorm2d(1),
            nn.Sigmoid(),
        )
        self.relu = nn.ReLU(inplace=True)

    def forward(self, g: torch.Tensor, x: torch.Tensor) -> torch.Tensor:
        g1 = self.W_g(g)
        x1 = self.W_x(x)
        psi = self.relu(g1 + x1)
        psi = self.psi(psi)
        return x * psi


class SiameseResNetUNet(nn.Module):
    def __init__(self, in_channels: int = 3, out_channels: int = 1):
        super().__init__()

        # Load pretrained ResNet-50 for deeper, richer feature extraction
        resnet = models.resnet50(weights=models.ResNet50_Weights.IMAGENET1K_V2)

        # ---- Shared Encoder ----
        self.conv1 = nn.Conv2d(in_channels, 64, kernel_size=7, stride=2, padding=3, bias=False)
        if in_channels == 3:
            self.conv1.weight.data = resnet.conv1.weight.data[:, :in_channels, :, :]
        self.bn1 = resnet.bn1
        self.relu = resnet.relu
        self.maxpool = resnet.maxpool

        self.layer1 = resnet.layer1   # 256 channels
        self.layer2 = resnet.layer2   # 512 channels
        self.layer3 = resnet.layer3   # 1024 channels
        self.layer4 = resnet.layer4   # 2048 channels

        # ---- Fusion Projections (cat([f1, f2, |f1-f2|]) -> 3x channels) ----
        # e0: 64 * 3 = 192 -> 64
        self.proj0 = nn.Sequential(nn.Conv2d(192, 64, 1, bias=False), nn.BatchNorm2d(64), nn.ReLU(inplace=True))
        # e1: 256 * 3 = 768 -> 256
        self.proj1 = nn.Sequential(nn.Conv2d(768, 256, 1, bias=False), nn.BatchNorm2d(256), nn.ReLU(inplace=True))
        # e2: 512 * 3 = 1536 -> 512
        self.proj2 = nn.Sequential(nn.Conv2d(1536, 512, 1, bias=False), nn.BatchNorm2d(512), nn.ReLU(inplace=True))
        # e3: 1024 * 3 = 3072 -> 1024
        self.proj3 = nn.Sequential(nn.Conv2d(3072, 1024, 1, bias=False), nn.BatchNorm2d(1024), nn.ReLU(inplace=True))
        # e4: 2048 * 3 = 6144 -> 2048
        self.proj4 = nn.Sequential(nn.Conv2d(6144, 2048, 1, bias=False), nn.BatchNorm2d(2048), nn.ReLU(inplace=True))

        # ---- Bottleneck ----
        self.bottleneck = self._make_conv_block(2048, 1024)

        # ---- Decoder with Attention Gates ----
        # Level 4: 1024 -> 1024. Skip3 is 1024.
        self.up4 = nn.ConvTranspose2d(1024, 1024, kernel_size=2, stride=2)
        self.att4 = AttentionGate(F_g=1024, F_l=1024, F_int=512)
        self.conv4 = self._make_conv_block(1024 + 1024, 1024)

        # Level 3: 1024 -> 512. Skip2 is 512.
        self.up3 = nn.ConvTranspose2d(1024, 512, kernel_size=2, stride=2)
        self.att3 = AttentionGate(F_g=512, F_l=512, F_int=256)
        self.conv3 = self._make_conv_block(512 + 512, 512)

        # Level 2: 512 -> 256. Skip1 is 256.
        self.up2 = nn.ConvTranspose2d(512, 256, kernel_size=2, stride=2)
        self.att2 = AttentionGate(F_g=256, F_l=256, F_int=128)
        self.conv2 = self._make_conv_block(256 + 256, 256)

        # Level 1: 256 -> 64. Skip0 is 64.
        self.up1 = nn.ConvTranspose2d(256, 64, kernel_size=2, stride=2)
        self.att1 = AttentionGate(F_g=64, F_l=64, F_int=32)
        self.conv1_dec = self._make_conv_block(64 + 64, 64)

        # Level 0: 64 -> 32
        self.up0 = nn.ConvTranspose2d(64, 32, kernel_size=2, stride=2)
        self.conv0 = self._make_conv_block(32, 32)

        # Final Output (Raw Logits)
        self.final_conv = nn.Conv2d(32, out_channels, kernel_size=1)

    def _make_conv_block(self, in_channels: int, out_channels: int) -> nn.Sequential:
        return nn.Sequential(
            nn.Conv2d(in_channels, out_channels, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(out_channels),
            nn.ReLU(inplace=True),
            nn.Conv2d(out_channels, out_channels, kernel_size=3, padding=1, bias=False),
            nn.BatchNorm2d(out_channels),
            nn.ReLU(inplace=True),
        )

    def forward(self, x1: torch.Tensor, x2: torch.Tensor) -> torch.Tensor:
        def encode(x: torch.Tensor):
            x = self.conv1(x)
            x = self.bn1(x)
            x = self.relu(x)
            e0 = x
            x = self.maxpool(x)
            e1 = self.layer1(x)
            e2 = self.layer2(e1)
            e3 = self.layer3(e2)
            e4 = self.layer4(e3)
            return e0, e1, e2, e3, e4

        e0_1, e1_1, e2_1, e3_1, e4_1 = encode(x1)
        e0_2, e1_2, e2_2, e3_2, e4_2 = encode(x2)

        # Fusion at each level
        skip0 = self.proj0(torch.cat([e0_1, e0_2, torch.abs(e0_1 - e0_2)], dim=1))
        skip1 = self.proj1(torch.cat([e1_1, e1_2, torch.abs(e1_1 - e1_2)], dim=1))
        skip2 = self.proj2(torch.cat([e2_1, e2_2, torch.abs(e2_1 - e2_2)], dim=1))
        skip3 = self.proj3(torch.cat([e3_1, e3_2, torch.abs(e3_1 - e3_2)], dim=1))

        bot = self.bottleneck(self.proj4(torch.cat([e4_1, e4_2, torch.abs(e4_1 - e4_2)], dim=1)))

        # Decoder with Attention Gates
        d4 = self.up4(bot)
        d4 = self.conv4(torch.cat([d4, self.att4(g=d4, x=skip3)], dim=1))

        d3 = self.up3(d4)
        d3 = self.conv3(torch.cat([d3, self.att3(g=d3, x=skip2)], dim=1))

        d2 = self.up2(d3)
        d2 = self.conv2(torch.cat([d2, self.att2(g=d2, x=skip1)], dim=1))

        d1 = self.up1(d2)
        d1 = self.conv1_dec(torch.cat([d1, self.att1(g=d1, x=skip0)], dim=1))

        d0 = self.up0(d1)
        d0 = self.conv0(d0)

        return self.final_conv(d0)
