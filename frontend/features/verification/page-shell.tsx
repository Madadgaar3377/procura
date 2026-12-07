import type { Metadata } from 'next';
import { MarketingHeader } from '@/features/marketing/chrome';
import { MarketingFooterServer } from '@/features/marketing/footer';
import { marketingFont } from '@/features/marketing/fonts';
import { configuredSiteURL } from '@/features/marketing/seo';
import type { MarketingLocale } from '@/features/marketing/chrome-copy';
import { DocumentVerification } from './verify';

const titles = {
  en: ['Verify a Document | Procumaterial', 'Check that an RFQ or quotation was issued through Procumaterial using its verification code. No account needed; no commercial details are shown.'],
  ar: ['التحقق من مستند | Procumaterial', 'تحقق من أن طلب عرض السعر أو عرض السعر صادر عبر Procumaterial باستخدام رمز التحقق. لا حاجة إلى حساب ولا تُعرض أي تفاصيل تجارية.'],
} as const;

/** /verify is a normal public page; individual results are never indexed or cached. */
export function verificationMetadata(locale: MarketingLocale, result: boolean): Metadata {
  const [title, description] = titles[locale];
  const base = configuredSiteURL();
  return {
    title: { absolute: title }, description, metadataBase: base,
    alternates: result ? undefined : {
      canonical: new URL(`/verify${locale === 'ar' ? '?lang=ar' : ''}`, base).href,
      languages: { en: new URL('/verify', base).href, ar: new URL('/verify?lang=ar', base).href },
    },
    robots: result ? { index: false, follow: false, nocache: true, googleBot: { index: false, follow: false, noimageindex: true } } : { index: true, follow: true },
    referrer: 'no-referrer',
  };
}

export function VerificationPage({ locale, code }: { locale: MarketingLocale; code?: string }) {
  return <div className={`procura-marketing ${marketingFont.variable}`} lang={locale} dir={locale === 'ar' ? 'rtl' : 'ltr'} id="top">
    <MarketingHeader locale={locale}/>
    <main id="main-content">
      <DocumentVerification key={code || 'manual'} locale={locale} initialCode={code}/>
    </main>
    <MarketingFooterServer locale={locale}/>
  </div>;
}
