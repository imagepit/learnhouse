import asyncio
import importlib
import logging
import os
import time
from dataclasses import dataclass, field
from functools import cache
from time import time as _package_now

from fastapi import FastAPI, Request
from sqlalchemy import event, inspect, select
from sqlalchemy import exc as sa_exc
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session as SASession
from sqlmodel import Session, SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from config.config import get_learnhouse_config

# IMAGEPIT: 負荷計測用DB接続取得時間計測（CORE-233）を別モジュールへ分離
from src.core.events.imagepit_db_metrics import (
    configure_db_metrics_pool,
    open_measured_db_session,
)
from src.db.courses.activities import Activity
from src.db.courses.assignments import Assignment, AssignmentTask
from src.db.courses.blocks import Block
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.chapters import Chapter
from src.db.courses.course_chapters import CourseChapter
from src.db.courses.courses import Course
from src.db.courses.imagepit_completion import CourseCompletionRule
from src.db.courses.peer_reviews import AssignmentPeerReviewSettings
from src.db.courses.translations import (
    ActivityTranslation,
    ChapterTranslation,
    CourseTranslation,
)


def import_all_models():
    # List of directories to scan for models
    model_configs = [
        {'base_dir': 'src/db', 'base_module_path': 'src.db'},
        {'base_dir': 'ee/db', 'base_module_path': 'ee.db'}
    ]

    for config in model_configs:
        base_dir = config['base_dir']
        base_module_path = config['base_module_path']

        if not os.path.exists(base_dir):
            continue

        # Recursively walk through the base directory
        for root, dirs, files in os.walk(base_dir):
            # Filter out __init__.py and non-Python files
            module_files = [f for f in files if f.endswith('.py') and f != '__init__.py']

            # Calculate the module's base path from its directory structure
            path_diff = os.path.relpath(root, base_dir)
            if path_diff == '.':
                current_module_base = base_module_path
            else:
                current_module_base = f"{base_module_path}.{path_diff.replace(os.sep, '.')}"

            # Dynamically import each module
            for file_name in module_files:
                module_name = file_name[:-3]  # Remove the '.py' extension
                full_module_path = f"{current_module_base}.{module_name}"
                try:
                    importlib.import_module(full_module_path)
                except Exception as e:
                    logging.error(f"Failed to import model {full_module_path}: {e}")

# Import all models before creating engine
import_all_models()

learnhouse_config = get_learnhouse_config()

# Check if we're in test mode
is_testing = os.getenv("TESTING", "false").lower() == "true"

if is_testing:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        echo=False,
        hide_parameters=True,
    )
