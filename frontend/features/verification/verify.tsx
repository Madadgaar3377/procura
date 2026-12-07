"use client";

import { useEffect, useId, useRef, useState, type ChangeEvent, type FormEvent } from 'react';
import { useRouter } from 'next/navigation';
import {
  IconAlertTriangle, IconCircleCheck, IconCircleX, IconFileTypePdf, IconHistory, IconLock, IconRefresh, IconSearch,
  IconShieldCheck, IconUpload,
} from '@tabler/icons-react';
import { apiUrl } from '@/lib/api/client';
import {
  copy, displayCode, MAX_PDF_BYTES, normalizeCode, sha256Hex,
  type IntegrityResult, type VerificationResult, type VerifyLocale,
} from './model';
import styles from './verify.module.css';

export type Lookup =
  | { kind: 'idle' }
  | { kind: 'loading' }
  | { kind: 'found'; data: VerificationResult; code: string }
  | { kind: 'not_found' }
  | { kind: 'error'; message: string; code: string };

type Integrity =
  | { kind: 'idle' }
  | { kind: 'working'; file: string }
  | { kind: 'done'; file: string; hash: string; result: IntegrityResult }
  | { kind: 'error'; message: string };

const publicRequest: RequestInit = { credentials: 'omit', cache: 'no-store', referrerPolicy: 'no-referrer' };

function formatDate(value: string | null | undefined, arabic: boolean) {
  if (!value) return '—';
  return new Intl.DateTimeFormat(arabic ? 'ar-SA-u-ca-gregory' : 'en-GB',
    { dateStyle: 'long', timeStyle: 'short', timeZone: 'Asia/Riyadh' }).format(new Date(value));
}

function IntegrityCheck({ code, available, locale }: { code: string; available: boolean; locale: VerifyLocale }) {
  const c = copy[locale];
  const inputId = useId();
  const [state, setState] = useState<Integrity>({ kind: 'idle' });
  const choose = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    if (file.type !== 'application/pdf' && !/\.pdf$/i.test(file.name)) { setState({ kind: 'error', message: c.notPdf }); return; }
    if (file.size > MAX_PDF_BYTES) { setState({ kind: 'error', message: c.fileTooLarge }); return; }
    if (typeof crypto === 'undefined' || !crypto.subtle) { setState({ kind: 'error', message: c.noCrypto }); return; }
    setState({ kind: 'working', file: file.name });
    try {
      const hash = await sha256Hex(file);
      // Only the fingerprint is sent; the PDF stays on this device.
      const response = await fetch(apiUrl(`public/documents/verify/${code}/integrity`), {
        ...publicRequest, method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sha256: hash }),
      });
      if (response.status === 429) { setState({ kind: 'error', message: c.rateLimited }); return; }
      if (!response.ok) { setState({ kind: 'error', message: c.failed }); return; }
      const body = await response.json() as { integrity: IntegrityResult };
      setState({ kind: 'done', file: file.name, hash, result: body.integrity });
    } catch {
      setState({ kind: 'error', message: c.failed });
    }
  };
  const tone = state.kind === 'done' ? (state.result === 'match' ? 'positive' : state.result === 'no_match' ? 'negative' : 'neutral') : 'neutral';
  const Icon = state.kind === 'done' ? (state.result === 'match' ? IconCircleCheck : state.result === 'no_match' ? IconCircleX : IconAlertTriangle) : IconAlertTriangle;
  return <section className={styles.integrity} aria-labelledby={`${inputId}-title`}>
    <div className={styles.integrityHead}>
      <IconFileTypePdf size={22} aria-hidden="true"/>
      <div>
        <h3 id={`${inputId}-title`}>{c.integrityTitle}</h3>
        <p>{available ? c.integrityLead : c.integrity.unavailable[1]}</p>
      </div>
    </div>
    {available && <>
      <label htmlFor={inputId} className={styles.secondary} data-busy={state.kind === 'working'}>
        <IconUpload size={17} aria-hidden="true"/>{state.kind === 'working' ? c.computing : c.choose}
      </label>
      <input id={inputId} type="file" accept="application/pdf,.pdf" className={styles.fileInput} onChange={choose} disabled={state.kind === 'working'}/>
      <p className={styles.small}><IconLock size={14} aria-hidden="true"/>{c.integrityPrivacy}</p>
    </>}
    <div aria-live="polite">
      {state.kind === 'error' && <p className={styles.inlineError} role="alert">{state.message}</p>}
      {state.kind === 'done' && <div className={styles.integrityResult} data-tone={tone}>
        <Icon size={22} aria-hidden="true"/>
        <div>
          <strong>{c.integrity[state.result][0]}</strong>
          <p>{c.integrity[state.result][1]}</p>
          <dl>
            <div><dt>{c.file}</dt><dd dir="auto">{state.file}</dd></div>
            <div><dt>{c.fingerprint}</dt><dd dir="ltr" className={styles.mono}>{state.hash.slice(0, 16)}…{state.hash.slice(-8)}</dd></div>
          </dl>
        </div>
      </div>}
    </div>
  </section>;
}

