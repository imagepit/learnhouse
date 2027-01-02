// IMAGEPIT: the limits the API enforces (services/paths/imagepit_intro_video.py),
// checked before a long upload starts.
const LIMITS = {
  video: { extension: '.mp4', maxBytes: 100_000_000 },
  captions: { extension: '.vtt', maxBytes: 1_000_000 },
}

/** Why a chosen file can't be used, or null. By extension: browsers often give .vtt no type. */
export function introFileError(
  kind: 'video' | 'captions',
  file: { name: string; size: number }
): 'invalid_file' | 'too_large' | null {
  const { extension, maxBytes } = LIMITS[kind]
  if (!file.name.toLowerCase().endsWith(extension)) return 'invalid_file'
  return file.size > maxBytes ? 'too_large' : null
}
