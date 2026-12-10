const SIGNATURES = {
  'image/png': bytes => bytes.length >= 24 && bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4e && bytes[3] === 0x47 && bytes[4] === 0x0d && bytes[5] === 0x0a && bytes[6] === 0x1a && bytes[7] === 0x0a && String.fromCharCode(...bytes.slice(12, 16)) === 'IHDR',
  'image/jpeg': bytes => bytes.length >= 4 && bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff && bytes.at(-2) === 0xff && bytes.at(-1) === 0xd9,
  'image/gif': bytes => bytes.length >= 14 && ['GIF87a', 'GIF89a'].includes(String.fromCharCode(...bytes.slice(0, 6))),
  'image/webp': bytes => bytes.length >= 12 && String.fromCharCode(...bytes.slice(0, 4)) === 'RIFF' && String.fromCharCode(...bytes.slice(8, 12)) === 'WEBP' && new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength).getUint32(4, true) + 8 === bytes.length,
}

export const SUPPORTED_RASTER_MIMES = Object.freeze(Object.keys(SIGNATURES))

export function isSupportedRasterFile(file, bytes) {
  if (!file || !SIGNATURES[file.type]) return false
  if (!bytes) return true // MIME is used only for early UI feedback; bytes are checked before reading.
  return SIGNATURES[file.type](bytes)
}

export function isSupportedRasterDataUrl(value) {
  if (typeof value !== 'string') return false
  const match = /^data:(image\/(?:png|jpeg|gif|webp));base64,([A-Za-z0-9+/]+={0,2})$/.exec(value)
  if (!match) return false
  try {
    const raw = atob(match[2])
    if (raw.length > 5 * 1024 * 1024) return false
    const bytes = Uint8Array.from(raw, char => char.charCodeAt(0))
    return Boolean(SIGNATURES[match[1]](bytes))
  } catch {
    return false
  }
}