export function Result({ lookup, locale, onRetry }: { lookup: Lookup; locale: VerifyLocale; onRetry: (code: string) => void }) {
  const c = copy[locale];
  const arabic = locale === 'ar';
  const heading = useRef<HTMLHeadingElement | null>(null);
  useEffect(() => { if (lookup.kind === 'found' || lookup.kind === 'not_found') heading.current?.focus(); }, [lookup.kind]);
  if (lookup.kind === 'idle') return null;
  if (lookup.kind === 'loading') return <div className={styles.skeleton} aria-busy="true" aria-label={c.checking}><span/><span/><span/><span/></div>;
  if (lookup.kind === 'error') return <div className={styles.result} data-tone="neutral" role="alert">
    <div className={styles.resultHead}><IconAlertTriangle size={26} aria-hidden="true"/><div><p>{lookup.message}</p></div></div>
    <button type="button" className={styles.secondary} onClick={() => onRetry(lookup.code)}><IconRefresh size={16} aria-hidden="true"/>{c.retry}</button>
  </div>;
  if (lookup.kind === 'not_found') return <div className={styles.result} data-tone="negative">
    <div className={styles.resultHead}><IconCircleX size={28} aria-hidden="true"/>
      <div><h2 ref={heading} tabIndex={-1}>{c.notFoundTitle}</h2><p>{c.notFoundBody}</p></div></div>
  </div>;
  const { data } = lookup;
  const tone = data.status === 'valid' ? 'positive' : data.status === 'superseded' ? 'warning' : 'negative';
  const Icon = data.status === 'valid' ? IconCircleCheck : data.status === 'superseded' ? IconHistory : IconCircleX;
  return <div className={styles.result} data-tone={tone}>
    <div className={styles.resultHead}>
      <Icon size={28} aria-hidden="true"/>
      <div><h2 ref={heading} tabIndex={-1}>{c.statusTitle[data.status]}</h2><p>{c.statusBody[data.status]}</p></div>
    </div>
    <dl className={styles.facts}>
      <div><dt>{c.fields.type}</dt><dd>{c.types[data.document_type]}</dd></div>
      <div><dt>{c.fields.reference}</dt><dd dir="ltr" className={styles.mono}>{data.public_reference}</dd></div>
      <div><dt>{c.fields.revision}</dt><dd>{data.revision}</dd></div>
      <div><dt>{c.fields.issued}</dt><dd>{formatDate(data.issued_at, arabic)}</dd></div>
      {data.status === 'revoked' && <div><dt>{c.fields.revoked}</dt><dd>{formatDate(data.revoked_at, arabic)}</dd></div>}
      {data.status === 'superseded' && <div><dt>{c.fields.superseded}</dt><dd>{formatDate(data.superseded_at, arabic)}</dd></div>}
      <div><dt>{c.fields.platform}</dt><dd>{data.issuing_platform}</dd></div>
      <div className={styles.wide}><dt>{c.fields.code}</dt><dd dir="ltr" className={styles.mono}>{data.verification_code}</dd></div>
    </dl>
    {data.status !== 'revoked' && <p className={styles.caution}><IconAlertTriangle size={16} aria-hidden="true"/>{c.caution}</p>}
    <IntegrityCheck code={lookup.code} available={data.integrity_check_available} locale={locale}/>
  </div>;
}

