"""Restore the issued credential without retrieving or returning a password."""
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from app.core.errors import ApiError
from app.core.security import get_password_hash
from app.db.models import Role, Student, StudentWorkflowTask, TeacherProfile, User, UserRole
from app.services.education_common import audit


async def original_student_account(db, student, user):
    changes = (await db.execute(select(StudentWorkflowTask.snapshots, StudentWorkflowTask.report).where(
        StudentWorkflowTask.school_id == student.school_id, StudentWorkflowTask.kind == "identity",
        StudentWorkflowTask.status == "succeeded", StudentWorkflowTask.request_payload["field"].as_string() == "账号",
    ).order_by(StudentWorkflowTask.confirmed_at, StudentWorkflowTask.id))).all()
    for snapshots, report in changes:
        if not any(row.get("id") == str(student.id) and row.get("user_id") == str(user.id) for row in snapshots):
            continue
        for entry in report.get("changes", []):
            if entry.get("student_id") == str(student.id) and entry.get("field") == "账号" and entry.get("before"):
                return entry["before"]
        raise ApiError(409, "INITIAL_PASSWORD_UNKNOWN", "原账号变更记录不完整，无法确认初始密码。")
    return user.username


async def reset(db, actor, kind, identifier):
    student = None
    profile = None
    if kind == "students":
        student = await db.scalar(select(Student).where(Student.school_id == actor.school_id, Student.id == identifier))
        target = student.user_id if student and student.status == "active" else None
    else:
        profile = await db.scalar(select(TeacherProfile).where(TeacherProfile.school_id == actor.school_id, TeacherProfile.id == identifier))
        target = profile.id if profile else None
    user = await db.scalar(select(User).where(User.school_id == actor.school_id, User.id == target, User.status == "active")
                           .with_for_update().execution_options(populate_existing=True)) if target else None
    if user is None:
        raise ApiError(404, "ROSTER_ACCOUNT_NOT_AVAILABLE", "账号不存在、未启用或不在当前学校范围。")
    roles = set(await db.scalars(select(Role.code).join(UserRole, UserRole.role_id == Role.id)
                                .where(UserRole.user_id == user.id, UserRole.school_id == actor.school_id)))
    if user.id == actor.user_id or user.administrator_code or roles & {"SUPER_ADMIN", "SCHOOL_ADMIN", "CITY_OPERATOR"}:
        raise ApiError(403, "ROSTER_PASSWORD_PROTECTED", "请使用管理账号的密码维护入口。")
    role = "STUDENT" if student else "TEACHER"
    if role not in roles or user.account_type != role.lower():
        raise ApiError(409, "INITIAL_PASSWORD_UNKNOWN", "未找到此档案账号的初始密码规则，无法重置。")
    if not user.initial_password_hash:
        # Legacy roster imports issued the original login account as the password.
        if student and student.source_system == "roster_excel":
            initial = await original_student_account(db, student, user)
        elif profile and (profile.fields or {}).get("教师账号", "").strip() == user.username:
            initial = user.username
        else:
            raise ApiError(409, "INITIAL_PASSWORD_UNKNOWN", "无法确认此账号的初始密码，未执行重置。")
        user.initial_password_hash = await run_in_threadpool(get_password_hash, initial)
    user.password_hash = user.initial_password_hash
    user.password_version += 1
    user.must_change_password = True
    audit(db, actor, "roster.password_reset", user, {"roster_kind": kind, "roster_id": str(identifier)})
    await db.commit()
    return {"id": str(identifier), "message": "已恢复初始密码。原登录已失效，下次登录需修改密码。"}
