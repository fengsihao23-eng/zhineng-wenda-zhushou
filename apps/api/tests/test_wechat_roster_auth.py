from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.security import get_password_hash
from app.db.models import AuditLog, Role, School, Student, StudentWorkflowTask, User, UserRole, WeChatBinding
from app.db.models.user import WECHAT_DEMO_TEACHER
from app.main import app
from app.services import wechat_identity
from test_education_workbench import P, actors  # noqa: F401
from test_roster_workflows import classroom, confirm, student, teacher, upload

AUTH = '/api/v1/auth'
WX = AUTH+'/wechat'
PHONE = '13800000017'
SECOND = 'qa-second-student'
APP_ID = 'wx0000000000000017'
NEW = 'synthetic-Changed-77'


@pytest.fixture
async def school_accounts(client, test_db, actors):
    await classroom(client)
    students = (await confirm(client, await upload(client, [student(PHONE), student(SECOND, 姓名='第二个合成学生')], 'students')))['report']['imported']
    teacher_record = (await confirm(client, await upload(client, [teacher(PHONE, 手机号码='138****0017')])))['report']['imported'][0]
    return students, teacher_record


@pytest.fixture
def wechat_provider(monkeypatch):
    monkeypatch.setattr(settings, 'WECHAT_MINIPROGRAM_APP_ID', APP_ID)
    monkeypatch.setattr(settings, 'WECHAT_MINIPROGRAM_APP_SECRET', 'test-secret-never-returned')
    monkeypatch.setattr(wechat_identity, '_access', ('', '', 0.0))
    consumed = set()

    async def exchange(method, path, **kwargs):
        if path == '/sns/jscode2session':
            assert method == 'GET' and kwargs['params']['appid'] == APP_ID
            return {'openid': kwargs['params']['js_code'].split('/')[0], 'session_key': 'provider-only'}
        if path == '/cgi-bin/stable_token':
            assert method == 'POST' and kwargs['json']['force_refresh'] is False
            return {'access_token': 'provider-access', 'expires_in': 7200}
        assert path == '/wxa/business/getuserphonenumber' and method == 'POST'
        code = kwargs['json']['code']
        if code in consumed:
            return {'errcode': 40029}
        consumed.add(code)
        return {'phone_info': {'purePhoneNumber': PHONE if not code.startswith('wrong') else '13900000025', 'countryCode': '86',
                               'watermark': {'appid': APP_ID if code != 'wrong-app' else 'other'}}}

    monkeypatch.setattr(wechat_identity, 'provider', exchange)


async def wx(client, endpoint, body, status=200):
    response = await client.post(WX+endpoint, json=body)
    assert response.status_code == status, response.text
    if status == 200:
        assert response.headers['cache-control'] == 'no-store'
    return response.json()


def bearer(tokens):
    return {'Authorization': 'Bearer '+tokens['access_token']}


