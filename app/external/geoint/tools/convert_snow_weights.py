#!/usr/bin/env python3
"""One-off converter: Keras ED-CNN snow weights (``*.weights.h5``) -> PyTorch ``weights/snow/best_model.pt``.

The change-detection service is PyTorch only, so the snow segmenter (see
``geoint.modules.medium_resolution.change_detection.preprocessing.snow_mask``) is a layer-for-layer port. This script is the only place
that needs TensorFlow; run it where TensorFlow is installed (it is not part of the service image):

    python tools/convert_snow_weights.py /path/best_edcnn_snow_4444.weights.h5 \
        services/satellite_imagery_service/geoint/weights/snow/best_model.pt

It rebuilds the Keras model exactly as the training/inference script did, loads the weights into it, copies every tensor into the PyTorch
port, then runs the same random batch through both and refuses to write the file unless the two softmax outputs agree (max abs diff < 1e-4).
"""
import hashlib
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "services/satellite_imagery_service/geoint/src"))


def build_keras():
    import tensorflow as tf
    from tensorflow.keras import layers

    def conv_bn_elu(x, filters, kernel_size=1, dilation_rate=1):
        x = layers.Conv2D(filters, kernel_size, padding="same", dilation_rate=dilation_rate, use_bias=False)(x)
        x = layers.BatchNormalization()(x)
        return layers.ELU()(x)

    def aspp_module(inputs, filters=256):
        branches = [conv_bn_elu(inputs, filters, 1)]
        for rate in [6, 12, 18]:
            branches.append(conv_bn_elu(inputs, filters, 3, rate))
        gap = layers.GlobalAveragePooling2D()(inputs)
        gap = layers.Dense(filters)(gap)
        gap = layers.BatchNormalization()(gap)
        gap = layers.ELU()(gap)
        gap = layers.Reshape((1, 1, filters))(gap)
        gap = layers.UpSampling2D(size=(int(inputs.shape[1]), int(inputs.shape[2])), interpolation="bilinear")(gap)
        branches.append(gap)
        return conv_bn_elu(layers.Concatenate()(branches), filters, 1)

    inputs = layers.Input(shape=(256, 256, 3))
    backbone = tf.keras.applications.ResNet50(include_top=False, weights=None, input_tensor=inputs)
    s1, s3, s4, s5 = (backbone.get_layer(n).output for n in ("conv2_block3_out", "conv3_block4_out", "conv4_block6_out", "conv5_block3_out"))
    x = conv_bn_elu(s5, 256, 1)
    x = layers.UpSampling2D(2, interpolation="bilinear")(x)
    x = layers.Add()([x, conv_bn_elu(s4, 256, 1)])
    x = layers.UpSampling2D(2, interpolation="bilinear")(x)
    x = layers.Add()([x, conv_bn_elu(s3, 256, 1)])
    x = layers.UpSampling2D(2, interpolation="bilinear")(x)
    x = layers.Add()([x, conv_bn_elu(s1, 256, 1)])
    aspp = layers.UpSampling2D(4, interpolation="bilinear")(aspp_module(s4, 256))
    x = layers.Concatenate()([x, aspp])
    x = conv_bn_elu(x, 256, 3)
    x = layers.Dropout(0.1)(x)
    x = layers.Conv2D(2, 3, padding="same")(x)
    out = layers.Activation("softmax")(layers.UpSampling2D(4, interpolation="bilinear")(x))
    return tf.keras.Model(inputs, out, name="ED_CNN_Paper2")


def conv_w(w):          # keras (kh, kw, in, out) -> torch (out, in, kh, kw)
    return np.ascontiguousarray(np.transpose(w, (3, 2, 0, 1)))


def main(src: str, dst: str) -> None:
    import torch
    from geoint.modules.medium_resolution.change_detection.preprocessing.snow_mask import build_snow_model

    k = build_keras()
    k.load_weights(src)
    kw = {l.name: l.get_weights() for l in k.layers}
    state = {}

    def conv(prefix, name, bias=True):
        w = kw[name]
        state[prefix + ".weight"] = torch.from_numpy(conv_w(w[0]))
        if bias:
            state[prefix + ".bias"] = torch.from_numpy(w[1])

    def bn(prefix, name):
        g, b, m, v = kw[name]
        state.update({prefix + ".weight": torch.from_numpy(g), prefix + ".bias": torch.from_numpy(b),
                      prefix + ".running_mean": torch.from_numpy(m), prefix + ".running_var": torch.from_numpy(v)})

    conv("conv1_conv", "conv1_conv"); bn("conv1_bn", "conv1_bn")
    for si, blocks in zip(range(2, 6), (3, 4, 6, 3)):
        for b in range(1, blocks + 1):
            for j in (0, 1, 2, 3):
                if j == 0 and b != 1:
                    continue
                conv(f"blocks.conv{si}_block{b}.c{j}", f"conv{si}_block{b}_{j}_conv")
                bn(f"blocks.conv{si}_block{b}.b{j}", f"conv{si}_block{b}_{j}_bn")
    # decoder layers carry Keras' auto names; they are numbered in creation order (see build_keras)
    for prefix, ci, bi in (("c5", "", ""), ("c4", "_1", "_1"), ("c3", "_2", "_2"), ("c1", "_3", "_3"), ("aspp_1x1", "_4", "_4"), ("aspp_r6", "_5", "_5"),
                           ("aspp_r12", "_6", "_6"), ("aspp_r18", "_7", "_7"), ("aspp_project", "_8", "_9"), ("head", "_9", "_10")):
        conv(prefix + ".conv", "conv2d" + ci, bias=False)
        bn(prefix + ".bn", "batch_normalization" + bi)
    d = kw["dense"]
    state["aspp_gap_dense.weight"] = torch.from_numpy(np.ascontiguousarray(d[0].T))
    state["aspp_gap_dense.bias"] = torch.from_numpy(d[1])
    bn("aspp_gap_bn", "batch_normalization_8")
    conv("classifier", "conv2d_10")

    model = build_snow_model()
    missing = model.load_state_dict({kk: v.float() for kk, v in state.items()}, strict=False)
    bad = [x for x in missing.missing_keys if not x.endswith("num_batches_tracked")] + list(missing.unexpected_keys)
    if bad:
        raise SystemExit(f"weight mapping incomplete: {bad}")
    model.eval()

    import tensorflow as tf
    rng = np.random.RandomState(0)
    x = (rng.rand(2, 256, 256, 3) * 255).astype("float32")
    y_keras = k.predict(tf.keras.applications.resnet50.preprocess_input(x.copy()), verbose=0)
    bgr = x[..., ::-1] - np.array([103.939, 116.779, 123.68], dtype="float32")
    with torch.no_grad():
        y_torch = torch.softmax(model(torch.from_numpy(np.ascontiguousarray(bgr)).permute(0, 3, 1, 2)), dim=1).permute(0, 2, 3, 1).numpy()
    diff = float(np.abs(y_keras - y_torch).max())
    print(f"max |keras - torch| softmax difference: {diff:.3e}")
    if diff > 1e-4:
        raise SystemExit("PyTorch port does not match the Keras model; nothing written")

    out = Path(dst)
    out.parent.mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256(Path(src).read_bytes()).hexdigest()
    torch.save({"model_state_dict": model.state_dict(), "arch": "ED-CNN (ResNet50 + ASPP), 2 classes: 0 background, 1 snow",
                "source_file": Path(src).name, "source_sha256": sha, "port_max_abs_diff": diff, "input": "RGB 256x256, keras resnet50 caffe preprocessing"}, out)
    print("wrote", out, out.stat().st_size, "bytes")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
