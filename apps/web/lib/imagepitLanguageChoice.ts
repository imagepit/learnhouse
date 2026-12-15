import { changeLanguage } from './i18n'

// Match LanguageSwitcher so OrgLanguageSync respects a learner's explicit choice.
export function chooseInterfaceLanguage(code: string) {
  try {
    localStorage.setItem('i18nextLng_userPicked', '1')
  } catch {
    // Storage can be blocked. Still switch the current page.
  }
  return changeLanguage(code)
}
