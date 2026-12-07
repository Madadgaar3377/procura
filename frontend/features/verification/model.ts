/** Public document verification: code handling and copy (English and Arabic). */

export type VerificationStatus = 'valid' | 'superseded' | 'revoked';
export type VerificationResult = {
  status: VerificationStatus;
  document_type: 'rfq' | 'quotation';
  public_reference: string;
  verification_code: string;
  issued_at: string;
  revision: number;
  issuing_platform: string;
  revoked_at?: string | null;
  superseded_at?: string | null;
  integrity_check_available: boolean;
};
export type IntegrityResult = 'match' | 'no_match' | 'unavailable';

const LOOKALIKES: Record<string, string> = { '0': 'O', '1': 'I', '8': 'B' };

/**
 * Canonical 32-character code from typed text, a pasted code or a pasted verification link.
 * Returns null when the input cannot be a code, so nothing is sent for obvious typos.
 */
export function normalizeCode(raw: string): string | null {
  let value = (raw || '').trim();
  if (!value || value.length > 300) return null;
  const fromLink = value.match(/\/verify\/([^/?#\s]+)/i);
  if (fromLink) value = decodeURIComponent(fromLink[1]);
  value = value.replace(/[\s\-_.]/g, '').toUpperCase().replace(/[018]/g, char => LOOKALIKES[char]);
  return /^[A-Z2-7]{32}$/.test(value) ? value : null;
}

/** "ABCD-EFGH-…" groups of four, as printed on documents. */
export const displayCode = (code: string) => code.replace(/(.{4})(?=.)/g, '$1-');

/** SHA-256 of a local file using Web Crypto. The file itself is never uploaded. */
export async function sha256Hex(file: Blob): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
}

export const MAX_PDF_BYTES = 50 * 1024 * 1024;

export const copy = {
  en: {
    eyebrow: 'Document verification',
    title: 'Verify a document',
    lead: 'Confirm that an RFQ or quotation was issued through Procumaterial. Enter the verification code printed on the document, or scan its QR code.',
    codeLabel: 'Verification code',
    codeHint: '32 characters, printed at the end of the document as XXXX-XXXX-…. You can also paste the verification link.',
    placeholder: 'XXXX-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX',
    submit: 'Verify document',
    checking: 'Checking…',
    invalidFormat: 'This does not look like a verification code. Check the 32 characters printed on the document.',
    rateLimited: 'Too many checks from your network. Please wait a minute and try again.',
    failed: 'Verification is temporarily unavailable. Please try again shortly.',
    retry: 'Try again',
    notFoundTitle: 'No matching document',
    notFoundBody: 'No document issued through Procumaterial matches this code. It may be mistyped, or the document was not issued through Procumaterial. Do not rely on a document whose code cannot be verified.',
    statusTitle: { valid: 'Authentic document reference', superseded: 'Superseded revision', revoked: 'Revoked document' },
    statusBody: {
      valid: 'This code matches a document officially issued through Procumaterial.',
      superseded: 'This code was issued through Procumaterial, but a newer revision of the document has since been issued. Ask the issuer for the current revision.',
      revoked: 'This document was issued through Procumaterial but has since been revoked. Do not rely on it.',
    },
    caution: 'A valid code confirms the document reference only. It does not prove that every detail in the copy you hold is unchanged. To confirm the file itself, use “Check PDF integrity” below.',
    fields: {
      type: 'Document type', reference: 'Document reference', revision: 'Revision', issued: 'Issued on', code: 'Verification code',
      platform: 'Issued through', revoked: 'Revoked on', superseded: 'Superseded on',
    },
    types: { rfq: 'Request for Quotation (RFQ)', quotation: 'Quotation' },
    integrityTitle: 'Check PDF integrity',
    integrityLead: 'Select the PDF you received. Its fingerprint (SHA-256) is calculated on your device and compared with the fingerprint registered when the document was issued.',
    integrityPrivacy: 'Your PDF never leaves this device. Only its fingerprint is sent.',
    choose: 'Select PDF',
    computing: 'Calculating fingerprint…',
    fileTooLarge: 'This file is too large to check (maximum 50 MB).',
    notPdf: 'Select a PDF file.',
    noCrypto: 'Your browser cannot calculate file fingerprints on this page. Open it over HTTPS in an up-to-date browser.',
    integrity: {
      match: ['Exact original PDF confirmed', 'This file is byte-for-byte identical to a PDF issued through Procumaterial for this verification code.'],
      no_match: ['Modified or unrecognized PDF', 'This file does not match any PDF registered for this verification code. It may have been edited, re-saved, printed and scanned, or created elsewhere. Treat its contents with caution and request an original copy from the issuer.'],
      unavailable: ['Integrity check not available', 'This document was registered before PDF fingerprints were recorded. The reference is genuine, but the file content cannot be compared. Ask the issuer for a newly issued PDF.'],
    },
    fingerprint: 'Fingerprint',
    file: 'File',
    privacyTitle: 'Privacy protected',
    privacyBody: 'Verification shows only the document type, reference, revision, issue date and status. Prices, quantities, materials, company names, contacts and attachments are never shown.',
    another: 'Verify another document',
  },
  ar: {
    eyebrow: 'التحقق من المستندات',
    title: 'التحقق من مستند',
    lead: 'تأكد من أن طلب عرض السعر أو عرض السعر صادر عبر Procumaterial. أدخل رمز التحقق المطبوع على المستند أو امسح رمز QR.',
    codeLabel: 'رمز التحقق',
    codeHint: '32 حرفاً مطبوعة في نهاية المستند بالشكل XXXX-XXXX-…. يمكنك أيضاً لصق رابط التحقق.',
    placeholder: 'XXXX-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX',
    submit: 'تحقق من المستند',
    checking: 'جارٍ التحقق…',
    invalidFormat: 'هذا لا يبدو رمز تحقق. راجع الأحرف الـ 32 المطبوعة على المستند.',
    rateLimited: 'عدد كبير من محاولات التحقق من شبكتك. يرجى الانتظار دقيقة ثم المحاولة مجدداً.',
    failed: 'خدمة التحقق غير متاحة مؤقتاً. يرجى المحاولة بعد قليل.',
    retry: 'إعادة المحاولة',
    notFoundTitle: 'لا يوجد مستند مطابق',
    notFoundBody: 'لا يطابق هذا الرمز أي مستند صادر عبر Procumaterial. قد يكون الرمز مكتوباً بشكل خاطئ أو أن المستند لم يصدر عبر Procumaterial. لا تعتمد على مستند لا يمكن التحقق من رمزه.',
    statusTitle: { valid: 'مرجع مستند أصلي', superseded: 'مراجعة مستبدلة', revoked: 'مستند ملغى' },
    statusBody: {
      valid: 'يطابق هذا الرمز مستنداً صادراً رسمياً عبر Procumaterial.',
      superseded: 'صدر هذا الرمز عبر Procumaterial، لكن صدرت لاحقاً مراجعة أحدث من المستند. اطلب من الجهة المصدرة المراجعة الحالية.',
      revoked: 'صدر هذا المستند عبر Procumaterial ثم أُلغي. لا تعتمد عليه.',
    },
    caution: 'يؤكد الرمز الصحيح مرجع المستند فقط، ولا يثبت أن كل التفاصيل في النسخة التي لديك لم تتغير. للتحقق من الملف نفسه استخدم «فحص سلامة ملف PDF» أدناه.',
    fields: {
      type: 'نوع المستند', reference: 'مرجع المستند', revision: 'المراجعة', issued: 'تاريخ الإصدار', code: 'رمز التحقق',
      platform: 'صادر عبر', revoked: 'تاريخ الإلغاء', superseded: 'تاريخ الاستبدال',
    },
    types: { rfq: 'طلب عرض سعر', quotation: 'عرض سعر' },
    integrityTitle: 'فحص سلامة ملف PDF',
    integrityLead: 'اختر ملف PDF الذي استلمته. تُحسب بصمته (SHA-256) على جهازك وتُقارن بالبصمة المسجلة عند إصدار المستند.',
    integrityPrivacy: 'لا يغادر ملف PDF جهازك. تُرسل البصمة فقط.',
    choose: 'اختر ملف PDF',
    computing: 'جارٍ حساب البصمة…',
    fileTooLarge: 'الملف أكبر من أن يُفحص (الحد الأقصى 50 ميجابايت).',
    notPdf: 'اختر ملف PDF.',
    noCrypto: 'لا يمكن لمتصفحك حساب بصمة الملف في هذه الصفحة. افتحها عبر HTTPS في متصفح حديث.',
    integrity: {
      match: ['تم تأكيد ملف PDF الأصلي تماماً', 'هذا الملف مطابق بايتاً ببايت لملف PDF صادر عبر Procumaterial لرمز التحقق هذا.'],
      no_match: ['ملف PDF معدّل أو غير معروف', 'لا يطابق هذا الملف أي ملف PDF مسجل لرمز التحقق هذا. ربما عُدّل أو أُعيد حفظه أو طُبع ثم مُسح ضوئياً أو أُنشئ في مكان آخر. تعامل مع محتواه بحذر واطلب نسخة أصلية من الجهة المصدرة.'],
      unavailable: ['فحص السلامة غير متاح', 'سُجّل هذا المستند قبل بدء تسجيل بصمات ملفات PDF. المرجع أصلي، لكن لا يمكن مقارنة محتوى الملف. اطلب من الجهة المصدرة ملف PDF صادراً حديثاً.'],
    },
    fingerprint: 'البصمة',
    file: 'الملف',
    privacyTitle: 'الخصوصية محمية',
    privacyBody: 'يعرض التحقق نوع المستند ومرجعه والمراجعة وتاريخ الإصدار والحالة فقط. لا تُعرض الأسعار أو الكميات أو المواد أو أسماء الشركات أو جهات الاتصال أو المرفقات مطلقاً.',
    another: 'التحقق من مستند آخر',
  },
} as const;
export type VerifyLocale = keyof typeof copy;
