import { marketingLocale } from '@/features/marketing/seo';
import { VerificationPage, verificationMetadata } from '@/features/verification/page-shell';

type Props = { searchParams: Promise<{ lang?: string | string[] }> };

export async function generateMetadata({ searchParams }: Props) {
  return verificationMetadata(await marketingLocale((await searchParams).lang), false);
}

export default async function Page({ searchParams }: Props) {
  return <VerificationPage locale={await marketingLocale((await searchParams).lang)}/>;
}