else:
    from src.core.db_driver import (
        PSYCOPG,
        async_connect_args,
        async_database_url,
        db_driver,
        ping,
        warn_if_server_timezone_not_utc,
    )

    # LEARNHOUSE_DB_DRIVER picks asyncpg (default) or psycopg 3, whatever
    # driver the connection string names. See src/core/db_driver.py for why
    # psycopg is faster behind a transaction-mode pooler.
    _driver = db_driver()
    sql_url = async_database_url(
        str(learnhouse_config.database_config.sql_connection_string),  # type: ignore
        _driver,
    )

    # Both drivers are configured so no named prepared statement outlives its
    # query: PgBouncer/Supavisor in transaction mode hands consecutive
    # transactions to different backends, where a named statement is either
    # missing or already taken by another client.
    _connect_args = async_connect_args(_driver)

    # Detect connection poolers (Supavisor, PgBouncer) to use a smaller
    # client-side pool so we don't overwhelm the pooler's upstream limit.
    is_pooled = (
        "pooler.supabase" in sql_url
        or ":6543/" in sql_url
        or ":6432/" in sql_url
        or "pgbouncer" in sql_url.lower()
        or os.getenv("LEARNHOUSE_PGBOUNCER", "").lower() in ("1", "true", "yes")
    )

    # Pre-ping is done by hand below: only for connections that sat idle.
    if is_pooled:
        engine_kwargs = dict(
            pool_pre_ping=False,
            pool_size=5,
            max_overflow=10,
            pool_recycle=1800,
            pool_timeout=30,
            connect_args=_connect_args,
        )
        logging.info("DB engine (%s): detected connection pooler, using small client-side pool.", _driver)
    else:
        engine_kwargs = dict(
            pool_pre_ping=False,
            pool_size=20,
            max_overflow=10,
            pool_recycle=300,
            pool_timeout=30,
            connect_args=_connect_args,
        )

    # IMAGEPIT: 負荷計測有効時のみ MeasuredAsyncPool を設定（CORE-233）
    configure_db_metrics_pool(engine_kwargs)
    # Package payloads can include private material in failed SQL parameters.
    engine = create_async_engine(sql_url, echo=False, hide_parameters=True, **engine_kwargs)  # type: ignore

    if _driver == PSYCOPG:

        @event.listens_for(engine.sync_engine, "connect")
        def check_server_timezone(dbapi_connection, connection_record):
            warn_if_server_timezone_not_utc(dbapi_connection)

    _PING_AFTER_IDLE_SECONDS = float(os.getenv("LEARNHOUSE_DB_PING_AFTER_IDLE_SECONDS", "10"))

    @event.listens_for(engine.sync_engine, "checkin")
    def receive_checkin(dbapi_connection, connection_record):
        connection_record.info["checked_in_at"] = time.monotonic()

    # SQLAlchemy's pool_pre_ping pings on every checkout, and on asyncpg a ping
    # is BEGIN + a prepared ";" + ROLLBACK: four round trips to the database
    # before each request does any work (on psycopg one autocommit SELECT 1).
    # A connection that was in use a moment ago is alive, so only ping the ones
    # that sat idle long enough for the pooler or a database restart to have
    # dropped them. A failed ping raises
    # InvalidatePoolError: the pool hands out a fresh connection and recycles
    # the others, exactly like pool_pre_ping.
    @event.listens_for(engine.sync_engine, "checkout")
    def ping_if_idle(dbapi_connection, connection_record, connection_proxy):
        checked_in_at = connection_record.info.get("checked_in_at")
        if checked_in_at is None or time.monotonic() - checked_in_at < _PING_AFTER_IDLE_SECONDS:
            return
        try:
            ping(engine.dialect, dbapi_connection, _driver)
        except Exception as error:
            raise sa_exc.InvalidatePoolError() from error


_async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