async def test_wechat_binding_activation_shared_phone_and_isolated_account_selection(client, test_db, school_accounts, wechat_provider):
    app.dependency_overrides.pop(get_current_user)
    await wx(client, '/session', {'code': 'owner/1'}, 422)
    begun = await wx(client, '/session', {'code': 'owner/1', 'privacy_version': '1'})
    context = {'session': begun['session']}
    assert begun['accounts'] == []
    assert (await client.get(AUTH+'/me', headers=bearer({'access_token': begun['session']}))).status_code == 401
    await wx(client, '/phone', {**context, 'phone': PHONE}, 422)
    await wx(client, '/phone', {**context, 'code': 'wrong-app'}, 400)
    phone = await wx(client, '/phone', {**context, 'code': 'phone-one'})
    assert phone['phone_mask'] == '138****0017' and PHONE not in str(phone)
    await wx(client, '/phone', {**context, 'code': 'phone-one'}, 400)
    wrong_phone = await wx(client, '/phone', {**context, 'code': 'wrong-number'})

    credentials = {**context, 'username': PHONE, 'password': PHONE, 'phone_token': phone['phone_token']}
    await wx(client, '/bind', {**credentials, 'role': 'teacher', 'phone_token': wrong_phone['phone_token']}, 409)
    await wx(client, '/bind', {**credentials, 'role': 'student', 'password': 'wrong'}, 401)
    pending = await wx(client, '/bind', {**credentials, 'role': 'student'})
    assert 'access_token' not in pending and await test_db.scalar(select(func.count()).select_from(WeChatBinding)) == 0
    activation = {**context, **pending, 'new_password': NEW}
    await wx(client, '/activate', {**activation, 'new_password': PHONE}, 422)
    first = (await wx(client, '/activate', activation))['account']
    assert first['role'] == 'student' and first['phone_mask'] == phone['phone_mask']
    await wx(client, '/activate', activation, 409)

    reused = await wx(client, '/phone', {**context, 'reuse_user_id': first['id']})
    for role, account in [('teacher', PHONE), ('student', SECOND)]:
        pending = await wx(client, '/bind', {**context, 'role': role, 'username': account, 'password': account,
                                            'phone_token': reused['phone_token']})
        bound = (await wx(client, '/activate', {**context, **pending, 'new_password': NEW}))['account']
        assert bound['role'] == role and bound['phone_mask'] == phone['phone_mask']

    restored = await wx(client, '/session', {'code': 'owner/2', 'privacy_version': '1'})
    assert len(restored['accounts']) == 3 and len(restored['phones']) == 1
    assert {row['role'] for row in restored['accounts']} == {'student', 'teacher'}
    student_session = await wx(client, '/enter', {'session': restored['session'], 'user_id': first['id']})
    assert student_session['user']['id'] == first['id']
    state = '/api/v1/answer-workbench/mini/state'
    assert (await client.get(state, headers=bearer(student_session))).json()['identity']['role'] == 'student'
    teacher_id = next(row['id'] for row in restored['accounts'] if row['role'] == 'teacher')
    teacher_session = await wx(client, '/enter', {'session': restored['session'], 'user_id': teacher_id})
    assert (await client.get(state, headers=bearer(teacher_session))).json()['identity']['role'] == 'teacher'
    refreshed = await client.post(AUTH+'/refresh', json={'refresh_token': teacher_session['refresh_token']})
    assert refreshed.status_code == 200
    assert (await client.get(P+'/school/teachers', headers=bearer(refreshed.json()))).status_code == 403
    tickets = '/api/v1/answer-workbench/tickets'
    assert (await client.get(tickets+'?management=true', headers=bearer(refreshed.json()))).status_code == 403
    assert (await client.get(tickets, headers=bearer(refreshed.json()))).status_code == 200

    other = {'session': (await wx(client, '/session', {'code': 'other/1', 'privacy_version': '1'}))['session']}
    await wx(client, '/enter', {**other, 'user_id': first['id']}, 404)
    await wx(client, '/phone', {**other, 'reuse_user_id': first['id']}, 404)
    await wx(client, '/bind', {**credentials, **other, 'role': 'student'}, 401)
    other_phone = await wx(client, '/phone', {**other, 'code': 'phone-other'})
    denied = await wx(client, '/bind', {**credentials, **other, 'role': 'student', 'password': NEW,
                                      'phone_token': other_phone['phone_token']}, 409)
    assert denied['error']['code'] == 'WECHAT_ALREADY_BOUND'

    user = await test_db.get(User, UUID(first['id']))
    user.password_version += 1
    user.must_change_password = True
    await test_db.commit()
    denied = await wx(client, '/enter', {'session': restored['session'], 'user_id': first['id']}, 409)
    assert denied['error']['code'] == 'WECHAT_REVERIFY_REQUIRED'
    assert (await client.get(state, headers=bearer(student_session))).status_code == 401


