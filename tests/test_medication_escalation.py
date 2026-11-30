from datetime import datetime, timedelta

import pytest

from src.medications import router as medication


@pytest.fixture
def care(client, make_user, doctor_user, tmp_path, monkeypatch):
    monkeypatch.setattr(medication, 'DB_PATH', tmp_path / 'followup.db')
    patient, token = make_user()
    relative, relative_token = make_user()
    day = datetime.now(medication.VN).date()
    body = dict(patient_id=patient['id'], medicine='Insulin mô phỏng', times=['00:00'],
                prescribed_dose='Theo đơn thử', prescription_reference='TEST', max_retries=2,
                start_date=day.isoformat(), end_date=(day + timedelta(days=3)).isoformat())

    def call(method, url, actor, data=None, expected=200):
        response = client.request(method, url, headers={'Authorization': 'Bearer ' + actor}, json=data)
        assert response.status_code == expected, response.text
        return response.json()

    doctor = doctor_user['token']
    created = call('POST', '/v1/medications/plans', doctor, body, 201)
    path = '/v1/medications/plans/' + created['id']
    call('POST', path + '/approve', doctor)
    return call, path, token, doctor, relative, relative_token, body


def test_emergency_inbox_and_isolation(care):
    call, path, patient, doctor, relative, stranger, body = care
    danger_signs = ['Hạ đường huyết nặng', 'Tụt đường huyết nặng', 'Tôi bị co giật', 'Sưng lưỡi khó thở']
    for symptom in danger_signs:
        case = call('POST', path+'/symptoms', patient, {'symptoms':symptom}, 201)
        assert case['emergency'] and '115' in case['message'] and 'Không tự đổi liều' in case['message']
        inbox = call('GET', '/v1/medications/escalations', doctor)['cases']
        assert any(c['id'] == case['id'] and c['patient_id'] == body['patient_id'] for c in inbox)
    assert not call('POST',path+'/symptoms',patient,{'symptoms':'Hơi buồn nôn'},201)['emergency']
    report = call('GET', path+'/report', patient)
    assert len(report['symptoms']) == len(danger_signs)+1
    assert [d['outcome'] for d in report['family_decisions']] == ['missing_consent']*len(danger_signs)
    for method, suffix, data in [('GET','/report',None), ('POST','/symptoms',{'symptoms':'co giật'}),
                                 ('POST','/changes',{'times':['10:00']}),
                                 ('PUT','/family/consent',{'recipient':relative['id']}),
                                 ('POST','/changes/unknown/decision',{'decision':'approved'})]:
        call(method,path+suffix,stranger,data,403)
    call('GET','/v1/medications/escalations',patient,expected=403)
    plan = call('GET','/v1/medications/patients/'+body['patient_id'],patient)['plans'][0]
    assert plan['status'] == 'approved' and plan['prescribed_dose'] == body['prescribed_dose']
    assert plan['times'] == body['times']


def test_family_permission_and_revocation(care):
    call,path,patient,doctor,relative,relative_token,_ = care
    recipient = {'recipient':relative['id']}
    call('PUT',path+'/family/permission',patient,recipient,403)
    call('PUT',path+'/family/consent',doctor,recipient,403)
    call('PUT',path+'/family/consent',patient,recipient)
    def alert():
        call('POST',path+'/symptoms',patient,{'symptoms':'cần giúp đỡ','severe':True},201)
        return call('GET',path+'/report',doctor)['family_decisions'][-1]['outcome']
    assert alert() == 'missing_permission'
    call('PUT',path+'/family/permission',doctor,recipient)
    assert alert() == 'sent'
    call('PUT',path+'/family/consent',patient,{'recipient':None})
    assert alert() == 'missing_consent'
    notifications = call('GET','/v1/auth/notifications',relative_token)['notifications']
    assert [n['type'] for n in notifications] == ['medication_family']
    call('GET',path+'/report',relative_token,expected=403)


