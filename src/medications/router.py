"""Clinician-entered medication schedules. No prescribing or dose inference."""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

from src.auth.dependencies import get_current_user, require_role, enforce_user_ownership
from src.auth.db import get_user_by_id
from src.medications import followup
from src.diabetes.scope_guard import SAFEGUARD_TEMPLATE

DB_PATH = Path(os.getenv('MEDICATION_DB_PATH', 'metadata/medications.db'))
VN = timezone(timedelta(hours=7))
router = APIRouter(prefix='/v1/medications', tags=['medications'])


@contextmanager
def connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, patient_id TEXT NOT NULL, doctor_id TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL, approved_at TEXT)')
        conn.execute('CREATE TABLE IF NOT EXISTS doses (plan_id TEXT NOT NULL, due_at TEXT NOT NULL, status TEXT NOT NULL, recorded_at TEXT NOT NULL, actor_id TEXT NOT NULL, PRIMARY KEY(plan_id,due_at))')
        conn.execute('CREATE TABLE IF NOT EXISTS plan_events (id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, actor_id TEXT NOT NULL, action TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL)')
        conn.execute('CREATE TABLE IF NOT EXISTS reminder_events (plan_id TEXT NOT NULL, due_at TEXT NOT NULL, kind TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(plan_id,due_at,kind))')
        conn.executescript(followup.SCHEMA)
        yield conn
        conn.commit()
    finally:
        conn.close()


