"""What a learner writes about a day: drafts, sharing and comments.

A draft belongs to its author. Everyone else reads ``shared``, the copy made
when the author shared the day, and is never told whether a draft exists.
None of these texts go to analytics, webhooks, the audit log or the app log.
"""
from collections import defaultdict
from collections.abc import Collection
from contextlib import contextmanager
from datetime import date

from fastapi import HTTPException, Request
from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError, StatementError
from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.db.imagepit_study import (
    StudyCarriedNote,
    StudyComment,
    StudyCommentCreate,
    StudyCommentRead,
    StudyDay,
    StudyJournal,
    StudyJournalRead,
    StudyJournalSave,
    StudyLearnerDay,
    StudyNotes,
    StudyOwnDay,
    StudyPlan,
    StudyRecord,
    StudySharedJournalRead,
)
from src.db.users import User
from src.services.imagepit_study import plans, records
from src.services.imagepit_study.access import followed_groups, is_member, study_date, study_today
from src.services.usergroups.common import aware, require_person, utcnow

REFLECTION = ("learned", "noticed", "tomorrow")


@contextmanager
def _private():
    """Database errors print the values they were sent. Keep these out of the log."""
    try:
        yield
    except StatementError as error:
        error.hide_parameters = True
        raise


def _changed() -> HTTPException:
    return plans.refuse(409, "STUDY_JOURNAL_CHANGED", "This day was saved on another screen. Reload to see it.")


# ── the learner's own days ──────────────────────────────────────────────


async def _own(db: AsyncSession, user_id: int, plan_id: int, day: date) -> StudyJournal | None:
    return (await db.execute(select(StudyJournal).where(
        StudyJournal.user_id == user_id, StudyJournal.plan_ref == plan_id, StudyJournal.study_date == day,
    ))).scalars().first()


def _read_own(journal: StudyJournal, comments: list[StudyCommentRead]) -> StudyJournalRead:
    return StudyJournalRead(
        version=journal.version, draft=journal.draft, updated_on=study_date(journal.updated_at),
        shared=journal.shared, shared_on=study_date(journal.shared_at) if journal.shared else None,
        comments=comments,
    )


async def save_journal(db: AsyncSession, user, plan_id: int, day: date, data: StudyJournalSave) -> StudyJournalRead:
    """Save the caller's draft of a day, and share it when asked to.

    Plans are written until the day is over, reflections from the day on.
    """
    user_id = require_person(user)
    plan = await db.get(StudyPlan, plan_id)
    if plan is None:
        raise HTTPException(404, "Study plan not found")
    if not await is_member(db, user_id, plan.usergroup_id):
        raise HTTPException(403, "Only current members of the group can write here")
    first, last = (await db.execute(
        select(func.min(StudyDay.study_date), func.max(StudyDay.study_date)).where(StudyDay.plan_id == plan_id)
    )).one()
    if not first <= day <= last:
        raise plans.refuse(422, "STUDY_JOURNAL_OUTSIDE", "The day is outside the study plan.", day)
    journal = await _own(db, user_id, plan_id, day)
    if data.version != (journal.version if journal else 0):
        raise _changed()

    saved = StudyNotes(**(journal.draft if journal else {}))
    draft = saved.model_copy(update=data.model_dump(exclude={"version", "share"}, exclude_none=True))
    today = study_today()
    if (day < today and draft.plan != saved.plan) or (
        day > today and any(getattr(draft, name) != getattr(saved, name) for name in REFLECTION)
    ):
        raise plans.refuse(422, "STUDY_JOURNAL_CLOSED", "The training day has changed. Reload and try again.", day)

    now = utcnow()
    values = {"draft": draft.model_dump(), "plan_name": plan.name, "version": data.version + 1, "updated_at": now}
    if data.share:
        values.update(shared=values["draft"], shared_at=now)
    with _private():
        if journal is None:
            db.add(StudyJournal(
                org_id=plan.org_id, user_id=user_id, plan_id=plan_id, plan_ref=plan_id, study_date=day, **values,
            ))
            try:
                await db.flush()
            except IntegrityError:
                await db.rollback()
                raise _changed() from None
        else:
            # The version test in the UPDATE itself decides between simultaneous saves.
            result = await db.execute(
                update(StudyJournal)
                .where(StudyJournal.id == journal.id, StudyJournal.version == data.version).values(**values)
            )
            if result.rowcount != 1:
                await db.rollback()
                raise _changed()
        await db.commit()
    return await _own_day(db, user_id, plan_id, day)


