import { marketingLocale } from '@/features/marketing/seo';
import { VerificationPage, verificationMetadata } from '@/features/verification/page-shell';

type Props = {
  params: Promise<{ verificationCode: string }>;
  searchParams: Promise<{ lang?: string | string[] }>;
};

// Results depend on live status (valid, superseded, revoked) and must never be cached or indexed.
export const dynamic = 'force-dynamic';

export async function generateMetadata({ searchParams }: Props) {
  return verificationMetadata(await marketingLocale((await searchParams).lang), true);
}

export default async function Page({ params, searchParams }: Props) {
  const [{ verificationCode }, { lang }] = await Promise.all([params, searchParams]);
  let code = verificationCode;
  try { code = decodeURIComponent(verificationCode); } catch { /* malformed escapes: validated as an invalid code */ }
  // The raw value is handed to the client, which validates it before any request is made.
  return <VerificationPage locale={await marketingLocale(lang)} code={code.slice(0, 300)}/>;
}
