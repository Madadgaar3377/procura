"use client";

import Link from 'next/link';
import { useCallback, useEffect, useState } from 'react';
import {
  IconAlertCircle,
  IconArrowLeft,
  IconArrowRight,
  IconBolt,
  IconBuildingBridge,
  IconCalendar,
  IconChevronLeft,
  IconChevronRight,
  IconClipboardList,
  IconClock,
  IconFileDescription,
  IconListDetails,
  IconMapPin,
  IconPackage,
  IconRefresh,
  IconSearch,
  IconSettings,
  IconX,
} from '@tabler/icons-react';
import { useLocaleCore } from '@/lib/locale-core';
import { MarketingHeader } from '@/features/marketing/chrome';
import { MarketingFooterServer } from '@/features/marketing/footer';
import { marketingFont } from '@/features/marketing/fonts';
import styles from './open-rfqs.module.css';

type Opportunity = {
  reference: string;
  title: string;
  city: string;
  published_at: string | null;
  deadline: string;
  item_count: number;
  disciplines?: string[];
  categories?: string[];
  categories_ar?: string[];
  material_summary?: string;
  closing_soon?: boolean;
};

type Results = {
  items: Opportunity[];
  total: number;
  page: number;
  limit: number;
};

type Stats = {
  total_open_rfqs: number;
  open_rfq_items: number;
  disciplines: {
    civil?: number;
    electrical?: number;
    mechanical?: number;
  };
};

const API_BASE = '/api/backend/public/rfqs';