def _register_cache_invalidation_hooks():
    """
    Automatically invalidate the org Redis cache when Organization or
    OrganizationConfig rows are inserted, updated, or deleted.

    Uses mapper-level events (after_insert/after_update/after_delete) which
    fire per-object DURING the flush via the underlying sync session layer.
    Slugs/ids are collected per-session, then the actual Redis invalidation
    runs after_commit (so we only invalidate on successful transactions).
    """
    from sqlalchemy import event as sa_event, inspect as sa_inspect
    from src.db.organizations import Organization
    from src.db.organization_config import OrganizationConfig

    def _ensure_set(session):
        if not hasattr(session, '_org_slugs_to_invalidate'):
            session._org_slugs_to_invalidate = set()
        return session._org_slugs_to_invalidate

    def _ensure_org_config_ids(session):
        if not hasattr(session, '_org_config_ids_to_invalidate'):
            session._org_config_ids_to_invalidate = set()
        return session._org_config_ids_to_invalidate

    # ── Mapper-level events: fire per-object during flush ──

    @sa_event.listens_for(Organization, "after_insert")
    def _org_after_insert(mapper, connection, target):
        session = Session.object_session(target)
        if session and target.slug:
            _ensure_set(session).add(target.slug)

    @sa_event.listens_for(Organization, "after_update")
    def _org_after_update(mapper, connection, target):
        session = Session.object_session(target)
        if not session:
            return
        if target.slug:
            _ensure_set(session).add(target.slug)
        try:
            history = sa_inspect(target).attrs.slug.history
            for old_slug in (history.deleted or []):
                _ensure_set(session).add(old_slug)
        except Exception:
            logging.debug("Could not inspect slug history for org %s", target.id, exc_info=True)

    @sa_event.listens_for(Organization, "after_delete")
    def _org_after_delete(mapper, connection, target):
        session = Session.object_session(target)
        if session and target.slug:
            _ensure_set(session).add(target.slug)

    def _orgconfig_changed(mapper, connection, target):
        session = Session.object_session(target)
        if not session or not target.org_id:
            return
        _ensure_org_config_ids(session).add(target.org_id)

        # The org-by-slug cache carries the whole config blob, so a config write
        # has to bust it too. The identity map is only a shortcut: a request that
        # updates OrganizationConfig without ever loading its Organization (the
        # org-policy endpoints do exactly that) gets a miss here, and a miss is a
        # None, not an exception. Falling back only on exception therefore left
        # the slug cache holding the pre-write config until its TTL expired, and
        # the dashboard, refetching immediately after a save, cached that stale
        # copy for another five minutes and showed the old values back.
        slug = None
        try:
            key = sa_inspect(Organization).identity_key_from_primary_key(
                (target.org_id,)
            )
            org = session.identity_map.get(key)
            if org and org.slug:
                slug = org.slug
        except Exception:
            logging.debug(
                "Identity-map lookup failed for org_id=%s", target.org_id, exc_info=True
            )

        if slug is None:
            try:
                from sqlalchemy import text as sa_text
                row = connection.execute(
                    sa_text("SELECT slug FROM organization WHERE id = :oid"),
                    {"oid": target.org_id},
                ).first()
                if row and row[0]:
                    slug = row[0]
            except Exception:
                logging.debug("Could not look up org slug for config org_id=%s", target.org_id, exc_info=True)

        if slug:
            _ensure_set(session).add(slug)

    sa_event.listen(OrganizationConfig, "after_insert", _orgconfig_changed)
    sa_event.listen(OrganizationConfig, "after_update", _orgconfig_changed)
    sa_event.listen(OrganizationConfig, "after_delete", _orgconfig_changed)

    # ── Course cache invalidation: bust course list cache on changes ──
    from src.db.courses.courses import Course

    def _ensure_course_uuids(session):
        if not hasattr(session, '_course_uuids_to_invalidate'):
            session._course_uuids_to_invalidate = set()
        return session._course_uuids_to_invalidate

    def _course_changed(mapper, connection, target):
        session = Session.object_session(target)
        if not session:
            return
        if target.course_uuid:
            _ensure_course_uuids(session).add(target.course_uuid)
        if not target.org_id:
            return
        try:
            key = sa_inspect(Organization).identity_key_from_primary_key(
                (target.org_id,)
            )
            org = session.identity_map.get(key)
            if org and org.slug:
                _ensure_set(session).add(org.slug)
        except Exception:
            try:
                from sqlalchemy import text as sa_text
                row = connection.execute(
                    sa_text("SELECT slug FROM organization WHERE id = :oid"),
                    {"oid": target.org_id},
                ).first()
                if row and row[0]:
                    _ensure_set(session).add(row[0])
            except Exception:
                logging.debug("Could not look up org slug for course org_id=%s", target.org_id, exc_info=True)

    sa_event.listen(Course, "after_insert", _course_changed)
    sa_event.listen(Course, "after_update", _course_changed)
    sa_event.listen(Course, "after_delete", _course_changed)

    # ── Activity/Chapter/ChapterActivity changes also invalidate course meta ──
    from src.db.courses.activities import Activity
    from src.db.courses.chapters import Chapter
    from src.db.courses.chapter_activities import ChapterActivity

    def _course_child_changed(mapper, connection, target):
        session = Session.object_session(target)
        if not session or not getattr(target, 'course_id', None):
            return
        try:
            course_key = sa_inspect(Course).identity_key_from_primary_key(
                (target.course_id,)
            )
            course = session.identity_map.get(course_key)
            if course and course.course_uuid:
                _ensure_course_uuids(session).add(course.course_uuid)
                return
        except Exception:
            logging.debug("Could not look up course UUID from identity map for course_id=%s", target.course_id, exc_info=True)
        try:
            from sqlalchemy import text as sa_text
            row = connection.execute(
                sa_text("SELECT course_uuid FROM course WHERE id = :cid"),
                {"cid": target.course_id},
            ).first()
            if row and row[0]:
                _ensure_course_uuids(session).add(row[0])
        except Exception:
            logging.debug("Could not query course UUID for course_id=%s", target.course_id, exc_info=True)

    for model in (Activity, Chapter, ChapterActivity):
        sa_event.listen(model, "after_insert", _course_child_changed)
        sa_event.listen(model, "after_update", _course_child_changed)
        sa_event.listen(model, "after_delete", _course_child_changed)

    # ── Session-level events: run after transaction completes ──
    # These fire on the underlying sync Session that AsyncSession wraps.

    @sa_event.listens_for(Session, "after_commit")
    def _on_after_commit(session):
        slugs = getattr(session, '_org_slugs_to_invalidate', None)
        course_uuids = getattr(session, '_course_uuids_to_invalidate', None)
        org_config_ids = getattr(session, '_org_config_ids_to_invalidate', None)
        try:
            if slugs:
                from src.services.orgs.cache import invalidate_org_cache
                from src.services.courses.cache import invalidate_courses_cache
                for slug in slugs:
                    invalidate_org_cache(slug)
                    invalidate_courses_cache(slug)
            if org_config_ids:
                from src.services.orgs.cache import invalidate_org_config_cache
                for org_id in org_config_ids:
                    invalidate_org_config_cache(org_id)
            if course_uuids:
                from src.services.courses.cache import invalidate_course_meta_cache
                for uuid in course_uuids:
                    invalidate_course_meta_cache(uuid)
        except Exception:
            logging.warning("Cache invalidation after commit failed", exc_info=True)
        finally:
            session._org_slugs_to_invalidate = set()
            session._course_uuids_to_invalidate = set()
            session._org_config_ids_to_invalidate = set()

    @sa_event.listens_for(Session, "after_rollback")
    def _on_after_rollback(session):
        session._org_slugs_to_invalidate = set()
        session._course_uuids_to_invalidate = set()
        session._org_config_ids_to_invalidate = set()