/** Public page body for /verify and /verify/[verificationCode]. No account is needed. */
export function DocumentVerification({ locale, initialCode }: { locale: VerifyLocale; initialCode?: string }) {
  const c = copy[locale];
  const arabic = locale === 'ar';
  const router = useRouter();
  const inputId = useId();
  const field = useRef<HTMLInputElement | null>(null);
  const initial = initialCode ? normalizeCode(initialCode) : null;
  const [value, setValue] = useState(initial ? displayCode(initial) : initialCode || '');
  const [formatError, setFormatError] = useState(false);
  // A malformed link cannot match any document; it is reported without a request.
  const [lookup, setLookup] = useState<Lookup>(!initialCode ? { kind: 'idle' } : initial ? { kind: 'loading' } : { kind: 'not_found' });

  // Pure request: resolves to the next lookup state and never throws.
  const request = async (code: string): Promise<Lookup> => {
    try {
      const response = await fetch(apiUrl(`public/documents/verify/${code}`), publicRequest);
      if (response.status === 404) return { kind: 'not_found' };
      if (response.status === 429) return { kind: 'error', message: c.rateLimited, code };
      if (!response.ok) return { kind: 'error', message: c.failed, code };
      return { kind: 'found', data: await response.json() as VerificationResult, code };
    } catch {
      return { kind: 'error', message: c.failed, code };
    }
  };
  const run = (code: string) => { setLookup({ kind: 'loading' }); void request(code).then(setLookup); };
  useEffect(() => {
    // Code links start in the loading state; a stale response never overwrites a newer one.
    if (!initial) return;
    let active = true;
    void request(initial).then(next => { if (active) setLookup(next); });
    return () => { active = false; };
  }, [initial]); // eslint-disable-line react-hooks/exhaustive-deps

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const code = normalizeCode(value);
    if (!code) { setFormatError(true); field.current?.focus(); return; }
    setFormatError(false);
    if (code === initial) { run(code); return; }
    router.push(`/verify/${code}${arabic ? '?lang=ar' : ''}`);
  };

  return <div className={styles.page}>
    <section className={styles.hero}>
      <div className={styles.container}>
        <span className={styles.eyebrow}><IconShieldCheck size={16} aria-hidden="true"/>{c.eyebrow}</span>
        <h1>{c.title}</h1>
        <p>{c.lead}</p>
      </div>
    </section>
    <section className={styles.container}>
      <div className={styles.layout}>
        <div className={styles.main}>
          <form className={styles.card} onSubmit={submit} noValidate role="search">
            <label htmlFor={inputId} className={styles.label}>{c.codeLabel}</label>
            <div className={styles.inputRow}>
              <input ref={field} id={inputId} value={value} dir="ltr" autoComplete="off" autoCapitalize="characters" spellCheck={false}
                inputMode="text" maxLength={300} placeholder={c.placeholder} aria-invalid={formatError}
                aria-describedby={`${inputId}-hint${formatError ? ` ${inputId}-error` : ''}`}
                onChange={event => { setValue(event.target.value); if (formatError) setFormatError(false); }}/>
              <button type="submit" className={styles.primary} disabled={lookup.kind === 'loading'}>
                <IconSearch size={18} aria-hidden="true"/>{lookup.kind === 'loading' ? c.checking : c.submit}
              </button>
            </div>
            <p id={`${inputId}-hint`} className={styles.small}>{c.codeHint}</p>
            {formatError && <p id={`${inputId}-error`} className={styles.inlineError} role="alert">{c.invalidFormat}</p>}
          </form>
          <div aria-live="polite" className={styles.resultSlot}>
            <Result lookup={lookup} locale={locale} onRetry={run}/>
          </div>
        </div>
        <aside className={styles.aside}>
          <div className={styles.privacy}>
            <IconLock size={20} aria-hidden="true"/>
            <div><h2>{c.privacyTitle}</h2><p>{c.privacyBody}</p></div>
          </div>
        </aside>
      </div>
    </section>
  </div>;
}