export default function OpenRFQsPage() {
  const { arabic } = useLocaleCore();
  const locale = arabic ? 'ar' : 'en';
  const t = (en: string, ar: string) => (arabic ? ar : en);

  const [data, setData] = useState<Results | null>(null);
  const [listLoading, setListLoading] = useState(true);
  const [listError, setListError] = useState(false);

  const [stats, setStats] = useState<Stats | null>(null);
  const [statsLoading, setStatsLoading] = useState(true);
  const [statsError, setStatsError] = useState(false);

  const [query, setQuery] = useState('');
  const [term, setTerm] = useState('');
  const [page, setPage] = useState(1);
  const [discipline, setDiscipline] = useState('');
  const [sort, setSort] = useState<'newest' | 'closing_soon'>('newest');

  useEffect(() => {
    const timer = setTimeout(() => setTerm(query.trim()), 250);
    return () => clearTimeout(timer);
  }, [query]);

  const loadStats = useCallback(async () => {
    setStatsLoading(true);
    setStatsError(false);
    try {
      const res = await fetch(`${API_BASE}/stats`);
      if (!res.ok) throw new Error('Failed to load stats');
      const json = (await res.json()) as Stats;
      setStats(json);
    } catch {
      setStats(null);
      setStatsError(true);
    } finally {
      setStatsLoading(false);
    }
  }, []);

  const loadListings = useCallback(async () => {
    setListLoading(true);
    setListError(false);
    try {
      const params = new URLSearchParams({
        page: String(page),
        limit: '20',
        sort,
      });
      if (term) params.set('q', term);
      if (discipline) params.set('discipline', discipline);
      const res = await fetch(`${API_BASE}?${params}`);
      if (!res.ok) throw new Error('Failed to load listings');
      const json = (await res.json()) as Results;
      setData(json);
    } catch {
      setData(null);
      setListError(true);
    } finally {
      setListLoading(false);
    }
  }, [page, term, discipline, sort]);

  useEffect(() => {
    void loadStats();
  }, [loadStats]);

  useEffect(() => {
    void loadListings();
  }, [loadListings]);

  const totalPages = data ? Math.max(1, Math.ceil(data.total / data.limit)) : 1;
  const hasFilters = Boolean(term || discipline);
  const DirArrow = arabic ? IconArrowLeft : IconArrowRight;
  const PrevIcon = arabic ? IconChevronRight : IconChevronLeft;
  const NextIcon = arabic ? IconChevronLeft : IconChevronRight;

  const statCards = [
    {
      key: 'open',
      label: t('Open RFQs', 'الطلبات المفتوحة'),
      sub: t('Active opportunities', 'فرص نشطة'),
      value: stats?.total_open_rfqs,
      icon: IconFileDescription,
    },
    {
      key: 'items',
      label: t('Open RFQ Items', 'بنود الطلبات'),
      sub: t('Material line items', 'بنود المواد'),
      value: stats?.open_rfq_items,
      icon: IconListDetails,
    },
    {
      key: 'civil',
      label: t('Civil', 'مدني'),
      sub: t('Civil RFQs', 'طلبات مدنية'),
      value: stats?.disciplines?.civil,
      icon: IconBuildingBridge,
    },
    {
      key: 'electrical',
      label: t('Electrical', 'كهربائي'),
      sub: t('Electrical RFQs', 'طلبات كهربائية'),
      value: stats?.disciplines?.electrical,
      icon: IconBolt,
    },
    {
      key: 'mechanical',
      label: t('Mechanical', 'ميكانيكي'),
      sub: t('Mechanical RFQs', 'طلبات ميكانيكية'),
      value: stats?.disciplines?.mechanical,
      icon: IconSettings,
    },
  ];

  const disciplines = [
    { value: '', label: t('All disciplines', 'كل التخصصات') },
    { value: 'Civil', label: t('Civil', 'مدني') },
    { value: 'Electrical', label: t('Electrical', 'كهربائي') },
    { value: 'Mechanical', label: t('Mechanical', 'ميكانيكي') },
  ];

  return (
    <div
      className={`procura-marketing ${marketingFont.variable} ${styles.page}`}
      lang={locale}
      dir={arabic ? 'rtl' : 'ltr'}
    >
      <MarketingHeader locale={locale} />

      <main className={styles.main}>
        {/* 1. Hero Section */}
        <section className={styles.hero}>
          <div className={`${styles.container} ${styles.heroInner}`}>
            <div className={styles.heroCopy}>
              <span className={styles.eyebrow}>
                <i className={styles.eyebrowLine} aria-hidden="true" />
                {t('SUPPLIER OPPORTUNITIES', 'فرص الموردين')}
              </span>
              <h1 className={styles.heroTitle}>
                {t('Find Your Next Business Opportunity', 'اكتشف فرصتك التجارية التالية')}
              </h1>
              <p className={styles.heroDescription}>
                {t(
                  'Explore active procurement requirements from Saudi businesses and submit competitive quotations through your supplier account.',
                  'استكشف متطلبات الشراء النشطة من الشركات السعودية وقدّم عروض أسعار تنافسية عبر حساب المورد الخاص بك.',
                )}
              </p>
            </div>
            <div className={styles.heroVisual} aria-hidden="true">
              <IconClipboardList size={38} stroke={1.6} />
            </div>
          </div>
        </section>

        <div className={`${styles.container} ${styles.content}`}>
          {/* 2. Statistics Cards */}
          <section aria-label={t('RFQ statistics', 'إحصائيات طلبات الأسعار')}>
            {statsError ? (
              <div className={styles.statsError} role="alert">
                <span>
                  {t(
                    'Unable to load live RFQ statistics right now.',
                    'تعذر تحميل إحصائيات الطلبات المباشرة حالياً.',
                  )}
                </span>
                <button type="button" className={styles.secondaryBtn} onClick={() => void loadStats()}>
                  <IconRefresh size={16} />
                  {t('Retry', 'إعادة المحاولة')}
                </button>
              </div>
            ) : (
              <div className={styles.statsGrid}>
                {statCards.map((card) => {
                  const Icon = card.icon;
                  return (
                    <article className={styles.statCard} key={card.key}>
                      <div className={styles.statTop}>
                        <span className={styles.statLabel}>{card.label}</span>
                        <span className={styles.statIcon} aria-hidden="true">
                          <Icon size={18} />
                        </span>
                      </div>
                      {statsLoading ? (
                        <div className={styles.statSkeleton} aria-hidden="true" />
                      ) : (
                        <div className={styles.statValue}>{card.value ?? 0}</div>
                      )}
                      <span className={styles.statSub}>{card.sub}</span>
                    </article>
                  );
                })}
              </div>
            )}
          </section>

          {/* 3. Search and Filters */}
          <section className={styles.filterPanel} aria-label={t('Search and filter RFQs', 'البحث وتصفية الطلبات')}>
            <div className={styles.searchWrap}>
              <IconSearch size={18} className={styles.searchIcon} aria-hidden="true" />
              <input
                type="search"
                className={styles.searchInput}
                aria-label={t('Search RFQs', 'ابحث في الطلبات')}
                value={query}
                onChange={(e) => {
                  setQuery(e.target.value);
                  setPage(1);
                }}
                placeholder={t(
                  'Search RFQ reference, title or material description',
                  'ابحث برقم المرجع أو العنوان أو وصف المادة',
                )}
              />
              {query && (
                <button
                  type="button"
                  className={styles.clearBtn}
                  aria-label={t('Clear search', 'مسح البحث')}
                  onClick={() => {
                    setQuery('');
                    setTerm('');
                    setPage(1);
                  }}
                >
                  <IconX size={16} />
                </button>
              )}
            </div>

            <div className={styles.filterGroup}>
              <div className={styles.pills} role="group" aria-label={t('Discipline filter', 'تصفية حسب التخصص')}>
                {disciplines.map((d) => (
                  <button
                    key={d.value}
                    type="button"
                    className={styles.pill}
                    aria-pressed={discipline === d.value}
                    onClick={() => {
                      setDiscipline(d.value);
                      setPage(1);
                    }}
                  >
                    {d.label}
                  </button>
                ))}
              </div>

              <select
                className={styles.sortSelect}
                aria-label={t('Sort RFQs', 'ترتيب الطلبات')}
                value={sort}
                onChange={(e) => {
                  setSort(e.target.value as 'newest' | 'closing_soon');
                  setPage(1);
                }}
              >
                <option value="newest">{t('Newest first', 'الأحدث أولاً')}</option>
                <option value="closing_soon">{t('Closing soon', 'يغلق قريباً')}</option>
              </select>
            </div>
          </section>

          {/* 4. RFQ Listings / Loading / Error / Empty State */}
          {listLoading ? (
            <div className={styles.rfqGrid} aria-busy="true" aria-label={t('Loading RFQs', 'جاري تحميل الطلبات')}>
              {Array.from({ length: 4 }, (_, i) => (
                <div className={styles.skeletonCard} key={i} />
              ))}
            </div>
          ) : listError ? (
            <div className={styles.stateBox} role="alert">
              <div className={`${styles.stateIcon} ${styles.errorIcon}`} aria-hidden="true">
                <IconAlertCircle size={28} />
              </div>
              <h2 className={styles.stateTitle}>
                {t('Unable to Load Open RFQs', 'تعذر تحميل طلبات عروض الأسعار المفتوحة')}
              </h2>
              <p className={styles.stateDesc}>
                {t(
                  'We could not reach the procurement service right now. Please try again.',
                  'تعذر الاتصال بخدمة المشتريات حالياً. يرجى المحاولة مرة أخرى.',
                )}
              </p>
              <div className={styles.stateActions}>
                <button type="button" className={styles.quoteBtn} onClick={() => void loadListings()}>
                  <IconRefresh size={16} />
                  {t('Retry', 'إعادة المحاولة')}
                </button>
              </div>
            </div>
          ) : data && data.items.length > 0 ? (
            <>
              <div className={styles.resultsBar}>
                <span>
                  {t(
                    `Showing ${data.items.length} of ${data.total} open RFQs`,
                    `عرض ${data.items.length} من أصل ${data.total} طلب مفتوح`,
                  )}
                </span>
              </div>

              <div className={styles.rfqGrid}>
                {data.items.map((r) => {
                  const categories = arabic ? r.categories_ar || r.categories : r.categories;
                  return (
                    <article className={styles.rfqCard} key={r.reference}>
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
                        <div className={styles.cardHeader}>
                          <span className={styles.refCode}>{r.reference}</span>
                          <span
                            className={`${styles.statusBadge} ${r.closing_soon ? styles.statusSoon : styles.statusOpen}`}
                          >
                            <IconClock size={14} aria-hidden="true" />
                            {r.closing_soon
                              ? t('Closing Soon', 'يغلق قريباً')
                              : t('Open for Quotations', 'مفتوح لاستقبال العروض')}
                          </span>
                        </div>

                        <h2 className={styles.cardTitle}>{r.title}</h2>

                        {((r.disciplines && r.disciplines.length > 0) || (categories && categories.length > 0)) && (
                          <div className={styles.tagRow}>
                            {r.disciplines?.map((disc) => (
                              <span className={styles.tag} key={disc}>
                                {disc}
                              </span>
                            ))}
                            {categories?.map((cat) => (
                              <span className={styles.tag} key={cat}>
                                {cat}
                              </span>
                            ))}
                          </div>
                        )}

                        {r.material_summary && <p className={styles.summary}>{r.material_summary}</p>}

                        <div className={styles.metaGrid}>
                          <div className={styles.metaItem}>
                            <IconMapPin size={15} aria-hidden="true" />
                            <span>{r.city || t('Saudi Arabia', 'المملكة العربية السعودية')}</span>
                          </div>
                          <div className={styles.metaItem}>
                            <IconPackage size={15} aria-hidden="true" />
                            <span>
                              {r.item_count} {t('requested items', 'بنود مطلوبة')}
                            </span>
                          </div>
                          <div className={styles.metaItem}>
                            <IconCalendar size={15} aria-hidden="true" />
                            <span>
                              {t('Published', 'نُشر')}:{' '}
                              {r.published_at ? new Date(r.published_at).toLocaleDateString(locale) : '—'}
                            </span>
                          </div>
                          <div className={styles.metaItem}>
                            <IconClock size={15} aria-hidden="true" />
                            <span>
                              {t('Deadline', 'الموعد النهائي')}: {new Date(r.deadline).toLocaleDateString(locale)}
                            </span>
                          </div>
                        </div>
                      </div>

                      <div className={styles.cardActions}>
                        <Link
                          className={styles.detailsLink}
                          href={`/open-rfqs/${encodeURIComponent(r.reference)}?lang=${locale}`}
                        >
                          {t('View Details', 'عرض التفاصيل')}
                          <DirArrow size={16} aria-hidden="true" />
                        </Link>
                        <Link
                          className={styles.quoteBtn}
                          href={`/register?role=supplier&returnTo=${encodeURIComponent(`/open-rfqs/${r.reference}`)}`}
                        >
                          {t('Submit a Quotation', 'تقديم عرض سعر')}
                        </Link>
                      </div>
                    </article>
                  );
                })}
              </div>

              {/* 5. Pagination */}
              {totalPages > 1 && (
                <nav className={styles.pagination} aria-label={t('Pagination', 'ترقيم الصفحات')}>
                  <button
                    type="button"
                    className={styles.pageBtn}
                    disabled={page <= 1}
                    onClick={() => setPage(page - 1)}
                  >
                    <PrevIcon size={16} aria-hidden="true" />
                    {t('Previous', 'السابق')}
                  </button>
                  <span className={styles.pageInfo}>
                    {t(`Page ${page} of ${totalPages}`, `صفحة ${page} من ${totalPages}`)}
                  </span>
                  <button
                    type="button"
                    className={styles.pageBtn}
                    disabled={page >= totalPages}
                    onClick={() => setPage(page + 1)}
                  >
                    {t('Next', 'التالي')}
                    <NextIcon size={16} aria-hidden="true" />
                  </button>
                </nav>
              )}
            </>
          ) : (
            <div className={styles.stateBox}>
              <div className={styles.stateIcon} aria-hidden="true">
                <IconClipboardList size={28} />
              </div>
              <h2 className={styles.stateTitle}>
                {hasFilters
                  ? t('No Matching RFQs Found', 'لا توجد طلبات مطابقة للبحث')
                  : t('No Open RFQs Right Now', 'لا توجد طلبات عروض أسعار مفتوحة حالياً')}
              </h2>
              <p className={styles.stateDesc}>
                {hasFilters
                  ? t(
                      'Try clearing your search term or selecting a different discipline filter.',
                      'جرّب مسح نص البحث أو اختيار تخصص مختلف.',
                    )
                  : t(
                      'New procurement opportunities will appear here as Saudi businesses publish their requirements. Check back soon or create your supplier account to get started.',
                      'ستظهر فرص المشتريات الجديدة هنا بمجرد نشر الشركات السعودية لمتطلباتها. تحقق لاحقاً أو أنشئ حساب مورد للبدء.',
                    )}
              </p>
              <div className={styles.stateActions}>
                {hasFilters ? (
                  <button
                    type="button"
                    className={styles.quoteBtn}
                    onClick={() => {
                      setQuery('');
                      setTerm('');
                      setDiscipline('');
                      setPage(1);
                    }}
                  >
                    {t('Clear Filters', 'مسح التصفية')}
                  </button>
                ) : (
                  <>
                    <Link className={styles.quoteBtn} href="/register?role=supplier">
                      {t('Register as Supplier', 'التسجيل كمورد')}
                    </Link>
                    <Link className={styles.secondaryBtn} href="/login?returnTo=/open-rfqs">
                      {t('Sign In', 'تسجيل الدخول')}
                    </Link>
                  </>
                )}
              </div>
            </div>
          )}
        </div>
      </main>

      <MarketingFooterServer locale={locale} />
    </div>
  );
}
