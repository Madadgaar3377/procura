from typing import Any
import logging
import os
from threading import Lock
from time import perf_counter

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from sqlalchemy.pool import StaticPool
from sqlalchemy.engine import make_url
from app.config import get_settings, normalize_database_url

_QUERY_LOCK = Lock()
_QUERY_METRICS: dict[str, Any] = {
    'calls': 0,
    'total_ms': 0.0,
    'max_ms': 0.0,
    'slow_queries': 0,
    'pool_checkouts': 0,
    'pool_timeouts': 0,
    'db_errors': 0,
}


def is_worker_process() -> bool:
    return os.getenv('PROCURA_DB_ROLE', '').strip().lower() == 'worker'


def _effective_pool_limits() -> tuple[int, int]:
    settings = get_settings()
    if is_worker_process():
        return int(settings.worker_db_pool_size), int(settings.worker_db_max_overflow)
    return int(settings.db_pool_size), int(settings.db_max_overflow)


def record_pool_timeout() -> None:
    with _QUERY_LOCK:
        _QUERY_METRICS['pool_timeouts'] += 1
        _QUERY_METRICS['db_errors'] += 1


def record_db_error() -> None:
    with _QUERY_LOCK:
        _QUERY_METRICS['db_errors'] += 1


def query_metrics() -> dict[str, Any]:
    with _QUERY_LOCK:
        return dict(_QUERY_METRICS)


def get_connection_budget() -> dict[str, Any]:
    settings = get_settings()
    api_per_proc = int(settings.db_pool_size) + int(settings.db_max_overflow)
    worker_per_proc = int(settings.worker_db_pool_size) + int(settings.worker_db_max_overflow)
    api_procs = int(settings.db_expected_api_workers)
    bg_procs = int(settings.db_expected_bg_workers)
    pool_size, max_overflow = _effective_pool_limits()
    return {
        'process_role': 'worker' if is_worker_process() else 'api',
        'process_pool_size': pool_size,
        'process_max_overflow': max_overflow,
        'process_max_connections': pool_size + max_overflow,
        'expected_api_workers': api_procs,
        'expected_bg_workers': bg_procs,
        'estimated_total_max_connections': (api_procs * api_per_proc) + (bg_procs * worker_per_proc),
    }


class Base(DeclarativeBase):
    pass


def build_engine(url: str):
    url = normalize_database_url(url)
    parsed = make_url(url)
    if parsed.get_backend_name() == 'postgresql' and parsed.host not in {'127.0.0.1', 'localhost', '::1'}:
        # sslmode=require encrypts traffic but does not verify server identity.
        # Aiven/public CA trust or an explicitly configured CA must verify hostname.
        query = dict(parsed.query)
        query['sslmode'] = 'verify-full'
        certificate = get_settings().database_sslrootcert.strip()
        if certificate:
            from pathlib import Path
            ca_path = Path(certificate).expanduser()
            if not ca_path.is_absolute():
                ca_path = Path(__file__).resolve().parents[1] / ca_path
            query['sslrootcert'] = str(ca_path.resolve())
        else:
            query.setdefault('sslrootcert', 'system')
        url = parsed.set(query=query).render_as_string(hide_password=False)
    kwargs: dict[str, Any] = dict(pool_pre_ping=True, hide_parameters=True)
    if url.startswith('sqlite'):
        kwargs['connect_args'] = {'check_same_thread': False}
        if ':memory:' in url:
            kwargs['poolclass'] = StaticPool
    else:
        settings = get_settings()
        pool_size, max_overflow = _effective_pool_limits()
        kwargs.update(
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_timeout=settings.db_pool_timeout,
            pool_recycle=settings.db_pool_recycle,
            connect_args={
                'connect_timeout': settings.database_connect_timeout,
                'options': f'-c lock_timeout={settings.database_lock_timeout_ms} -c statement_timeout={settings.database_statement_timeout_ms} -c idle_in_transaction_session_timeout=30000',
            },
        )
    engine = create_engine(url, **kwargs)

    @event.listens_for(engine, 'checkout')
    def pool_checked_out(dbapi_connection, connection_record, connection_proxy):
        with _QUERY_LOCK:
            _QUERY_METRICS['pool_checkouts'] += 1

    @event.listens_for(engine, 'before_cursor_execute')
    def query_started(conn, cursor, statement, parameters, context, executemany):
        context._procura_started = perf_counter()

    @event.listens_for(engine, 'after_cursor_execute')
    def query_finished(conn, cursor, statement, parameters, context, executemany):
        elapsed = (perf_counter() - context._procura_started) * 1000
        slow_ms = getattr(get_settings(), 'db_slow_query_ms', 1000)
        is_slow = elapsed >= slow_ms
        with _QUERY_LOCK:
            _QUERY_METRICS['calls'] += 1
            _QUERY_METRICS['total_ms'] += elapsed
            _QUERY_METRICS['max_ms'] = max(_QUERY_METRICS['max_ms'], elapsed)
            if is_slow:
                _QUERY_METRICS['slow_queries'] += 1
        # Omit SQL, parameters, connection URLs, and request data.
        if is_slow:
            logging.getLogger(__name__).warning('database_slow_query duration_ms=%.2f', elapsed)
        else:
            logging.getLogger(__name__).debug('database_query duration_ms=%.2f', elapsed)

    if url.startswith('sqlite'):
        @event.listens_for(engine, 'connect')
        def enable_foreign_keys(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute('PRAGMA foreign_keys=ON')
            cursor.close()
    return engine


engine = build_engine(get_settings().database_url)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)

from app.profile_schema import compatible_organization_reads
event.listen(SessionLocal.class_, 'do_orm_execute', compatible_organization_reads)

# Register once for every Session, including standalone import worker sessions.
from app import cache_invalidation  # noqa: E402,F401


def get_pool_status() -> dict[str, Any]:
    """Return live connection pool metrics for diagnostics and observability."""
    pool = engine.pool
    budget = get_connection_budget()
    if hasattr(pool, 'size'):
        return {
            'pool_size': pool.size(),
            'checked_in': pool.checkedin(),
            'checked_out': pool.checkedout(),
            'overflow': pool.overflow(),
            'total_connections': pool.checkedin() + pool.checkedout(),
            'pool_timeout': getattr(get_settings(), 'db_pool_timeout', 10),
            'pool_recycle': getattr(get_settings(), 'db_pool_recycle', 1800),
            'budget': budget,
        }
    return {'pool_type': type(pool).__name__, 'status': 'active', 'budget': budget}


def get_db():
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
