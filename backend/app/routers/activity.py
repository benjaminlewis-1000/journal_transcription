from datetime import datetime, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth import CurrentUser, get_current_user
from app.db import get_db
from app.models import ActivitySession
from app.schemas import HeartbeatIn

router = APIRouter(prefix="/activity", tags=["activity"])

IDLE_GAP = timedelta(minutes=2)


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
    """
    now = datetime.utcnow()
    session = db.query(ActivitySession).filter_by(user_id=current.user.id).order_by(ActivitySession.last_seen_at.desc()).first()
    if session and session.project_id == body.project_id and (now - session.last_seen_at) < IDLE_GAP:
        session.last_seen_at = now
    else:
        session = ActivitySession(user_id=current.user.id, project_id=body.project_id, started_at=now, last_seen_at=now)
        db.add(session)
    db.commit()
    return {"ok": True}