async def unshare_journal(db: AsyncSession, user, plan_id: int, day: date) -> StudyJournalRead:
    """Take a shared day back. The draft and the comments stay with the author."""
    user_id = require_person(user)
    journal = await _own(db, user_id, plan_id, day)
    if journal is None:
        raise HTTPException(404, "Nothing has been written for this day")
    journal.shared = journal.shared_at = None
    await db.commit()
    return await _own_day(db, user_id, plan_id, day)


async def _own_day(db: AsyncSession, user_id: int, plan_id: int, day: date) -> StudyJournalRead:
    journal = await _own(db, user_id, plan_id, day)
    await db.refresh(journal)
    return _read_own(journal, (await _comments(db, [journal.id], user_id))[journal.id])


# ── comments ────────────────────────────────────────────────────────────


async def _comments(db: AsyncSession, journal_ids: Collection[int], reader_id: int) -> dict[int, list[StudyCommentRead]]:
    comments: dict[int, list[StudyCommentRead]] = defaultdict(list)
    for comment, first_name, last_name, username in (await db.execute(
        select(StudyComment, User.first_name, User.last_name, User.username)
        .outerjoin(User, col(User.id) == StudyComment.author_id)
        .where(col(StudyComment.journal_id).in_(journal_ids))
        .order_by(StudyComment.created_at, StudyComment.id)
    )).all():
        comments[comment.journal_id].append(StudyCommentRead(
            id=comment.id, author_name=f"{first_name or ''} {last_name or ''}".strip() or username or "",
            mine=comment.author_id == reader_id, body=comment.body, created_at=aware(comment.created_at),
        ))
    return comments


async def add_comment(
    request: Request, db: AsyncSession, user, learner_id: int, plan_id: int, day: date, data: StudyCommentCreate,
) -> list[StudyCommentRead]:
    await _follow(request, db, user, learner_id, plan_id)
    journal = await _own(db, learner_id, plan_id, day)
    if journal is None or journal.shared is None:
        raise HTTPException(404, "Nothing is shared for this day")
    journal_id, author_id = journal.id, require_person(user)
    with _private():
        db.add(StudyComment(journal_id=journal_id, author_id=author_id, body=data.body, created_at=utcnow()))
        await db.commit()
    return (await _comments(db, [journal_id], author_id))[journal_id]


async def delete_comment(db: AsyncSession, user, comment_id: int) -> None:
    result = await db.execute(delete(StudyComment).where(
        StudyComment.id == comment_id, StudyComment.author_id == require_person(user),
    ))
    if result.rowcount != 1:
        raise HTTPException(404, "Comment not found")
    await db.commit()


# ── reading a range of days ─────────────────────────────────────────────


async def _follow(
    request: Request, db: AsyncSession, user, learner_id: int, plan_id: int,
) -> tuple[int, StudyPlan | None]:
    """The organization and the plan, once the caller may read this learner there."""
    plan = await db.get(StudyPlan, plan_id)
    org_id = plan.org_id if plan else (await db.execute(select(StudyJournal.org_id).where(
        StudyJournal.user_id == learner_id, StudyJournal.plan_ref == plan_id, col(StudyJournal.shared).is_not(None),
    ))).scalars().first()
    if org_id is None:
        raise HTTPException(404, "Study plan not found")
    groups = await followed_groups(request, db, user, learner_id, org_id)
    if groups is not None and (plan is None or plan.usergroup_id not in groups):
        raise HTTPException(403, "You don't have permission to see this learner's records")
    return org_id, plan


