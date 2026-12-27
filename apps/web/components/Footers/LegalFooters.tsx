'use client'
// Shared legal/footer bits, ported from the platform's look.
//
// AuthFooter:    the "By continuing, you agree to the Terms of Service and
//                Privacy Policy." line shown under the auth forms.
// CopyrightFooter: the "© {year} LearnHouse, Inc." line for app surfaces
//                (the apex /home hub, the onboarding page, …).
//
// IMAGEPIT: the links are the operator's own, from the environment. Without
// them nobody is asked to agree to LearnHouse's terms (see lib/imagepitLegal.ts).
import React from 'react'
import Link from 'next/link'
import { Trans, useTranslation } from 'react-i18next'
import { legalLinks } from '@/lib/imagepitLegal'

export function AuthFooter({ className = '' }: { className?: string }) {
  const { t } = useTranslation()
  const links = legalLinks()
  if (!links) return null
  const link = 'text-neutral-500 underline-offset-2 hover:text-neutral-800 hover:underline transition-colors'
  return (
    <div className={`pb-6 pt-4 text-center px-4 sm:px-8 ${className}`}>
      <p className="text-xs text-neutral-400 leading-relaxed">
        <Trans
          t={t}
          i18nKey="imagepit.legal.agreement"
          components={{
            terms: <Link href={links.terms} target="_blank" rel="noopener noreferrer" className={link} />,
            privacy: <Link href={links.privacy} target="_blank" rel="noopener noreferrer" className={link} />,
          }}
        />
      </p>
    </div>
  )
}

export function CopyrightFooter({
  year,
  className = '',
  tone = 'light',
}: {
  year: number
  className?: string
  // `light` → dark text on light bg; `dark` → light text on dark bg.
  tone?: 'light' | 'dark'
}) {
  const { t } = useTranslation()
  const links = legalLinks()
  const base = tone === 'dark' ? 'text-white/40' : 'text-black/35'
  const link = tone === 'dark' ? 'text-white/60 hover:text-white/80' : 'text-black/55 hover:text-black/75'
  return (
    <footer className={`w-full py-6 px-6 ${className}`}>
      <div className="flex flex-col sm:flex-row items-center justify-center gap-x-5 gap-y-2 text-[13px] font-medium">
        <p className={base}>
          {t('common.copyright', { defaultValue: '© {{year}} LearnHouse, Inc.', year })}
        </p>
        {links && (
          <nav className="flex items-center gap-x-5">
            <Link
              href={links.terms}
              target="_blank"
              rel="noopener noreferrer"
              className={`${link} transition-colors`}
            >
              {t('auth.terms_of_service', { defaultValue: 'Terms of Service' })}
            </Link>
            <Link
              href={links.privacy}
              target="_blank"
              rel="noopener noreferrer"
              className={`${link} transition-colors`}
            >
              {t('auth.privacy_policy', { defaultValue: 'Privacy Policy' })}
            </Link>
          </nav>
        )}
      </div>
    </footer>
  )
}
