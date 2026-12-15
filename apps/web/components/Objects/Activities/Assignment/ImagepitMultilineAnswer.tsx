import { useId, type ComponentPropsWithoutRef } from 'react'
import { useTranslation } from 'react-i18next'
import { SettingRow } from '@/design'
import { cn } from '@/lib/utils'

export function MultilineAnswerSetting({ checked, onChange }: {
  checked: boolean
  onChange: (_checked: boolean) => void
}) {
  const { t } = useTranslation()
  const id = useId()
  return (
    <SettingRow
      title={<label htmlFor={id}>{t('imagepit_multiline.label')}</label>}
      description={t('imagepit_multiline.description')}
      control={
        <input
          id={id}
          type="checkbox"
          className="size-5 cursor-pointer accent-neutral-900"
          checked={checked}
          onChange={event => onChange(event.currentTarget.checked)}
        />
      }
    />
  )
}

export function MultilineAnswer({ className, ...props }: ComponentPropsWithoutRef<'textarea'>) {
  return (
    <textarea
      {...props}
      aria-label={props.placeholder}
      rows={6}
      onFocus={event => event.currentTarget.scrollIntoView({ block: 'nearest', inline: 'nearest' })}
      className={cn(className, 'h-auto md:h-auto min-h-32 resize-y py-3 leading-relaxed',
        'max-md:scroll-mb-[calc(var(--lh-mobile-nav-h)+2rem)]')}
    />
  )
}
