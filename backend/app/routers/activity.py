from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.timeutil import utcnow
from app.auth import CurrentUser, check_project_role, get_current_user
from app.db import get_db
from app.models import ActivitySession, Project
from app.schemas import HeartbeatIn

router = APIRouter(prefix="/activity", tags=["activity"])

IDLE_GAP = timedelta(minutes=2)


def get_usage_rows(db: Session, user_id: str | None = None, project_id: str | None = None) -> list[dict]:
    """The one place that builds a usage-report response -- both the
    admin usage_report (everyone, optionally one project) and the
    self-service /me/usage (this caller only) call this directly
    rather than each building their own query + serialization.
    """
    query = db.query(ActivitySession)
    if user_id:
        query = query.filter(ActivitySession.user_id == user_id)
    if project_id:
        query = query.filter(ActivitySession.project_id == project_id)
    rows = query.all()

    return [
        {
            "user_id": row.user_id,
            "project_id": row.project_id,
            # "Z" suffix is load-bearing: every timestamp in this app is
            # stored via utcnow() (naive, no tzinfo), and a
            # naive isoformat() string with no timezone marker is parsed
            # by JS Date() as *local* time, not UTC -- silently shifting
            # every timestamp by the viewer's own UTC offset before any
            # day/week/month bucketing even happens.
            "started_at": row.started_at.isoformat() + "Z",
            "last_seen_at": row.last_seen_at.isoformat() + "Z",
            "seconds_active": round((row.last_seen_at - row.started_at).total_seconds(), 1),
        }
        for row in rows
    ]


@router.post("/heartbeat")
def heartbeat(body: HeartbeatIn, current: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    """Browser sends this every 30s while there's been mouse/key/scroll/
    touch activity and the tab is visible; no activity means no heartbeat.

    Looked up by `user_id` alone, not `user_id` + `project_id` -- a real
    person is only ever in one place at a time, so their sessions must
    never overlap, no matter how many tabs or devices are open. If the
    most recent session is for the same project and under 2 minutes old,
    it's extended as before; if it's for a *different* project, it's
    closed where it stood and a new one starts now, rather than letting
    two sessions tick in parallel and double-count that stretch of time
    in the usage report. (Matching on project_id too, as this used to,
    let simultaneous tabs/devices on different things each rack up their
    own session for the same real time span.)

    Time is only recorded against a project the person can open (audit
    #28): a project that isn't there (a tab left open on a deleted one)
    is a 404, one they can't see a 403, and neither is recorded.
    """
    if body.project_id is not None:
        if db.get(Project, body.project_id) is None:
            raise HTTPException(status_code=404, detail="No such project")
        check_project_role(db, current, body.project_id)
    now = utcnow()
    session = db.query(ActivitySession).filter_by(user_id=current.user.id).order_by(ActivitySession.last_seen_at.desc()).first()
    if session and session.project_id == body.project_id and (now - session.last_seen_at) < IDLE_GAP:
        session.last_seen_at = now
    else:
        session = ActivitySession(user_id=current.user.id, project_id=body.project_id, started_at=now, last_seen_at=now)
        db.add(session)
    db.commit()
    return {"ok": True}
