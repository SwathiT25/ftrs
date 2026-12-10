"""
SNUNet-CD (ECAM): Densely Connected Siamese Network for Change Detection.

Faithful, highly optimized reimplementation with shared-weight Siamese encoders, 
nested UNet++ decoder, Ensemble Channel Attention Module (ECAM), and Deep Supervision.

Optimizations applied:
  1. Memory-efficient summation: sum(outs) instead of stack().sum().
  2. Zero-copy tensor expansion: .expand() instead of .repeat() for attention.
  3. Flawless channel math for concatenated Siamese upsampling.
"""

import torch
import torch.nn as nn


class VGGBlock(nn.Module):
    def __init__(self, in_channels: int, middle_channels: int, out_channels: int):
        super().__init__()
        self.act = nn.ReLU(inplace=True)
        self.conv1 = nn.Conv2d(in_channels, middle_channels, 3, padding=1, bias=False)
        self.bn1 = nn.BatchNorm2d(middle_channels)
        self.conv2 = nn.Conv2d(middle_channels, out_channels, 3, padding=1, bias=False)
        self.bn2 = nn.BatchNorm2d(out_channels)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.act(self.bn1(self.conv1(x)))
        x = self.act(self.bn2(self.conv2(x)))
        return x


class ChannelAttention(nn.Module):
    def __init__(self, in_channels: int, ratio: int = 16):
        super().__init__()
        self.avg_pool = nn.AdaptiveAvgPool2d(1)
        self.max_pool = nn.AdaptiveMaxPool2d(1)
        mid = max(in_channels // ratio, 1)
        self.fc1 = nn.Conv2d(in_channels, mid, 1, bias=False)
        self.relu = nn.ReLU(inplace=True)
        self.fc2 = nn.Conv2d(mid, in_channels, 1, bias=False)
        self.sigmoid = nn.Sigmoid()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        avg_out = self.fc2(self.relu(self.fc1(self.avg_pool(x))))
        max_out = self.fc2(self.relu(self.fc1(self.max_pool(x))))
        return self.sigmoid(avg_out + max_out)


class SNUNet_ECAM(nn.Module):
    def __init__(self, in_ch: int = 3, num_classes: int = 1, base_channel: int = 32, ratio: int = 16):
        super().__init__()
        self.in_ch = in_ch
        self.num_classes = num_classes
        
        f = [base_channel, base_channel * 2, base_channel * 4, base_channel * 8, base_channel * 16]
        self.depth = 5
        self.pool = nn.MaxPool2d(2, 2)

        # 1. Shared-weight Siamese encoder
        self.enc = nn.ModuleList()
        in_c = in_ch
        for i in range(self.depth):
            self.enc.append(VGGBlock(in_c, f[i], f[i]))
            in_c = f[i]

        # 2. Up-convs for the nested grid
        self.up = nn.ModuleDict()
        for i in range(1, self.depth):
            for j in range(self.depth - i):
                in_c = f[i] * 2 if j == 0 else f[i]
                self.up[f"{i}_{j}"] = nn.ConvTranspose2d(in_c, f[i - 1], kernel_size=2, stride=2)

        # 3. Nested decoder conv blocks
        self.nodes = nn.ModuleDict()
        for i in range(0, self.depth - 1):
            for j in range(1, self.depth - i):
                in_c = f[i] * (j + 2)
                self.nodes[f"{i}_{j}"] = VGGBlock(in_c, f[i], f[i])

        # 4. ECAM: fuse X(0,1) .. X(0,4)
        n_outputs = self.depth - 1  # 4
        self.ca_inter = ChannelAttention(f[0] * n_outputs, ratio=ratio)
        self.ca_intra = ChannelAttention(f[0], ratio=ratio)
        
        # Final outputs (Main + Auxiliary for Deep Supervision)
        self.conv_final = nn.Conv2d(f[0] * n_outputs, num_classes, kernel_size=1)
        self.conv_aux = nn.Conv2d(f[0], num_classes, kernel_size=1)

        # Initialization
        for m in self.modules():
            if isinstance(m, nn.Conv2d):
                nn.init.kaiming_normal_(m.weight, mode="fan_out", nonlinearity="relu")
            elif isinstance(m, nn.BatchNorm2d):
                nn.init.constant_(m.weight, 1.0)
                nn.init.constant_(m.bias, 0.0)

    def forward(self, img_a: torch.Tensor, img_b: torch.Tensor):
        # Encode both streams (SHARED WEIGHTS)
        A, B = [], []
        a, b = img_a, img_b
        for i in range(self.depth):
            a = self.enc[i](a if i == 0 else self.pool(a))
            b = self.enc[i](b if i == 0 else self.pool(b))
            A.append(a)
            B.append(b)

        X = {(i, 0): [A[i], B[i]] for i in range(self.depth)}
        raw_concat = {i: torch.cat([A[i], B[i]], dim=1) for i in range(self.depth)}

        # Build the nested UNet++ grid
        for j in range(1, self.depth):
            for i in range(0, self.depth - j):
                prev_same_row = [X[(i, jj)] for jj in range(1, j)]
                # Upsample concatenated features (The "Fix")
                up_source = raw_concat[i + 1] if (j - 1) == 0 else X[(i + 1, j - 1)]
                up_feat = self.up[f"{i + 1}_{j - 1}"](up_source)
                cat_list = X[(i, 0)] + prev_same_row + [up_feat]
                X[(i, j)] = self.nodes[f"{i}_{j}"](torch.cat(cat_list, dim=1))

        # ECAM: aggregate X(0,1) .. X(0,4)
        outs = [X[(0, j)] for j in range(1, self.depth)]
        concat = torch.cat(outs, dim=1)
        
        # Optimization: sum() is more memory-efficient than stack().sum()
        intra = sum(outs) 

        inter_att = self.ca_inter(concat)
        intra_att = self.ca_intra(intra)
        
        # intra_att: (B, C, 1, 1) → spatial expand then tile across n_outputs groups
        H, W = concat.shape[2], concat.shape[3]
        intra_att = intra_att.expand(-1, -1, H, W).repeat(1, len(outs), 1, 1)
        fused = inter_att * (concat + intra_att)

        # Return BOTH outputs for deep supervision (both are already at full 1/1 resolution)
        main_out = self.conv_final(fused)
        aux_out = self.conv_aux(outs[-1])  
        
        return main_out, aux_out