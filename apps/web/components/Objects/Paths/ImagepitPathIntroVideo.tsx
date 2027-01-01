'use client'
import React, { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { getPathIntroVideoMediaDirectory, getPathThumbnailMediaDirectory } from '@services/media/media'
import type { Path } from '@services/paths/paths'
import './imagepit-path-intro-video.css'

/** IMAGEPIT: the captions as a blob URL. A cross-origin <track> can't carry the
 * session cookie that members-only paths need. */
function useCaptions(url: string | null) {
  const [loaded, setLoaded] = useState<{ url: string; blobUrl: string } | null>(null)
  useEffect(() => {
    if (!url) return
    let blobUrl: string | null = null
    const controller = new AbortController()
    fetch(url, { credentials: 'include', signal: controller.signal })
      .then((res) => (res.ok ? res.text() : Promise.reject(new Error(res.statusText))))
      .then((vtt) => {
        if (controller.signal.aborted) return
        blobUrl = URL.createObjectURL(new Blob([vtt], { type: 'text/vtt' }))
        setLoaded({ url, blobUrl })
      })
      .catch(() => {}) // The video plays without captions.
    return () => {
      controller.abort()
      if (blobUrl) URL.revokeObjectURL(blobUrl)
    }
  }, [url])
  return loaded && loaded.url === url ? loaded.blobUrl : null
}

/**
 * A path's introduction video in a 16:9 frame that never crops it. It starts
 * with sound when the viewer presses play, so it neither autoplays nor mutes;
 * the path's cover stands in until then.
 */
export default function ImagepitPathIntroVideo({
  path,
  orgUuid,
  className = '',
}: {
  path: Path
  orgUuid: string
  className?: string
}) {
  const { t } = useTranslation()
  const file = (name: string) => getPathIntroVideoMediaDirectory(orgUuid, path.path_uuid, name)
  const captions = useCaptions(path.intro_video_captions ? file(path.intro_video_captions) : null)
  if (!path.intro_video) return null

  return (
    <div className={`imagepit-path-intro-video relative aspect-video overflow-hidden rounded-xl bg-black ring-1 ring-black/5 ${className}`}>
      <video
        // A replaced file needs a fresh player, not the old one's position and tracks.
        key={path.intro_video}
        src={file(path.intro_video)}
        poster={
          path.thumbnail_image ? getPathThumbnailMediaDirectory(orgUuid, path.path_uuid, path.thumbnail_image) : undefined
        }
        aria-label={t('imagepit.path_intro.label', { name: path.name })}
        className="absolute inset-0 h-full w-full bg-black object-contain"
        controls
        playsInline
        preload="metadata"
      >
        {captions && <track key={captions} kind="captions" src={captions} srcLang="ja" label="日本語" default />}
      </video>
    </div>
  )
}
