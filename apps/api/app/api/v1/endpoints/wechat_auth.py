"""Privacy consent, verified phones and one-school-account-at-a-time login."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from hmac import compare_digest, digest
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Response
from jose import JWTError, jwt
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.api.v1.endpoints.auth import LoginResponse, _load_roles, login_response
from app.core.config import settings
from app.core.database import get_db
from app.core.errors import ApiError
from app.core.security import ensure_account_environment, get_password_hash, verify_password
from app.db.models import School, Student, StudentYearClass, TeacherProfile, User, WeChatBinding
from app.db.models.user import WECHAT_DEMO_TEACHER
from app.services import wechat_identity as provider


def private(response: Response):
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/auth/wechat", tags=["auth"], dependencies=[Depends(private)])


class LoginCode(BaseModel):
    code: str = Field(min_length=1, max_length=256)
    privacy_version: Literal["1"]


class WeChatSession(BaseModel):
    session: str = Field(min_length=1, max_length=2048)


class PhoneProof(WeChatSession):
    code: str | None = Field(default=None, min_length=1, max_length=256)
    reuse_user_id: UUID | None = None


class BindAccount(WeChatSession):
    phone_token: str = Field(min_length=1, max_length=2048)
    role: Literal["teacher", "student"]
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=4096)
    identity_id: UUID | None = None


class ActivateAccount(WeChatSession):
    activation_token: str = Field(min_length=1, max_length=2048)
    new_password: str = Field(min_length=1, max_length=72)


class SelectedAccount(WeChatSession):
    user_id: UUID


def sign(kind, claims):
    age = 20 if kind == "session" else 10
    return jwt.encode({**claims, "type": "wechat_" + kind, "app": provider.app_id(),
                       "exp": datetime.now(timezone.utc) + timedelta(minutes=age)},
                      settings.SECRET_KEY, algorithm="HS256")


def read(kind, value, session=None):
    current_app = provider.app_id()
    try:
        claims = jwt.decode(value, settings.SECRET_KEY, algorithms=["HS256"], options={"require_exp": True})
        if claims.get("type") == "wechat_" + kind and claims.get("app") == current_app and (
                session is None or (claims.get("sub"), claims.get("sid")) == (session["sub"], session["sid"])):
            return claims
    except JWTError:
        pass
    messages = {"session": "微信授权已过期，请重新授权。", "phone": "手机号验证已过期，请重新授权手机号。",
                "activation": "账号验证已过期，请重新验证。"}
    raise ApiError(401, "WECHAT_" + kind.upper() + "_EXPIRED", messages[kind])


def phone_key(number):
    return digest(settings.SECRET_KEY.encode(), f"wx-phone:{provider.app_id()}:{number}".encode(), "sha256").hex()


async def profile_for(db, user, role):
    demo_teacher = role == "teacher" and user.account_type == WECHAT_DEMO_TEACHER
    if user.status != "active" or user.administrator_code or (not demo_teacher and user.account_type not in {role, "general"}):
        return None
    roles = set(await _load_roles(db, user))
    if role.upper() not in roles:
        return None
    if demo_teacher:
        school = await db.get(School, user.school_id)
        if roles != {"TEACHER"} or school is None or school.source_system != "demo" or school.status != "active":
            return None
    if role == "student":
        return await db.scalar(select(Student).where(Student.school_id == user.school_id, Student.user_id == user.id,
                                                     Student.status == "active"))
    return await db.scalar(select(TeacherProfile).where(TeacherProfile.school_id == user.school_id, TeacherProfile.id == user.id))


def match_teacher_phone(user, key):
    # The roster's teacher login account is the registered phone. The contact
    # field may already have been masked in the school's source workbook.
    return provider.MOBILE.fullmatch(user.username) and compare_digest(phone_key(user.username), key)


def binding_current(user, binding):
    return (not user.must_change_password and user.password_version == binding.password_version
            and binding.privacy_version == provider.PRIVACY_VERSION
            and (binding.role != "teacher" or user.account_type == WECHAT_DEMO_TEACHER
                 or match_teacher_phone(user, binding.phone_key)))


async def summary(db, user, binding, profile):
    school = await db.get(School, user.school_id)
    placement = await db.scalar(select(StudentYearClass).where(StudentYearClass.student_id == profile.id,
        StudentYearClass.school_id == user.school_id).order_by(StudentYearClass.academic_year.desc()).limit(1)) if isinstance(profile, Student) else None
    state = "unavailable" if profile is None else "ready" if binding_current(user, binding) else "reverify"
    return {"id": str(user.id), "name": user.display_name or (profile.name if isinstance(profile, Student) else "教师"),
            "role": binding.role, "school": school.name,
            "account": binding.phone_mask if binding.role == "teacher" and user.account_type != WECHAT_DEMO_TEACHER else user.username,
            "grade": placement.grade if placement else "", "class_number": placement.class_number if placement else "",
            "phone_mask": binding.phone_mask, "status": state}


@router.post("/session")
async def start(body: LoginCode, db: AsyncSession = Depends(get_db)):
    app = provider.app_id()
    openid = await provider.exchange_login(body.code)
    owner = sha256(f"{app}:{openid}".encode()).hexdigest()
    rows = (await db.execute(select(WeChatBinding, User).join(User, (User.id == WeChatBinding.user_id) &
        (User.school_id == WeChatBinding.school_id)).where(WeChatBinding.app_id == app, WeChatBinding.wechat_key == owner)
        .order_by(WeChatBinding.verified_at.desc(), WeChatBinding.user_id))).all()
    accounts, phones = [], {}
    for binding, user in rows:
        profile = await profile_for(db, user, binding.role)
        accounts.append(await summary(db, user, binding, profile))
        if profile is not None and binding.privacy_version == provider.PRIVACY_VERSION:
            phones.setdefault(binding.phone_key, {"user_id": str(user.id), "mask": binding.phone_mask})
    return {"session": sign("session", {"sub": owner, "sid": str(uuid4())}), "accounts": accounts, "phones": list(phones.values())}


async def owned_binding(db, session, user_id):
    binding = await db.get(WeChatBinding, (session["app"], user_id), populate_existing=True)
    if binding is None or binding.wechat_key != session["sub"]:
        raise ApiError(404, "WECHAT_BINDING_NOT_FOUND", "此微信未绑定该账号。")
    return binding


@router.post("/phone")
async def verify_phone(body: PhoneProof, db: AsyncSession = Depends(get_db)):
    session = read("session", body.session)
    if bool(body.code) == bool(body.reuse_user_id):
        raise ApiError(422, "WECHAT_PHONE_PROOF_REQUIRED", "请授权手机号或选择一个已验证的号码。")
    if body.code:
        number = await provider.exchange_phone(body.code)
        key, mask = phone_key(number), number[:3] + "****" + number[-4:]
    else:
        binding = await owned_binding(db, session, body.reuse_user_id)
        user = await db.get(User, binding.user_id, populate_existing=True)
        if not user or not await profile_for(db, user, binding.role) or binding.privacy_version != provider.PRIVACY_VERSION:
            raise ApiError(409, "WECHAT_PHONE_FAILED", "该号码已不能复用，请重新授权手机号。")
        key, mask = binding.phone_key, binding.phone_mask
    return {"phone_token": sign("phone", {"sub": session["sub"], "sid": session["sid"], "phone_key": key, "phone_mask": mask}),
            "phone_mask": mask}


async def lock_user(db, user_id):
    return await db.scalar(select(User).where(User.id == user_id).with_for_update().execution_options(populate_existing=True))


async def binding_for_update(db, session, user, role, phone):
    demo_teacher = role == "teacher" and user.account_type == WECHAT_DEMO_TEACHER
    if role == "teacher" and not demo_teacher and not match_teacher_phone(user, phone["phone_key"]):
        raise ApiError(409, "WECHAT_TEACHER_PHONE_MISMATCH", "授权手机号与教师账号不一致，请使用学校登记的本人手机号。")
    binding = await db.get(WeChatBinding, (session["app"], user.id), populate_existing=True)
    if binding and (binding.wechat_key != session["sub"] or binding.school_id != user.school_id or binding.role != role):
        raise ApiError(409, "WECHAT_ALREADY_BOUND", "该学校账号已绑定其他微信或身份，请联系学校管理员核对。")
    # Demo teachers are issued a username instead of a pre-enrolled number.
    # Record the first verified phone and check it again on every rebind.
    if demo_teacher and binding and not compare_digest(binding.phone_key, phone["phone_key"]):
        raise ApiError(409, "WECHAT_TEACHER_PHONE_MISMATCH", "请使用首次绑定此演示账号时验证的手机号。")
    return binding


async def save_binding(db, session, user, profile, role, phone, binding):
    if binding is None:
        binding = WeChatBinding(app_id=session["app"], user_id=user.id, school_id=user.school_id,
                                role=role, wechat_key=session["sub"])
        db.add(binding)
    binding.phone_key, binding.phone_mask = phone["phone_key"], phone["phone_mask"]
    binding.password_version = user.password_version
    binding.privacy_version = provider.PRIVACY_VERSION
    binding.verified_at = datetime.now(timezone.utc)
    result = await summary(db, user, binding, profile)
    await db.commit()
    return {"account": result}


@router.post("/bind")
async def bind(body: BindAccount, db: AsyncSession = Depends(get_db)):
    session = read("session", body.session)
    phone = read("phone", body.phone_token, session)
    account_types = [body.role, "general"]
    if body.role == "teacher":
        account_types.append(WECHAT_DEMO_TEACHER)
    query = select(User).where(User.username == body.username.strip(), User.status == "active",
                               User.account_type.in_(account_types))
    if body.identity_id:
        query = query.where(User.id == body.identity_id)
    matches = []
    for user in (await db.scalars(query)).all():
        if await profile_for(db, user, body.role) and await run_in_threadpool(verify_password, body.password, user.password_hash):
            await ensure_account_environment(user, db)
            matches.append(user)
    if not matches:
        raise ApiError(401, "WECHAT_SCHOOL_CREDENTIALS_INVALID", "账号、密码或所选身份不正确，或账号当前不可用。")
    if (body.role == "teacher" and matches[0].account_type != WECHAT_DEMO_TEACHER
            and not match_teacher_phone(matches[0], phone["phone_key"])):
        raise ApiError(409, "WECHAT_TEACHER_PHONE_MISMATCH", "授权手机号与教师账号不一致，请使用学校登记的本人手机号。")
    if len(matches) > 1:
        identities = [{"id": str(u.id), "name": u.display_name, "school": (await db.get(School, u.school_id)).name} for u in matches]
        raise ApiError(409, "WECHAT_IDENTITY_REQUIRED", "账号和密码匹配多个学校，请选择本次绑定的学校账号。", {"identities": identities})

    selected = matches[0]
    version = selected.password_version
    user = await lock_user(db, selected.id)
    profile = await profile_for(db, user, body.role) if user else None
    if not profile or user.password_version != version or user.username != body.username.strip():
        raise ApiError(409, "WECHAT_ACCOUNT_CHANGED", "账号信息已变化，请重新验证。")
    binding = await binding_for_update(db, session, user, body.role, phone)
    if user.must_change_password:
        return {"activation_token": sign("activation", {"sub": session["sub"], "sid": session["sid"],
            "uid": str(user.id), "role": body.role, "password_version": version, "phone_key": phone["phone_key"], "phone_mask": phone["phone_mask"]})}
    return await save_binding(db, session, user, profile, body.role, phone, binding)


@router.post("/activate")
async def activate(body: ActivateAccount, db: AsyncSession = Depends(get_db)):
    session = read("session", body.session)
    pending = read("activation", body.activation_token, session)
    role = pending["role"]
    user = await lock_user(db, UUID(pending["uid"]))
    profile = await profile_for(db, user, role) if user else None
    if not profile or not user.must_change_password or user.password_version != pending["password_version"]:
        raise ApiError(409, "WECHAT_ACCOUNT_CHANGED", "账号信息已变化，请重新验证。")
    binding = await binding_for_update(db, session, user, role, pending)
    password = body.new_password
    if len(password) < 8 or len(password.encode()) > 72 or password == user.username or await run_in_threadpool(verify_password, password, user.password_hash):
        raise ApiError(422, "WECHAT_NEW_PASSWORD_INVALID", "新密码需至少 8 位且不超过 72 字节，并且不同于账号和初始密码。")
    user.password_hash = await run_in_threadpool(get_password_hash, password)
    user.must_change_password = False
    user.password_version += 1
    from app.api.deps import AuthenticatedUser
    from app.services.education_common import audit
    audit(db, AuthenticatedUser(user.id, user.school_id, user.username, [role.upper()]), "account.password_change", user)
    return await save_binding(db, session, user, profile, role, pending, binding)


@router.post("/enter", response_model=LoginResponse)
async def enter(body: SelectedAccount, db: AsyncSession = Depends(get_db)):
    session = read("session", body.session)
    binding = await owned_binding(db, session, body.user_id)
    user = await lock_user(db, binding.user_id)
    profile = await profile_for(db, user, binding.role) if user and user.school_id == binding.school_id else None
    if not profile:
        raise ApiError(403, "WECHAT_ACCOUNT_UNAVAILABLE", "账号暂不可用，请联系学校管理员。")
    if not binding_current(user, binding):
        raise ApiError(409, "WECHAT_REVERIFY_REQUIRED", "账号凭据已变化，请重新验证学校账号。")
    await ensure_account_environment(user, db)
    user.last_login_at = datetime.now(timezone.utc)
    result = login_response(user, [binding.role.upper()], profile if binding.role == "student" else None,
                            wechat_role=binding.role, phone_mask=binding.phone_mask)
    await db.commit()
    return result