def test_retry_clock_limit_response_and_reports(care):
    call,path,patient,doctor,_,_,body = care
    start = datetime.fromisoformat(body['start_date']+'T00:00:00+07:00')
    def tick(minutes):
        return medication.send_due_reminders(start+timedelta(minutes=minutes))
    assert [tick(i) for i in [-1,0,0,29,30,30,59,60,90]] == [0,1,0,0,1,0,0,1,0]
    report = call('GET',path+'/report',doctor)
    assert [r['kind'] for r in report['reminders']] == ['due','retry_1','retry_2']
    assert [r['outcome'] for r in report['family_decisions']] == ['missing_consent']
    tick(24*60)
    call('POST',path+'/doses',patient,{'due_at':start.isoformat(),'status':'skipped'})
    tick(24*60)
    daily = call('GET',path+'/report',patient)['daily']
    assert [r['version'] for r in daily] == [1,2]
    assert daily[0]['before'] is None and daily[0]['unanswered'] == 1
    assert daily[1]['before'] == dict(day=body['start_date'],due=1,taken=0,skipped=0,unanswered=1)
    assert daily[1]['skipped'] == 1 and daily[1]['unanswered'] == 0
    assert tick(24*60) == 0
    notifications = call('GET','/v1/auth/notifications',patient)['notifications']
    assert sum(n['type']=='medication_retry' for n in notifications) == 2


def test_response_before_retry(care):
    call,path,patient,_,_,_,body = care
    due = datetime.fromisoformat(body['start_date']+'T00:00:00+07:00')
    assert medication.send_due_reminders(due) == 1
    call('POST',path+'/doses',patient,{'due_at':due.isoformat(),'status':'taken'})
    assert medication.send_due_reminders(due+timedelta(hours=2)) == 0


def test_change_review_preserves_versions(care):
    call,path,patient,doctor,_,stranger,body = care
    def view():
        return call('GET','/v1/medications/patients/'+body['patient_id'],patient)['plans'][0]
    initial = view()
    call('POST',path+'/changes',patient,{'times':['20:00'],'prescribed_dose':'double'},422)
    call('POST',path+'/changes',patient,{'times':['10:00','20:00']},422)
    for decision in ['rejected','approved']:
        req = call('POST',path+'/changes',patient,{'times':['20:00']},201)
        assert req['status'] == 'pending' and view()['schedule'] == initial['schedule']
        call('POST',path+'/changes',patient,{'times':['21:00']},409)
        decide = path+'/changes/'+req['id']+'/decision'
        for token in [patient,stranger]:
            call('POST',decide,token,{'decision':decision},403)
        call('POST',decide,doctor,{'decision':decision})
        call('POST',decide,doctor,{'decision':decision},409)
        entry = call('GET',path+'/report',patient)['changes'][-1]
        assert entry['before'] == body and entry['proposed'] == {**body,'times':['20:00']}
        assert entry['reviewer'] == initial['doctor_id'] and entry['decided_at']
        assert entry['after'] == (entry['proposed'] if decision=='approved' else body)
        assert view()['times'] == entry['after']['times']
    updated = view()
    assert updated['schedule'][0] == initial['schedule'][0]
    assert all('T20:00:' in d['due_at'] for d in updated['schedule'][1:])


def test_unassigned_doctor_and_family_retry_delivery(care, admin_client):
    call,path,patient,doctor,relative,relative_token,body = care
    username = 'doc_' + relative['id'][:8]
    password = 'OtherDoc@123'
    call('POST','/v1/auth/register',admin_client['token'],
         {'username':username,'password':password,'role':'doctor'},201)
    outsider = call('POST','/v1/auth/login-json',admin_client['token'],
                    {'username':username,'password':password})['access_token']
    call('POST',path+'/symptoms',patient,{'symptoms':'co giật'},201)
    assert not call('GET','/v1/medications/escalations',outsider)['cases']
    call('GET',path+'/report',outsider,expected=403)
    req = call('POST',path+'/changes',patient,{'times':['15:00']},201)
    call('POST',path+'/changes/'+req['id']+'/decision',outsider,{'decision':'approved'},403)
    recipient = {'recipient':relative['id']}
    call('PUT',path+'/family/permission',outsider,recipient,403)
    call('PUT',path+'/family/permission',doctor,recipient)
    call('PUT',path+'/family/consent',patient,recipient)
    start = datetime.fromisoformat(body['start_date']+'T00:00:00+07:00')
    for minutes in [0,30,60,90]:
        medication.send_due_reminders(start+timedelta(minutes=minutes))
    alerts = call('GET','/v1/auth/notifications',relative_token)['notifications']
    assert [a['type'] for a in alerts] == ['medication_family']