if not is_testing:
    try:
        _register_cache_invalidation_hooks()
    except Exception:
        logging.warning("Failed to register cache invalidation hooks", exc_info=True)

# Not a cache hook, so it runs under tests too: editing a course's content
# moves the course's update_date.
from src.core.events.content_dates import register_content_date_hooks  # noqa: E402

register_content_date_hooks()


@dataclass
class _PackageChanges:
    courses: set[int] = field(default_factory=set)
    was_published: dict[int, bool] = field(default_factory=dict)
    origins: dict[int, str] = field(default_factory=dict)


_PACKAGE_CHANGES = "package_changes"
_PACKAGE_MODELS = (
    Course, Chapter, Activity, Block, Assignment, AssignmentTask, AssignmentPeerReviewSettings,
    CourseChapter, ChapterActivity, CourseCompletionRule, CourseTranslation, ChapterTranslation, ActivityTranslation,
)
_PACKAGE_TABLES = {model.__table__.name: model for model in _PACKAGE_MODELS}
_PACKAGE_HOOKS_REGISTERED = globals().get("_PACKAGE_HOOKS_REGISTERED", False)


@cache
def _package_fields():
    from src.services.courses.transfer import package_export

    return {
        Course: (*package_export._COURSE, "org_id"),
        Chapter: (*package_export._CHAPTER, "org_id", "course_id"),
        Activity: (*package_export._ACTIVITY, "extra_metadata", "org_id", "course_id"),
        Block: (*package_export._BLOCK, "activity_id", "org_id", "course_id"),
        Assignment: (*package_export._ASSIGNMENT, "activity_id", "org_id", "course_id"),
        AssignmentTask: (*package_export._TASK, "activity_id", "assignment_id", "org_id", "course_id"),
        AssignmentPeerReviewSettings: (*package_export._PEER, "org_id", "assignment_id"),
        CourseChapter: ("course_id", "chapter_id", "org_id", "order"),
        ChapterActivity: ("course_id", "chapter_id", "activity_id", "org_id", "order"),
        CourseCompletionRule: ("course_id", "required_assignment_uuids"),
        CourseTranslation: (*package_export._LANGUAGE, "org_id", "course_id"),
        ChapterTranslation: ("name", "description", "status", "translated_by", "locale", "chapter_id", "org_id", "course_id"),
        ActivityTranslation: (
            "name", "content", "extra", "status", "translated_by", "locale", "activity_id", "org_id", "course_id",
        ),
    }