async def _days(
    db: AsyncSession, learner_id: int, plan_id: int, org_id: int, plan: StudyPlan | None,
    start: date, end: date, *, reader_id: int, own: bool,
) -> list:
    """The author (``own``) gets the drafts, everyone else the shared copies."""
    plans.check_range(start, end)
    study_days = (await db.execute(
        select(StudyDay.study_date).where(StudyDay.plan_id == plan.id, StudyDay.study_date <= end)
        .distinct().order_by(StudyDay.study_date)
    )).scalars().all() if plan else []
    since = max((day for day in study_days if day < start), default=start)
    query = select(StudyJournal).where(
        StudyJournal.user_id == learner_id, StudyJournal.plan_ref == plan_id,
        StudyJournal.study_date >= since, StudyJournal.study_date <= end,
    )
    if not own:
        query = query.where(col(StudyJournal.shared).is_not(None))
    journals = {journal.study_date: journal for journal in (await db.execute(query)).scalars()}
    comments = await _comments(db, [journal.id for journal in journals.values()], reader_id)
    planned = await records.planned_lessons(db, plan.id, start, end) if plan else None
    results = await records.day_results(db, learner_id, org_id, start, end, planned)

    days = []
    for day in map(date.fromordinal, range(start.toordinal(), end.toordinal() + 1)):
        before = max((item for item in study_days if item < day), default=None)
        journal, carried = journals.get(day), None
        if before in journals:
            text = (journals[before].draft if own else journals[before].shared).get("tomorrow", "")
            carried = StudyCarriedNote(date=before, text=text) if text.strip() else None
        if not (journal or carried or day in results):
            continue
        fields = {"date": day, "results": results.get(day, []), "carried": carried}
        if own:
            days.append(StudyOwnDay(**fields, journal=_read_own(journal, comments[journal.id]) if journal else None))
        else:
            days.append(StudyLearnerDay(**fields, journal=StudySharedJournalRead(
                shared=journal.shared, shared_on=study_date(journal.shared_at), comments=comments[journal.id],
            ) if journal else None))
    return days


async def own_days(db: AsyncSession, user, plan_id: int, start: date, end: date) -> list[StudyOwnDay]:
    """The caller's days on a plan they follow, or on a closed one they wrote for."""
    user_id = require_person(user)
    plan = await db.get(StudyPlan, plan_id)
    if plan and not await is_member(db, user_id, plan.usergroup_id):
        plan = None
    org_id = plan.org_id if plan else (await db.execute(select(StudyJournal.org_id).where(
        StudyJournal.user_id == user_id, StudyJournal.plan_ref == plan_id,
    ))).scalars().first()
    if org_id is None:
        raise HTTPException(404, "Study plan not found")
    return await _days(db, user_id, plan_id, org_id, plan, start, end, reader_id=user_id, own=True)


async def learner_days(
    request: Request, db: AsyncSession, user, learner_id: int, plan_id: int, start: date, end: date,
) -> list[StudyLearnerDay]:
    org_id, plan = await _follow(request, db, user, learner_id, plan_id)
    return await _days(
        db, learner_id, plan_id, org_id, plan, start, end, reader_id=require_person(user), own=False,
    )


# ── leaving the organization ────────────────────────────────────────────


async def purge_member_study(db: AsyncSession, org_id: int, user_ids: Collection[int]) -> None:
    """Delete what these people studied and wrote here, with the comments on it.

    Comments they left for other learners stay. Staged on the session; the
    caller commits.
    """
    if not user_ids:
        return
    journals = select(StudyJournal.id).where(StudyJournal.org_id == org_id, col(StudyJournal.user_id).in_(user_ids))
    await db.execute(delete(StudyComment).where(col(StudyComment.journal_id).in_(journals)))
    for table in (StudyJournal, StudyRecord):
        await db.execute(delete(table).where(table.org_id == org_id, col(table.user_id).in_(user_ids)))