async def test_demo_teacher_binds_verified_phone_only_in_demo_school(client, test_db, school_accounts, wechat_provider):
    app.dependency_overrides.pop(get_current_user)
    teacher_user = await test_db.scalar(select(User).where(User.username == PHONE, User.account_type == "teacher"))
    teacher_user.username = "synthetic-demo-teacher"
    teacher_user.account_type = WECHAT_DEMO_TEACHER
    school = await test_db.get(School, teacher_user.school_id)
    school.source_system = "manual"
    await test_db.commit()
    username, user_id = teacher_user.username, str(teacher_user.id)
    context = {"session": (await wx(client, "/session", {"code": "demo-owner/1", "privacy_version": "1"}))["session"]}
    phone = await wx(client, "/phone", {**context, "code": "demo-owner-phone"})
    credentials = {**context, "username": username, "password": PHONE, "role": "teacher",
                   "phone_token": phone["phone_token"]}
    await wx(client, "/bind", credentials, 401)
    school.source_system = "demo"
    await test_db.commit()
    await wx(client, "/bind", {**credentials, "password": "incorrect"}, 401)
    await wx(client, "/bind", {**credentials, "role": "student"}, 401)
    pending = await wx(client, "/bind", credentials)
    account = (await wx(client, "/activate", {**context, **pending, "new_password": NEW}))["account"]
    assert account["id"] == user_id and account["role"] == "teacher"
    assert account["status"] == "ready" and account["account"] == username

    restored = await wx(client, "/session", {"code": "demo-owner/2", "privacy_version": "1"})
    assert restored["accounts"][0]["status"] == "ready"
    tokens = await wx(client, "/enter", {"session": restored["session"], "user_id": user_id})
    assert tokens["user"]["roles"] == ["TEACHER"]
    assert (await client.get("/api/v1/answer-workbench/mini/state", headers=bearer(tokens))).json()["identity"]["role"] == "teacher"
    assert (await client.get("/api/v1/answer-workbench/admin/state", headers=bearer(tokens))).status_code == 403
    assert (await client.post(AUTH+"/login", json={"username": username, "password": NEW})).status_code == 401

    replacement = await wx(client, "/phone", {**context, "code": "wrong-demo-phone"})
    mismatched = await wx(client, "/bind", {**credentials, "password": NEW,
                                           "phone_token": replacement["phone_token"]}, 409)
    assert mismatched["error"]["code"] == "WECHAT_TEACHER_PHONE_MISMATCH"
    other = {"session": (await wx(client, "/session", {"code": "demo-other/1", "privacy_version": "1"}))["session"]}
    other_phone = await wx(client, "/phone", {**other, "code": "demo-other-phone"})
    taken = await wx(client, "/bind", {**credentials, **other, "password": NEW,
                                     "phone_token": other_phone["phone_token"]}, 409)
    assert taken["error"]["code"] == "WECHAT_ALREADY_BOUND"

    admin_role = Role(code="SCHOOL_ADMIN", name="学校管理员")
    test_db.add(admin_role)
    await test_db.flush()
    test_db.add(UserRole(user_id=teacher_user.id, school_id=school.id, role_id=admin_role.id))
    await test_db.commit()
    await wx(client, "/enter", {"session": restored["session"], "user_id": user_id}, 403)
    assert (await client.post(AUTH+"/refresh", json={"refresh_token": tokens["refresh_token"]})).status_code == 401


async def test_roster_reset_returns_issued_password_after_legacy_student_rename(client, test_db, actors, school_accounts):
    students, teacher_row = school_accounts
    student_row = students[0]
    student_profile = await test_db.get(Student, UUID(student_row['id']))
    student_user = await test_db.get(User, student_profile.user_id)
    teacher_user = await test_db.get(User, UUID(teacher_row['id']))
    now = datetime.now(timezone.utc)
    for offset, before, after in [(2, PHONE, 'intermediate-qa'), (1, 'intermediate-qa', 'renamed-qa')]:
        test_db.add(StudentWorkflowTask(school_id=student_user.school_id, kind='identity', status='succeeded',
            request_payload={'field': '账号'}, snapshots=[{'id': student_row['id'], 'user_id': str(student_user.id)}],
            report={'changes': [{'field': '账号', 'student_id': student_row['id'], 'before': before, 'after': after}]},
            created_by=actors['admin'].id, operator_name='合成管理员', confirmed_at=now-timedelta(days=offset)))
    student_user.username, student_user.initial_password_hash = 'renamed-qa', None
    teacher_user.initial_password_hash = None  # Previously imported teachers use the same issuance rule.
    current_hash = await run_in_threadpool(get_password_hash, NEW)
    for user in [student_user, teacher_user]:
        user.must_change_password = False
        user.password_version = 5
        user.password_hash = current_hash
    await test_db.commit()

    cases = [('students', student_row, student_user.id, student_user.username), ('teachers', teacher_row, teacher_user.id, teacher_user.username)]
    for kind, row, user_id, username in cases:
        payload = {'username': username, 'password': NEW}
        before = (await client.post(AUTH+'/login', json=payload)).json()
        route = P+f'/roster/{kind}/records/{row["id"]}/reset-password'
        actors['switch']('teacher')
        assert (await client.post(route)).status_code == 403
        actors['switch']('foreign')
        assert (await client.post(route)).status_code == 404
        actors['switch']('admin')
        result = await client.post(route)
        assert result.status_code == 200 and PHONE not in result.text
        assert (await client.post(AUTH+'/login', json=payload)).status_code == 401
        assert (await client.post(AUTH+'/refresh', json={'refresh_token': before['refresh_token']})).status_code == 401
        restored = await client.post(AUTH+'/login', json={**payload, 'password': PHONE})
        assert restored.status_code == 200 and restored.json()['user']['must_change_password']
        if kind == 'students':
            assert (await client.post(AUTH+'/login', json={**payload, 'password': username})).status_code == 401
        assert await test_db.scalar(select(AuditLog.id).where(AuditLog.resource_id == user_id,
            AuditLog.action == 'education.roster.password_reset', AuditLog.actor_id == actors['admin'].id))