def _package_changes(session: SASession) -> _PackageChanges:
    transaction = session.get_nested_transaction() or session.get_transaction()
    return session.info.setdefault(_PACKAGE_CHANGES, {}).setdefault(transaction, _PackageChanges())


def note_package_edit(session: SASession, course_id: int, *, origin: str) -> None:
    """Set the save intent for the current authoring transaction."""
    if session.in_transaction():
        changes = _package_changes(session)
        if origin == "edit":
            changes.courses.add(course_id)
        changes.origins[course_id] = origin


def _package_before_flush(session, flush_context, instances) -> None:
    if session.info.get("package_restore"):
        return
    for row in session.dirty:
        if isinstance(row, Course) and inspect(row).attrs.published.history.has_changes():
            changes = _package_changes(session)
            if row.id not in changes.was_published:
                value = session.scalar(select(Course.published).where(Course.id == row.id))
                changes.was_published[row.id] = bool(value)


def _package_after_flush(session, flush_context) -> None:
    if session.info.get("package_restore"):
        return
    for row in session.new.union(session.dirty).union(session.deleted):
        model = type(row)
        if model not in _PACKAGE_MODELS:
            continue
        fields = _package_fields()[model]
        state = inspect(row)
        if row in session.dirty and not any(state.attrs[key].history.has_changes() for key in fields):
            continue
        if model is Course:
            if row not in session.deleted:
                changes = _package_changes(session)
                changes.courses.add(row.id)
                if row in session.new:
                    changes.was_published.setdefault(row.id, False)
        elif model is AssignmentPeerReviewSettings:
            assignment_ids = [row.assignment_id, *state.attrs.assignment_id.history.deleted]
            course_ids = session.scalars(select(Assignment.course_id).where(Assignment.id.in_(assignment_ids)))
            _package_changes(session).courses.update(course_ids)
        else:
            course_ids = [row.course_id, *state.attrs.course_id.history.deleted]
            _package_changes(session).courses.update(course_id for course_id in course_ids if course_id is not None)


def _package_bulk_query(model):
    table = model.__table__
    if model is Course:
        return select(table.c.id, table.c.id.label("course_id"), table.c.published)
    if model is AssignmentPeerReviewSettings:
        return select(table.c.id, Assignment.course_id).join(Assignment, Assignment.id == table.c.assignment_id)
    # The completion rule is keyed by course_id itself.
    key = table.primary_key.columns.values()[0]
    return select(key.label("id"), table.c.course_id)


