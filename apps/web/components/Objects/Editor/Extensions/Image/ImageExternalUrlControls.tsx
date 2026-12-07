'use client'

import React from 'react'

export interface ImageExternalUrlControlsProps {
  isEditable: boolean
  showUrlInput: boolean
  showAltInput: boolean
  urlValue: string
  altValue: string
  hasImageError: boolean
  labels: {
    imageUrl: string
    useUrl: string
    altText: string
    loadFailed: string
  }
  onUrlChange: (value: string) => void
  onSaveUrl: () => void
  onAltChange: (value: string) => void
}

/**
 * IMAGEPIT: 外部画像URL入力・Outline参照時のaltテキスト編集・読込エラー表示（CORE-232）。
 * 上流の ImageBlockComponent.tsx から切り出し、衝突箇所を最小化する。
 */
export function ImageExternalUrlControls({
  isEditable,
  showUrlInput,
  showAltInput,
  urlValue,
  altValue,
  hasImageError,
  labels,
  onUrlChange,
  onSaveUrl,
  onAltChange,
}: ImageExternalUrlControlsProps) {
  return (
    <>
      {isEditable && showUrlInput && (
        <div className="mt-3 flex flex-wrap items-end gap-2" contentEditable={false}>
          <label className="flex flex-1 flex-col gap-1 text-sm">
            {labels.imageUrl}
            <input
              type="url"
              value={urlValue}
              onChange={(event) => onUrlChange(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter') {
                  event.preventDefault()
                  onSaveUrl()
                }
              }}
              className="rounded-md border border-neutral-300 bg-white px-3 py-2"
            />
          </label>
          <button
            type="button"
            className="rounded-md border border-neutral-300 px-3 py-2 text-sm"
            onClick={onSaveUrl}
          >
            {labels.useUrl}
          </button>
        </div>
      )}
      {isEditable && showAltInput && (
        <label className="mt-3 flex flex-col gap-1 text-sm" contentEditable={false}>
          {labels.altText}
          <input
            value={altValue}
            maxLength={500}
            onChange={(event) => onAltChange(event.target.value)}
            className="rounded-md border border-neutral-300 bg-white px-3 py-2"
          />
        </label>
      )}
      {hasImageError && (
        <p role="status" className="my-3 text-sm text-red-700">
          {labels.loadFailed}
        </p>
      )}
    </>
  )
}
