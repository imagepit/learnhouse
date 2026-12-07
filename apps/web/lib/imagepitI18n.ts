// IMAGEPIT: 上流の locales/*.json を改変せず、独自翻訳キーをオーバーレイ適用するモジュール。
import type { i18n as I18nInstance } from 'i18next';
import imagepitEn from '../locales/imagepit/en.json';

const IMAGEPIT_LOCALE_LOADERS: Record<string, () => Promise<{ default: Record<string, unknown> }>> = {
  ja: () => import('../locales/imagepit/ja.json'),
  fr: () => import('../locales/imagepit/fr.json'),
};

/** 初期バンドルの英語リソースに IMAGEPIT 独自キーをディープマージする。 */
export function applyImagepitBaseLocale(instance: I18nInstance): void {
  instance.addResourceBundle('en', 'common', imagepitEn, true, true);
}

/** 遅延ロードした言語リソースに IMAGEPIT 独自キーをディープマージする。 */
export async function applyImagepitLocale(instance: I18nInstance, code: string): Promise<void> {
  const loader = IMAGEPIT_LOCALE_LOADERS[code];
  if (!loader) return;
  try {
    const mod = await loader();
    instance.addResourceBundle(code, 'common', mod.default, true, true);
  } catch (e) {
    console.warn(`Failed to load IMAGEPIT locale overlay: ${code}`, e);
  }
}
