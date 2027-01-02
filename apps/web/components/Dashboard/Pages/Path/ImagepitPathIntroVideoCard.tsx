'use client'
import React, { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { CloudArrowUp, Subtitles, Trash, VideoCamera } from '@phosphor-icons/react'
import toast from 'react-hot-toast'
import { useOrg } from '@components/Contexts/OrgContext'
import { Button, SectionCard } from '@components/Dashboard/Shared/DashKit/DashKit'
import ConfirmationModal from '@components/Objects/StyledElements/ConfirmationModal/ConfirmationModal'
import ImagepitPathIntroVideo from '@components/Objects/Paths/ImagepitPathIntroVideo'
import { introFileError } from '@/lib/paths/imagepitIntroVideo'
import { Path, removePathIntroCaptions, removePathIntroVideo, setPathIntroVideo } from '@services/paths/paths'
import { usePathCache } from './usePathSave'

/** IMAGEPIT: add, replace or remove a path's introduction video and its
 * captions. Each action saves at once, like the visibility switches. */
export default function ImagepitPathIntroVideoCard({ path }: { path: Path }) {
  const { t } = useTranslation()
  const org = useOrg() as any
  const { accessToken, store } = usePathCache()
  const [busy, setBusy] = useState(false)
  const videoInput = useRef<HTMLInputElement>(null)
  const captionsInput = useRef<HTMLInputElement>(null)

  const run = async (action: () => Promise<Path>, done: string) => {
    setBusy(true)
    const toastId = toast.loading(t('imagepit.path_intro.saving'))
    try {
      store(await action())
      toast.success(t(`imagepit.path_intro.${done}`), { id: toastId })
    } catch (error: any) {
      const reason = error?.status === 413 ? 'too_large' : error?.status === 415 ? 'invalid_file' : 'failed'
      toast.error(t(`imagepit.path_intro.${reason}`), { id: toastId })
    } finally {
      setBusy(false)
    }
  }

  const pick = (kind: 'video' | 'captions') => (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = '' // Picking the same file again must fire once more.
    if (!file) return
    const error = introFileError(kind, file)
    if (error) {
      toast.error(t(`imagepit.path_intro.${error}`))
      return
    }
    run(() => setPathIntroVideo(path.path_uuid, { [kind]: file }, accessToken), `${kind}_saved`)
  }

  return (
    <SectionCard
      icon={<VideoCamera size={16} />}
      title={t('imagepit.path_intro.title')}
      description={t('imagepit.path_intro.description')}
    >
      <input ref={videoInput} type="file" accept=".mp4,video/mp4" className="hidden" aria-label={t('imagepit.path_intro.title')} onChange={pick('video')} />
      <input ref={captionsInput} type="file" accept=".vtt,text/vtt" className="hidden" aria-label={t('imagepit.path_intro.captions')} onChange={pick('captions')} />
      <div className="space-y-4">
        <ImagepitPathIntroVideo path={path} orgUuid={org?.org_uuid} className="w-full" />
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="secondary" size="sm" disabled={busy} onClick={() => videoInput.current?.click()}>
            <CloudArrowUp size={14} />
            {t(path.intro_video ? 'imagepit.path_intro.replace' : 'imagepit.path_intro.add')}
          </Button>
          {path.intro_video && (
            <ConfirmationModal
              status="warning"
              dialogTitle={t('imagepit.path_intro.remove')}
              confirmationMessage={t('imagepit.path_intro.remove_confirm')}
              confirmationButtonText={t('imagepit.path_intro.remove')}
              functionToExecute={() => run(() => removePathIntroVideo(path.path_uuid, accessToken), 'video_removed')}
              dialogTrigger={
                <Button type="button" variant="secondary" size="sm" disabled={busy}>
                  <Trash size={14} />
                  {t('imagepit.path_intro.remove')}
                </Button>
              }
            />
          )}
        </div>
        {path.intro_video && (
          <div className="border-t border-neutral-100 pt-4">
            <p className="text-sm font-semibold text-neutral-900">{t('imagepit.path_intro.captions')}</p>
            <p className="mt-0.5 text-xs text-neutral-500">{t('imagepit.path_intro.captions_hint')}</p>
            <div className="mt-3 flex flex-wrap gap-2">
              <Button type="button" variant="secondary" size="sm" disabled={busy} onClick={() => captionsInput.current?.click()}>
                <Subtitles size={14} />
                {t(path.intro_video_captions ? 'imagepit.path_intro.captions_replace' : 'imagepit.path_intro.captions_add')}
              </Button>
              {path.intro_video_captions && (
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  disabled={busy}
                  onClick={() => run(() => removePathIntroCaptions(path.path_uuid, accessToken), 'captions_removed')}
                >
                  <Trash size={14} />
                  {t('imagepit.path_intro.captions_remove')}
                </Button>
              )}
            </div>
          </div>
        )}
      </div>
    </SectionCard>
  )
}