def _package_bulk_write(state):
    session = state.session
    stmt = state.statement
    table = getattr(stmt, "table", None)
    model = _PACKAGE_TABLES.get(getattr(table, "name", None))
    if model is None or session.info.get("package_restore"):
        return None

    parameters = state.parameters or {}
    mappings = parameters if isinstance(parameters, list) else [parameters]
    assignments = getattr(stmt, "_values", None) or dict(getattr(stmt, "_ordered_values", None) or ())
    assigned = {getattr(key, "key", key) for key in assignments}
    changed_fields = assigned.union(*(mapping.keys() for mapping in mappings))
    if state.is_update and not set(_package_fields()[model]).intersection(changed_fields):
        return None
    if state.is_orm_statement and session.autoflush and state.execution_options.get("autoflush", True):
        session.flush()
    connection = session.connection()
    target = _package_bulk_query(model)
    key = model.__table__.primary_key.columns.values()[0]
    before = []
    if state.is_update or state.is_delete:
        if stmt.whereclause is not None:
            target = target.where(stmt.whereclause)
        by_primary_key = state.is_update and state.is_orm_statement and isinstance(parameters, list)
        for mapping in mappings:
            query = target.where(key == mapping[key.key]) if by_primary_key and key.key in mapping else target
            before.extend(connection.execute(query, mapping).all())

    result = state.invoke_statement()
    targets = _package_changes(session)
    targets.courses.update(row.course_id for row in before if row.course_id is not None)
    if model is Course:
        for row in before:
            targets.was_published.setdefault(row.course_id, row.published)

    if state.is_insert:
        # Gather course keys from ORM executemany, SQL values and Core multi-row
        # values without consuming the caller's DML result.
        fixed = {getattr(key, "key", key): getattr(value, "value", None) for key, value in assignments.items()}
        rows = [fixed | mapping for mapping in mappings]
        for group in stmt._multi_values:
            # ORM inserts can use mapped columns as keys even for string input.
            for row in group:
                values = row.items() if isinstance(row, dict) else zip(model.__table__.columns, row, strict=False)
                rows.append({getattr(key, "key", key): value for key, value in values})
        if model is Course:
            ids = [row["id"] for row in rows if row.get("id") is not None]
            uuids = [row["course_uuid"] for row in rows if row.get("course_uuid") is not None]
            courses = set(ids) | set(connection.scalars(select(Course.id).where(Course.course_uuid.in_(uuids))))
            targets.courses.update(courses)
            for course_id in courses:
                targets.was_published.setdefault(course_id, False)
        elif model is AssignmentPeerReviewSettings:
            assignments = [row["assignment_id"] for row in rows if row.get("assignment_id") is not None]
            targets.courses.update(connection.scalars(select(Assignment.course_id).where(Assignment.id.in_(assignments))))
        else:
            targets.courses.update(row["course_id"] for row in rows if row.get("course_id") is not None)
    elif state.is_update and model is not Course and {"course_id", "assignment_id"} & changed_fields:
        rows = connection.execute(_package_bulk_query(model).where(key.in_({row.id for row in before})))
        targets.courses.update(row.course_id for row in rows if row.course_id is not None)
    return result


def _package_before_commit(session: SASession) -> None:
    if session.in_nested_transaction() or session.info.get("package_restore"):
        return
    # Read-only commits and writes to unrelated tables need no package queries.
    # Flush tracked edits first to include pending changes alongside prior flushes.
    if not session.info.get(_PACKAGE_CHANGES) and not any(
        type(row) in _PACKAGE_MODELS for row in session.new.union(session.dirty).union(session.deleted)
    ):
        return
    session.flush()
    changes = _package_changes(session)
    from src.services.courses.package_jobs import capture

    now = _package_now()
    rows = session.execute(
        select(Course.id, Course.org_id).where(Course.id.in_(changes.courses)).order_by(Course.id)
    )
    for course_id, org_id in rows:
        noted = changes.origins.get(course_id)
        publishing = changes.was_published.get(course_id) is False
        # Publishing and named versions save at once. Every other edit waits for a quiet period.
        capture(session, org_id=org_id, course_id=course_id, origin="publish" if publishing else noted or "edit",
                now=now, deferred=not publishing and noted != "edit")


def _package_after_commit(session: SASession) -> None:
    # A released savepoint contributes work to its parent. A rolled-back one
    # is discarded by after_transaction_end.
    nested = session.get_nested_transaction()
    changes = session.info.get(_PACKAGE_CHANGES, {})
    if nested in changes and nested is not None:
        child = changes[nested]
        parent = changes.setdefault(nested.parent, _PackageChanges())
        parent.courses.update(child.courses)
        for course_id, published in child.was_published.items():
            parent.was_published.setdefault(course_id, published)
        parent.origins.update(child.origins)


def _package_transaction_end(session, transaction) -> None:
    if transaction.parent is None:
        session.info.pop(_PACKAGE_CHANGES, None)
    else:
        session.info.get(_PACKAGE_CHANGES, {}).pop(transaction, None)