def _validate_times(values: list[str]) -> list[str]:
    import re
    if any(not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', v) for v in values):
        raise ValueError('Giờ phải có dạng HH:MM (giờ Việt Nam)')
    if len(set(values)) != len(values):
        raise ValueError('Giờ nhắc không được trùng')
    return sorted(values)


class Plan(BaseModel):
    patient_id: str = Field(min_length=1, max_length=100)
    medicine: str = Field(min_length=1, max_length=200)
    prescribed_dose: str = Field(min_length=1, max_length=300)
    prescription_reference: str = Field(min_length=1, max_length=300)
    times: list[str] = Field(min_length=1, max_length=6)
    max_retries: int = Field(default=0, ge=0)
    start_date: date
    end_date: date

    @field_validator('medicine', 'prescribed_dose', 'prescription_reference')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('Không được để trống')
        return value.strip()

    @field_validator('times')
    @classmethod
    def valid_times(cls, values):
        return _validate_times(values)

    @model_validator(mode='after')
    def valid_period(self):
        if not 0 <= (self.end_date-self.start_date).days <= 90:
            raise ValueError('Khoảng lịch phải từ 1 đến 91 ngày')
        return self


class DoseRecord(BaseModel):
    due_at: datetime
    status: Literal['taken', 'skipped']

    @field_validator('due_at')
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError('Cần múi giờ cho thời điểm uống thuốc')
        return value


def versioned_schedule(conn, plan):
    """Apply each approved version from its first full local day."""
    payload = json.loads(plan['payload'])
    versions = [c for c in followup.changes(conn, plan['id']) if c['status'] == 'approved']
    active = versions[0]['before'] if versions else payload
    day = date.fromisoformat(payload['start_date'])
    end = date.fromisoformat(payload['end_date'])
    index = 0
    while day <= end:
        while index < len(versions) and versions[index]['effective_date'] <= day.isoformat():
            active = versions[index]['after']
            index += 1
        for hour in active['times']:
            yield datetime.combine(day, time.fromisoformat(hour), VN).isoformat()
        day += timedelta(days=1)


def send_due_reminders(now: datetime | None = None) -> int:
    now = (now or datetime.now(VN)).astimezone(VN)
    stamp = now.isoformat()
    sent = 0
    with connection() as conn:
        followup.start_delivery(conn)
        for plan in conn.execute("SELECT * FROM plans WHERE status IN ('approved','stopped')"):
            payload = json.loads(plan['payload'])
            limit = payload.get('max_retries', 0)
            stop = conn.execute("SELECT created_at FROM plan_events WHERE plan_id=? AND action='stopped'", (plan['id'],)).fetchone()
            days = {}
            for due in versioned_schedule(conn, plan):
                at = datetime.fromisoformat(due)
                if at > now or (stop and at > datetime.fromisoformat(stop[0])):
                    continue
                record = conn.execute("SELECT status FROM doses WHERE plan_id=? AND due_at=?", (plan['id'], due)).fetchone()
                day = due[:10]
                totals = days.setdefault(day, {'day': day, 'due': 0, 'taken': 0, 'skipped': 0, 'unanswered': 0})
                totals['due'] += 1
                totals[record[0] if record else 'unanswered'] += 1
                if record or plan['status'] != 'approved':
                    continue
                events = conn.execute("SELECT created_at FROM reminder_events WHERE plan_id=? AND due_at=? ORDER BY rowid", (plan['id'], due)).fetchall()
                if events and (len(events) > limit or now < datetime.fromisoformat(events[-1][0]) + timedelta(minutes=30)):
                    continue
                kind = f'retry_{len(events)}' if events else 'due'
                conn.execute('INSERT INTO reminder_events VALUES (?,?,?,?)', (plan['id'], due, kind, stamp))
                followup.notify(conn, plan['patient_id'], 'medication_due' if not events else 'medication_retry',
                                'Đến giờ xác nhận dùng thuốc', f"{payload['medicine']} lúc {due}. Xác nhận đã dùng hoặc bỏ liều; không tự uống bù.", stamp)
                if events and len(events) == limit:
                    followup.alert_family(conn, plan, due, stamp)
                sent += 1
            for day, snapshot in days.items():
                if day < now.date().isoformat():
                    prior = conn.execute('SELECT version,snapshot FROM daily_reports WHERE plan_id=? AND day=? ORDER BY version DESC LIMIT 1',
                                         (plan['id'], day)).fetchone()
                    encoded = json.dumps(snapshot)
                    if prior is None or prior['snapshot'] != encoded:
                        conn.execute('INSERT INTO daily_reports VALUES (?,?,?,?,?,?)',
                                     (plan['id'], day, prior['version']+1 if prior else 1,
                                      prior['snapshot'] if prior else None, encoded, stamp))
    return sent


@router.post('/reminders/run')
def run_reminders(now: datetime | None = None, admin=Depends(require_role('admin'))):
    if now is not None and now.tzinfo is None:
        raise HTTPException(422, 'Cần múi giờ cho đồng hồ scheduler')
    return {'sent': send_due_reminders(now)}


def get_plan(conn, plan_id):
    row = conn.execute('SELECT * FROM plans WHERE id=?', (plan_id,)).fetchone()
    if row is None:
        raise HTTPException(404, 'Không tìm thấy lịch thuốc')
    return dict(row)


@router.post('/plans', status_code=201)
def create_plan(body: Plan, doctor=Depends(require_role('doctor'))):
    patient = get_user_by_id(body.patient_id)
    if not patient or patient['role'] != 'user':
        raise HTTPException(404, 'Không tìm thấy bệnh nhân')
    if patient.get('diabetes_type') != 'type2':
        raise HTTPException(422, SAFEGUARD_TEMPLATE)
    plan_id = str(uuid.uuid4())
    with connection() as conn:
        now = datetime.now(timezone.utc).isoformat()
        conn.execute('INSERT INTO plans VALUES (?,?,?,?,?,?,NULL)', (plan_id,body.patient_id,doctor['id'],'draft',body.model_dump_json(),now))
        conn.execute('INSERT INTO plan_events VALUES (?,?,?,?,?,?)',
                     (str(uuid.uuid4()), plan_id, doctor['id'], 'created', 'Tạo bản nháp từ đơn đã nhập', now))
    return {'id':plan_id, 'status':'draft'}


@router.post('/plans/{plan_id}/approve')
def approve_plan(plan_id: str, doctor=Depends(require_role('doctor'))):
    with connection() as conn:
        plan = get_plan(conn,plan_id)
        if plan['doctor_id'] != doctor['id']:
            raise HTTPException(403, 'Chỉ bác sĩ tạo lịch được duyệt lịch này')
        if plan['status'] != 'draft':
            raise HTTPException(409, 'Lịch đã được duyệt')
        now = datetime.now(timezone.utc).isoformat()
        conn.execute("UPDATE plans SET status='approved',approved_at=? WHERE id=?", (now,plan_id))
        conn.execute('INSERT INTO plan_events VALUES (?,?,?,?,?,?)',
                     (str(uuid.uuid4()), plan_id, doctor['id'], 'approved', 'Bác sĩ duyệt lịch theo đơn', now))
    return {'id':plan_id,'status':'approved'}


@router.get('/patients/{patient_id}')
def list_plans(patient_id: str, user=Depends(get_current_user)):
    if user['role'] not in ('doctor', 'user'):
        raise HTTPException(403, 'Chỉ bệnh nhân và bác sĩ phụ trách xem lịch')
    enforce_user_ownership(patient_id,user)
    now = datetime.now(VN)
    with connection() as conn:
        plans = conn.execute('SELECT * FROM plans WHERE patient_id=? ORDER BY created_at DESC',(patient_id,)).fetchall()
        if user['role'] == 'doctor':
            plans = [row for row in plans if row['doctor_id'] == user['id']]
        result=[]
        for row in plans:
            plan=dict(row)
            if user['role']=='user' and plan['status']=='draft':
                continue
            payload=json.loads(plan.pop('payload'))
            saved={r['due_at']:dict(r) for r in conn.execute('SELECT * FROM doses WHERE plan_id=?',(plan['id'],))}
            schedule=[]
            if plan['status']=='approved':
                for due in versioned_schedule(conn, row):
                    record=saved.get(due)
                    schedule.append({'due_at':due,'status':record['status'] if record else ('overdue' if datetime.fromisoformat(due)<now else 'scheduled')})
            due_count=sum(datetime.fromisoformat(r['due_at'])<=now for r in schedule)
            taken=sum(r['status']=='taken' and datetime.fromisoformat(r['due_at'])<=now for r in schedule)
            missed_streak = current_streak = 0
            for item in sorted((r for r in schedule if datetime.fromisoformat(r['due_at']) <= now), key=lambda r: r['due_at']):
                current_streak = current_streak + 1 if item['status'] == 'skipped' else 0
                missed_streak = max(missed_streak, current_streak)
            events=[dict(r) for r in conn.execute('SELECT actor_id,action,reason,created_at FROM plan_events WHERE plan_id=? ORDER BY created_at', (plan['id'],))]
            result.append({**plan,**payload,'events':events,'schedule':schedule,'adherence':{'due':due_count,'taken':taken,'rate':taken/due_count if due_count else None,'missed_streak':missed_streak}})
    glucose_logs = []
    if user['role'] == 'doctor' and result:
        from src.diabetes.glucose_tracker import get_logs
        glucose_logs = get_logs(patient_id, limit=50, days=90)
    return {'plans':result,'glucose_logs':glucose_logs,'timezone':'Asia/Ho_Chi_Minh','disclaimer':'Tỷ lệ và dữ liệu đường huyết chỉ để đối chiếu; không chứng minh hiệu quả thuốc và không phải đề xuất đổi liều. Không tự đổi liều hoặc uống bù.'}


@router.post('/plans/{plan_id}/doses')
def record_dose(plan_id: str, body: DoseRecord, user=Depends(get_current_user)):
    due=body.due_at.astimezone(VN).isoformat()
    with connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        plan=get_plan(conn,plan_id)
        if user['role']!='user' or plan['patient_id']!=user['id']:
            raise HTTPException(403,'Chỉ bệnh nhân xác nhận việc dùng thuốc của mình')
        if plan['status']!='approved':
            raise HTTPException(409,'Lịch chưa được bác sĩ duyệt')
        if due not in set(versioned_schedule(conn, plan)):
            raise HTTPException(422,'Thời điểm không thuộc lịch đã duyệt')
        if body.due_at > datetime.now(timezone.utc):
            raise HTTPException(422,'Chưa tới giờ xác nhận liều này')
        try:
            conn.execute('INSERT INTO doses VALUES (?,?,?,?,?)',(plan_id,due,body.status,datetime.now(timezone.utc).isoformat(),user['id']))
        except sqlite3.IntegrityError:
            raise HTTPException(409,'Liều này đã được ghi nhận; liên hệ bác sĩ nếu cần sửa')
    return {'status':body.status,'due_at':due}

class StopPlan(BaseModel):
    reason: str = Field(min_length=1, max_length=500)

    @field_validator('reason')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('Cần ghi lý do dừng lịch')
        return value.strip()


@router.post('/plans/{plan_id}/stop')
def stop_plan(plan_id: str, body: StopPlan, doctor=Depends(require_role('doctor'))):
    with connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        plan = get_plan(conn, plan_id)
        if plan['doctor_id'] != doctor['id']:
            raise HTTPException(403, 'Chỉ bác sĩ tạo lịch được dừng lịch này')
        if plan['status'] != 'approved':
            raise HTTPException(409, 'Chỉ dừng lịch đang áp dụng')
        conn.execute("UPDATE plans SET status='stopped' WHERE id=?", (plan_id,))
        conn.execute('INSERT INTO plan_events VALUES (?,?,?,?,?,?)',
                     (str(uuid.uuid4()), plan_id, doctor['id'], 'stopped', body.reason, datetime.now(timezone.utc).isoformat()))
    return {'id': plan_id, 'status': 'stopped'}


class Symptoms(BaseModel, extra='forbid', str_strip_whitespace=True):
    symptoms: str = Field(min_length=1, max_length=1000)
    severe: bool = False


class ChangeTimes(BaseModel, extra='forbid'):
    times: list[str] = Field(min_length=1, max_length=6)

    @field_validator('times')
    @classmethod
    def valid_times(cls, values):
        return _validate_times(values)


class Decision(BaseModel, extra='forbid'):
    decision: Literal['approved', 'rejected']


class Recipient(BaseModel, extra='forbid'):
    recipient: str | None = Field(default=None, min_length=1, max_length=100)


def owned_plan(conn, plan_id, user, active=True):
    plan = get_plan(conn, plan_id)
    owner = {'doctor': plan['doctor_id'], 'user': plan['patient_id']}.get(user['role'])
    if owner != user['id']:
        raise HTTPException(403, 'Không có quyền với lịch này')
    if active and plan['status'] != 'approved':
        raise HTTPException(409, 'Cần lịch đã duyệt đang áp dụng')
    return plan


@router.get('/plans/{plan_id}/report')
def medication_report(plan_id: str, user=Depends(get_current_user)):
    with connection() as conn:
        conn.execute('BEGIN')
        plan = owned_plan(conn, plan_id, user, active=False)
        if plan['status'] == 'draft' and user['role'] == 'user':
            raise HTTPException(403, 'Lịch chưa được duyệt')
        return followup.report(conn, plan_id)


@router.get('/escalations')
def escalation_inbox(doctor=Depends(require_role('doctor'))):
    with connection() as conn:
        cases = conn.execute("""SELECT symptoms.*, plans.patient_id FROM symptoms JOIN plans ON plans.id=symptoms.plan_id
            WHERE assigned_to=? AND emergency=1 ORDER BY symptoms.rowid DESC""", (doctor['id'],))
        return {'cases': [dict(row) for row in cases]}


@router.post('/plans/{plan_id}/symptoms', status_code=201)
def report_symptoms(plan_id: str, body: Symptoms, patient=Depends(require_role('user'))):
    case = uuid.uuid4().hex
    stamp = datetime.now(VN).isoformat()
    emergency = followup.urgent(body.symptoms, body.severe)
    with connection() as conn:
        followup.start_delivery(conn)
        plan = owned_plan(conn, plan_id, patient, active=False)
        if plan['status'] == 'draft':
            raise HTTPException(403, 'Lịch chưa được duyệt')
        conn.execute('INSERT INTO symptoms VALUES (?,?,?,?,?,?,?)',
                     (case, plan_id, patient['id'], plan['doctor_id'], body.symptoms, emergency, stamp))
        if emergency:
            followup.notify(conn, plan['doctor_id'], 'medication_escalation', 'Ca thuốc cần xử lý khẩn',
                            'Mở mục Lịch thuốc để xem ca được giao.', stamp)
            followup.alert_family(conn, plan, case, stamp)
    return {'id': case, 'emergency': emergency, 'message': followup.WARNING if emergency else 'Đã ghi nhận triệu chứng.'}


@router.put('/plans/{plan_id}/family/{kind}')
def set_recipient(plan_id: str, kind: Literal['permission', 'consent'], body: Recipient, user=Depends(get_current_user)):
    required_role = 'doctor' if kind == 'permission' else 'user'
    if user['role'] != required_role:
        raise HTTPException(403, 'Không có quyền xác nhận')
    with connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        plan = owned_plan(conn, plan_id, user)
        if body.recipient:
            account = get_user_by_id(body.recipient)
            if not account or not account['is_active'] or account['role'] != 'user' or account['id'] == plan['patient_id']:
                raise HTTPException(422, 'Cần tài khoản người thân hợp lệ')
        conn.execute('INSERT INTO family_permissions VALUES (?,?,?,?,?)',
                     (plan_id, kind, body.recipient, user['id'], datetime.now(VN).isoformat()))
        return followup.family_settings(conn, plan_id)


@router.post('/plans/{plan_id}/changes', status_code=201)
def request_change(plan_id: str, body: ChangeTimes, patient=Depends(require_role('user'))):
    with connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        plan = owned_plan(conn, plan_id, patient)
        payload = json.loads(plan['payload'])
        if len(body.times) != len(payload['times']) or body.times == payload['times']:
            raise HTTPException(422, 'Chỉ đề nghị đổi giờ, giữ số lần dùng trong ngày')
        if payload['end_date'] <= datetime.now(VN).date().isoformat():
            raise HTTPException(409, 'Không còn ngày áp dụng giờ mới')
        request_id = uuid.uuid4().hex
        proposed = json.dumps({**payload, 'times': body.times}, ensure_ascii=False)
        try:
            conn.execute("""INSERT INTO schedule_changes
                (id,plan_id,actor_id,before_json,proposed_json,status,created_at)
                VALUES (?,?,?,?,?,'pending',?)""",
                         (request_id, plan_id, patient['id'], plan['payload'], proposed, datetime.now(VN).isoformat()))
        except sqlite3.IntegrityError:
            raise HTTPException(409, 'Đã có yêu cầu chờ duyệt')
    return {'id': request_id, 'status': 'pending'}


@router.post('/plans/{plan_id}/changes/{change_id}/decision')
def decide_change(plan_id: str, change_id: str, body: Decision, doctor=Depends(require_role('doctor'))):
    with connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        plan = owned_plan(conn, plan_id, doctor, active=False)
        change = conn.execute('SELECT * FROM schedule_changes WHERE id=? AND plan_id=?', (change_id, plan_id)).fetchone()
        if not change:
            raise HTTPException(404, 'Không tìm thấy yêu cầu')
        if change['status'] != 'pending':
            raise HTTPException(409, 'Yêu cầu đã xử lý')
        now = datetime.now(VN)
        after = plan['payload']
        effective = None
        if body.decision == 'approved':
            effective = (now.date() + timedelta(days=1)).isoformat()
            if plan['status'] != 'approved' or effective > json.loads(after)['end_date'] or after != change['before_json']:
                raise HTTPException(409, 'Lịch không còn phù hợp với đề nghị')
            after = change['proposed_json']
            conn.execute('UPDATE plans SET payload=? WHERE id=?', (after, plan_id))
        conn.execute("""UPDATE schedule_changes SET status=?, after_json=?, reviewer=?, decided_at=?, effective_date=?
                        WHERE id=?""", (body.decision, after, doctor['id'], now.isoformat(), effective, change_id))
    return {'status': body.decision, 'effective_date': effective}
