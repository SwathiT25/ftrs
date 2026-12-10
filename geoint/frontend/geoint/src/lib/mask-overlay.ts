/** Turn a binary PNG mask into a transparent colored overlay for MapLibre. */

function hexToRgb(hex: string): [number, number, number] {
  const value = Number.parseInt(hex.replace("#", ""), 16);
  return [(value >> 16) & 0xff, (value >> 8) & 0xff, value & 0xff];
}

export async function recolorMaskToColor(
  pngBytes: Uint8Array,
  color: string,
  alpha = 230,
): Promise<Uint8Array | null> {
  try {
    const bitmap = await createImageBitmap(
      new Blob([pngBytes as BlobPart], { type: "image/png" }),
    );
    const canvas = document.createElement("canvas");
    canvas.width = bitmap.width;
    canvas.height = bitmap.height;
    const context = canvas.getContext("2d");
    if (!context) {
      bitmap.close();
      return null;
    }
    context.drawImage(bitmap, 0, 0);
    bitmap.close();
    const image = context.getImageData(0, 0, canvas.width, canvas.height);
    const [red, green, blue] = hexToRgb(color);
    for (let index = 0; index < image.data.length; index += 4) {
      const set = image.data[index] > 127;
      image.data[index] = red;
      image.data[index + 1] = green;
      image.data[index + 2] = blue;
      image.data[index + 3] = set ? alpha : 0;
    }
    context.putImageData(image, 0, 0);
    const output = await new Promise<Blob | null>((resolve) =>
      canvas.toBlob(resolve, "image/png"),
    );
    return output ? new Uint8Array(await output.arrayBuffer()) : null;
  } catch (error) {
    console.warn("Could not recolor mask overlay.", error);
    return null;
  }
}