def register_package_hooks() -> None:
    """Install once for the sync layer shared by ordinary and async sessions."""
    global _PACKAGE_HOOKS_REGISTERED
    if _PACKAGE_HOOKS_REGISTERED:
        return
    _PACKAGE_HOOKS_REGISTERED = True
    event.listen(SASession, "before_flush", _package_before_flush)
    event.listen(SASession, "after_flush", _package_after_flush)
    event.listen(SASession, "do_orm_execute", _package_bulk_write)
    event.listen(SASession, "before_commit", _package_before_commit)
    event.listen(SASession, "after_commit", _package_after_commit)
    event.listen(SASession, "after_transaction_end", _package_transaction_end)


register_package_hooks()


# A saturated connection pooler ("max clients reached in session mode"), a
# rolling database restart or a brief network blip are all transient: the pod
# just needs to try again in a moment. Failing the boot instead turns a
# seconds-long blip into a crash loop, and every restart opens a fresh batch of
# connections against the pooler that is already out of clients; the outage
# feeds itself. Retry those, but keep failing fast on permanent errors
# (bad password, unknown database) where retrying only delays the real signal.
_STARTUP_CONNECT_ATTEMPTS = int(os.getenv("LEARNHOUSE_DB_STARTUP_ATTEMPTS", "5"))
_STARTUP_CONNECT_BACKOFF_SECONDS = 2.0
_PERMANENT_CONNECT_ERROR_MARKERS = (
    "password authentication failed",
    "role \"",
    "does not exist",
    "no pg_hba.conf entry",
    "permission denied",
)


def _is_transient_connect_error(exc: BaseException) -> bool:
    message = str(exc).lower()
    return not any(marker in message for marker in _PERMANENT_CONNECT_ERROR_MARKERS)


async def _bootstrap_schema():
    # The normal path: migrate (or bootstrap) the schema under a lock, in a
    # worker thread since Alembic is synchronous. See src/core/migrations.py.
    if not is_testing:
        from src.core.migrations import auto_migrate_enabled, ensure_schema

        if auto_migrate_enabled():
            await asyncio.to_thread(ensure_schema)
            return
        logging.info("LEARNHOUSE_AUTO_MIGRATE is off; only creating missing tables")

    async with engine.begin() as conn:
        # Enable pgvector extension for vector similarity search (optional; used by the RAG feature)
        try:
            from sqlalchemy import text
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        except Exception as e:
            logging.warning(
                "pgvector extension not available; RAG features will be disabled. "
                "Install pgvector on your PostgreSQL server to enable course chatbot. "
                "Error: %s", e
            )
        # Create all tables
        if not is_testing:
            await conn.run_sync(SQLModel.metadata.create_all)


async def connect_to_db(app: FastAPI):
    attempts = max(1, _STARTUP_CONNECT_ATTEMPTS)
    for attempt in range(1, attempts + 1):
        try:
            await _bootstrap_schema()
            break
        except Exception as e:
            from src.core.migrations import SchemaMigrationError

            # A failed migration is not a blip: retrying only delays the
            # crash that keeps this release from serving on the old schema.
            if attempt >= attempts or isinstance(e, SchemaMigrationError) or not _is_transient_connect_error(e):
                raise
            delay = _STARTUP_CONNECT_BACKOFF_SECONDS * attempt
            logging.warning(
                "Database not reachable on startup (attempt %s/%s), retrying in %ss: %s",
                attempt, attempts, delay, e,
            )
            # Drop whatever half-open connections the failed attempt left in the
            # pool so the retry doesn't hand them straight back to us.
            try:
                await engine.dispose()
            except Exception:
                logging.debug("Engine dispose before retry failed", exc_info=True)
            await asyncio.sleep(delay)

    app.db_engine = engine  # type: ignore
    logging.info("LearnHouse database has been started.")


async def get_db_session(request: Request = None) -> AsyncSession:  # type: ignore[override]
    # IMAGEPIT: 負荷計測用コンテキスト設定を imagepit_db_metrics へ委譲（CORE-233）
    async for session in open_measured_db_session(_async_session_factory, request):
        yield session


async def close_database(app: FastAPI):
    db_engine = getattr(app, "db_engine", None)
    if db_engine is not None and hasattr(db_engine, "dispose"):
        await db_engine.dispose()
    logging.info("LearnHouse has been shut down.")
    return app
