import { getConfig } from '@services/config/config'
import { safeExternalUrl } from '@services/security/url'

export interface LegalLinks {
  terms: string
  privacy: string
}

function httpsUrl(key: string): string | null {
  const url = safeExternalUrl(getConfig(key))
  return url && new URL(url).protocol === 'https:' ? url : null
}

/**
 * The operator's terms and privacy policy, or null unless both are set to
 * https URLs. Call it while rendering: the browser gets the values at runtime.
 */
export function legalLinks(): LegalLinks | null {
  const terms = httpsUrl('NEXT_PUBLIC_LEARNHOUSE_TERMS_URL')
  const privacy = httpsUrl('NEXT_PUBLIC_LEARNHOUSE_PRIVACY_URL')
  return terms && privacy ? { terms, privacy } : null
}
