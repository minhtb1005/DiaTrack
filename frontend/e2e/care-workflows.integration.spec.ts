import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import {test,expect} from '@playwright/test';
const api=`http://127.0.0.1:${process.env.TRIAGE_E2E_API_PORT||8108}`;
async function login(page:any,username:string,password:string){await page.goto('/login');await page.getByLabel('Tên đăng nhập').fill(username);await page.locator('#account-password').fill(password);await page.getByRole('button',{name:'Đăng nhập'}).click();await expect(page).toHaveURL(/tracker/)}
async function patient(browser:any,prefix:string){const context=await browser.newContext();const page=await context.newPage();const username=`${prefix}_${Date.now()}`;await page.goto('/register');await page.getByLabel('Tên đăng nhập').fill(username);await page.locator('#account-password').fill('Patient@12345');await page.getByLabel('Loại đái tháo đường theo hồ sơ của bạn').selectOption('type2');await page.getByRole('button',{name:'Tạo tài khoản'}).click();await expect(page).toHaveURL(/onboarding\/voice/);const me=await context.request.get(`${api}/v1/auth/me`);return {context,page,id:(await me.json()).id}}
test('SOAP audio to signed PDF keeps evidence, review, diff and audit', async ({browser}, testInfo) => {
  test.setTimeout(240_000);
  const root = path.resolve(__dirname, '../..');
  const doctor = await browser.newContext(), patientContext = await browser.newContext();
  const outsider = await browser.newContext();
  const otherPatient = await patient(browser, 'soap_other');
  try {
    const p = await patientContext.newPage(), d = await doctor.newPage();
    await login(p, 'soap_patient', 'Patient@12345');
    const id = (await (await patientContext.request.get(`${api}/v1/auth/me`)).json()).id;
    await login(d, 'care_doctor', 'Doctor@12345');
    await login(await outsider.newPage(), 'other_medication_doctor', 'Doctor@12345');
    const glucose = await patientContext.request.post(`${api}/v1/glucose`, {data:{user_id:id, value_mgdl:142, context:'fasting'}});
    expect(glucose.ok()).toBeTruthy();
    const today = new Date().toISOString().slice(0,10);
    const medication = await doctor.request.post(`${api}/v1/medications/plans`, {data:{
      patient_id:id, medicine:'Metformin', prescribed_dose:'theo đơn thử', prescription_reference:'đơn tổng hợp',
      times:['08:00'], start_date:today, end_date:today,
    }});
    expect(medication.ok()).toBeTruthy();
    expect((await doctor.request.post(`${api}/v1/medications/plans/${(await medication.json()).id}/approve`)).ok()).toBeTruthy();

    await d.goto('/soap');
    await d.getByLabel('Mã bệnh nhân').fill(id);
    const recognized = d.waitForResponse(r => r.url().includes('/v1/voice/transcribe'), {timeout:120_000});
    await d.getByLabel('Audio buổi khám').setInputFiles(path.join(root, 'tests/fixtures/soap-visit-vi.wav'));
    const response = await recognized;
    expect(response.ok(), await response.text()).toBeTruthy();
    const raw = (await response.json()).text;
    expect(raw.toLowerCase()).toContain('khát nước');
    expect(raw.toLowerCase()).toContain('buổi sáng tôi thấy mệt');
    await expect(d.getByLabel('Transcript')).toHaveValue(raw);
    const confirmed = 'Tôi thường xuyên khát nước. Buổi sáng tôi thấy mệt.';
    await d.getByLabel('Transcript').fill(confirmed);
    await d.getByRole('button',{name:'Tạo nháp'}).click();
    await expect(d.getByLabel('Objective')).toHaveValue(/142.0 mg\/dL/);
    await expect(d.getByLabel('Plan')).toHaveValue('');
    await expect(d.getByLabel('Assessment')).toHaveValue(/không phải chẩn đoán/);
    await expect(d.getByTestId('soap-draft')).toContainText('biến chứng, hạ đường huyết');
    const noteId = await d.getByLabel('Mã hồ sơ').inputValue();
    const base = `${api}/v1/soap/drafts/${noteId}`;
    const draft = await (await doctor.request.get(base)).json();
    expect(draft.evidence).toEqual(expect.arrayContaining([
      {type:'transcript', text:confirmed}, {type:'glucose_log', id:(await glucose.json()).id},
    ]));
    expect((await otherPatient.context.request.get(base)).status()).toBe(403);
    expect((await patientContext.request.get(base + '/review')).status()).toBe(403);
    expect((await doctor.request.get(base + '/export')).status()).toBe(400);
    await p.goto('/soap');
    await expect(p.getByLabel('Mã bệnh nhân')).toHaveCount(0);
    await p.getByLabel('Mã hồ sơ').fill(noteId);
    await p.getByRole('button',{name:'Mở hồ sơ'}).click();
    await expect(p.getByLabel('Subjective')).toBeDisabled();
    await expect(p.getByLabel('Plan')).toBeDisabled();
    await d.getByRole('button',{name:'Kiểm tra hồ sơ'}).click();
    const review = d.getByTestId('soap-review');
    await expect(review).toContainText('Metformin');
    await expect(review).toContainText('7.2%');
    await expect(review.getByRole('link',{name:/E11.x/})).toHaveAttribute('href', /icd\.who\.int/);
    await d.getByLabel('Assessment').fill('Bác sĩ đã kiểm tra dữ kiện.');
    const plan = 'Kế hoạch thử do bác sĩ nhập';
    await d.getByLabel('Plan').fill(plan);
    const edited = d.waitForResponse(r => r.url() === base && r.request().method() === 'PUT');
    await d.getByRole('button',{name:'Lưu chỉnh sửa'}).click();
    expect((await edited).ok()).toBeTruthy();
    await d.getByRole('button',{name:'Kiểm tra hồ sơ'}).click();
    await expect(review).toContainText('Thay đổi: 2');
    await expect(review).toContainText('created → edited');
    const reviewed = await (await doctor.request.get(base + '/review')).json();
    expect(reviewed.diff).toContainEqual({field:'plan', before:'', after:plan});
    expect(reviewed.note.assessment).not.toContain('E11.x');
    await d.getByRole('button',{name:'Ký duyệt'}).click();
    const button = d.getByRole('button',{name:'Xuất PDF bàn giao'});
    await expect(button).toBeVisible();
    const saved = await (await doctor.request.get(base)).json();
    expect(saved.status).toBe('signed');
    const downloading = d.waitForEvent('download');
    const exporting = d.waitForResponse(r => r.url() === base + '/export');
    await button.click();
    expect((await exporting).headers()['content-type']).toBe('application/pdf');
    const download = await downloading;
    expect(download.suggestedFilename()).toBe(`soap-${noteId}.pdf`);
    const file = testInfo.outputPath(download.suggestedFilename());
    await download.saveAs(file);
    expect(fs.readFileSync(file).subarray(0,5).toString()).toBe('%PDF-');
    const python = process.env.PYTHON_BIN || (process.platform === 'win32' ? path.join(root,'.venv/Scripts/python.exe') : 'python3');
    const text = execFileSync(python, ['-X','utf8','-c',
      'import fitz,sys; print(" ".join(" ".join(p.get_text(flags=fitz.TEXTFLAGS_TEXT & ~fitz.TEXT_PRESERVE_LIGATURES) for p in fitz.open(sys.argv[1])).split()))',file],
      {encoding:'utf8'});
    for (const key of ['id','patient_id','subjective','objective','assessment','plan','signed_by','signed_at']) {
      expect(saved[key]).toBeTruthy();
      expect(text).toContain(saved[key]);
    }
    expect(text).toContain('Thuốc đã duyệt: Metformin');
    expect(text).toContain('HbA1c xét nghiệm: 7.2%');
    for (const denied of [patientContext, outsider]) {
      expect((await denied.request.get(base + '/export')).status()).toBe(403);
    }
    expect((await doctor.request.put(base,{data:{...saved,plan:'Sửa sau ký'}})).status()).toBe(409);
  } finally {
    await Promise.all([doctor.close(), patientContext.close(), outsider.close(), otherPatient.context.close()]);
  }
});
test('nutrition scenarios use sourced approved version for grocery list',async({browser})=>{const p=await patient(browser,'meal');const other=await patient(browser,'meal_other');const expert=await browser.newContext();const e=await expert.newPage();try{const initialProfile=await (await p.context.request.get(`${api}/v1/nutrition/profile/${p.id}`)).json();expect(initialProfile.status).toBe('unknown');expect(initialProfile.confirmed_no_allergies).toBe(false);await p.page.goto('/nutrition');await expect(p.page.getByText(/không nhịn ăn hoặc đổi thuốc/)).toBeVisible();await p.page.getByLabel('Sở thích').fill('ăn chay');await p.page.getByRole('button',{name:'Lưu hồ sơ'}).click();await expect(p.page.getByRole('status')).toHaveText('Đã lưu');const partialProfile=await (await p.context.request.get(`${api}/v1/nutrition/profile/${p.id}`)).json();expect(partialProfile.preferences).toEqual(['ăn chay']);expect(partialProfile.confirmed_no_allergies).toBe(false);await p.page.getByLabel('Dị ứng',{exact:true}).fill('trà sữa');await expect(p.page.getByLabel('Tôi xác nhận không có dị ứng thực phẩm nào')).toBeDisabled();await p.page.getByRole('button',{name:'Lưu hồ sơ'}).click();await expect(p.page.getByRole('status')).toHaveText('Đã lưu');await p.page.reload();await expect(p.page.getByLabel('Dị ứng',{exact:true})).toHaveValue('trà sữa');await expect(p.page.getByLabel('Sở thích')).toHaveValue('ăn chay');expect((await other.context.request.get(`${api}/v1/nutrition/profile/${p.id}`)).status()).toBe(403);expect((await other.context.request.post(`${api}/v1/nutrition/meal-plans`,{data:{patient_id:p.id,foods:[{food_id:'BEV002',grams:100}]}})).status()).toBe(403);await p.page.getByLabel('Mã món').fill('BEV001');await p.page.getByRole('button',{name:'Tạo thực đơn nháp'}).click();await expect(p.page.getByRole('status')).toContainText('409');await p.page.getByLabel('Tình huống').selectOption('tet');await p.page.getByLabel('Mã món').fill('BEV002');await p.page.getByRole('button',{name:'Tra món Việt'}).click();await expect(p.page.getByText(/energy_kcal/)).toBeVisible();await p.page.getByRole('button',{name:'Tạo thực đơn nháp'}).click();await expect(p.page.getByText('Tình huống: tet')).toBeVisible();await expect(p.page.getByText(/nguồn USDA Branded/)).toBeVisible();const id=await p.page.getByLabel('Mã thực đơn').inputValue();await login(e,'care_specialist','Specialist@12345');await e.goto('/nutrition');await e.getByLabel('Mã thực đơn').fill(id);await e.getByRole('button',{name:'Mở thực đơn'}).click();await e.getByLabel('Khối lượng chỉnh sửa (g)').fill('150');await e.getByRole('button',{name:'Lưu chỉnh sửa'}).click();await expect(e.getByText(/carb 15.75 g/)).toBeVisible();await e.getByRole('button',{name:'Duyệt thực đơn'}).click();await expect(e.getByText('Đã được chuyên gia duyệt')).toBeVisible();await p.page.getByRole('button',{name:'Mở thực đơn'}).click();await p.page.getByRole('button',{name:'Tạo danh sách mua'}).click();await expect(p.page.getByText('Danh sách mua từ phiên bản 2')).toBeVisible();await expect(p.page.getByText(/150 g · dinh dưỡng đã biết/)).toBeVisible();const postMeal=await (await p.context.request.post(`${api}/v1/glucose`,{data:{user_id:p.id,value_mgdl:165,context:'post_meal_2h'}})).json();await p.page.getByLabel('ID số đo sau ăn 2 giờ (không bắt buộc)').fill(String(postMeal.id));await p.page.getByRole('button',{name:'Ghi bữa ăn'}).click();await p.page.getByRole('button',{name:'Tải nhật ký'}).click();await expect(p.page.getByText(`số đo liên kết ${postMeal.id}`)).toBeVisible();const mealLogs=await (await p.context.request.get(`${api}/v1/nutrition/meal-logs/${p.id}`)).json();expect(mealLogs.logs[0].glucose_log_id).toBe(postMeal.id);expect(mealLogs.logs[0].eaten_at).toBeTruthy();await p.page.getByLabel('Tình huống').selectOption('vegetarian');await p.page.getByLabel('Khối lượng (g)').fill('80');await p.page.getByRole('button',{name:'Tạo thực đơn nháp'}).click();const official=await (await p.context.request.get(`${api}/v1/nutrition/meal-plans/${id}/grocery-list`)).json();expect(official.version).toBe(2);expect(official.items[0].grams).toBe(150);await p.page.getByLabel('Mã món').fill('NOT_IN_DATASET');await p.page.getByRole('button',{name:'Tạo thực đơn nháp'}).click();await expect(p.page.getByText(/năng lượng không rõ/)).toBeVisible()}finally{await p.context.close();await other.context.close();await expert.close()}});
test('booking source, contention, reschedule, reminder and coordination persist end to end',async({browser})=>{
 const p=await patient(browser,'book'),other=await patient(browser,'book_other'),unclear=await patient(browser,'book_unclear');const reception=await browser.newContext();const r=await reception.newPage();
 try{
  await p.page.goto('/bookings');for(const need of ['khám mắt do đái tháo đường','kiểm tra thận','khám nội tiết đái tháo đường']){await p.page.getByLabel('Nhu cầu khám').fill(need);await p.page.getByRole('button',{name:'Tìm lịch'}).click();await expect(p.page.getByText(need.includes('nội tiết')?'Nội tiết chung':'Biến chứng ĐTĐ',{exact:false}).first()).toBeVisible()}
  const source=await p.page.getByRole('link',{name:'Mở nguồn lịch'}).getAttribute('href');expect(source).toContain('/v1/bookings/roster');expect((await p.context.request.get(source!)).status()).toBe(200);
  await p.page.getByRole('button',{name:'Giữ chỗ'}).click();const id=(await p.page.getByText(/Mã lịch:/).textContent())!.split(': ')[1];const held=await (await p.context.request.get(`${api}/v1/bookings/${id}`)).json();
  const conflict=await other.context.request.post(`${api}/v1/bookings/hold`,{data:{specialty:held.specialty,doctor_id:held.doctor_id,slot_date:held.slot_date,slot_time:held.slot_time,source:held.source}});expect(conflict.status()).toBe(409);const alternative=(await conflict.json()).detail.alternatives[0];expect(alternative.slots.some((x:any)=>x.date===held.slot_date&&x.time===held.slot_time)).toBe(false);expect((await other.context.request.get(`${api}/v1/bookings/${id}`)).status()).toBe(403);
  await p.page.getByRole('button',{name:'Xác nhận yêu cầu'}).click();await login(r,'booking_receptionist','Reception@12345');await r.goto('/bookings');await expect(r.getByText('Lịch chờ duyệt: 1')).toBeVisible();await r.getByRole('button',{name:'Duyệt lịch'}).click();await expect(r.getByText('Lịch chờ duyệt: 0')).toBeVisible();
  await p.page.getByLabel('Mã lịch hiện tại (khi đổi lịch)').fill(id);await p.page.getByRole('button',{name:'Tải lịch hiện tại'}).click();await expect(p.page.getByText('Trạng thái: approved')).toBeVisible();await p.page.getByRole('button',{name:/Chọn/}).nth(1).click();await p.page.getByLabel('Đồng ý nhận nhắc hẹn trong ứng dụng').check();const replacementResponse=p.page.waitForResponse((x:any)=>x.url().endsWith('/v1/bookings/hold')&&x.request().method()==='POST');await p.page.getByRole('button',{name:'Yêu cầu đổi lịch'}).click();const replacement=(await (await replacementResponse).json()).id;await p.page.getByRole('button',{name:'Xác nhận yêu cầu'}).click();await r.reload();await expect(r.getByText('Lịch chờ duyệt: 1')).toBeVisible();await r.getByRole('button',{name:'Duyệt lịch'}).click();await expect(r.getByText('Lịch chờ duyệt: 0')).toBeVisible();expect((await (await p.context.request.get(`${api}/v1/bookings/${id}`)).json()).status).toBe('rescheduled');expect((await (await p.context.request.get(`${api}/v1/bookings/${replacement}`)).json()).status).toBe('approved');
  const pendingSuggestion=await (await other.context.request.post(`${api}/v1/bookings/suggest`,{data:{need:'nội tiết'}})).json();const pendingDoctor=pendingSuggestion.suggestions[0],pendingSlot=pendingDoctor.slots[0];const pending=await (await other.context.request.post(`${api}/v1/bookings/hold`,{data:{specialty:pendingSuggestion.specialty_code,doctor_id:pendingDoctor.doctor_id,slot_date:pendingSlot.date,slot_time:pendingSlot.time,source:pendingSuggestion.source}})).json();await other.context.request.post(`${api}/v1/bookings/${pending.id}/confirm`);await unclear.page.goto('/bookings');await unclear.page.getByLabel('Nhu cầu khám').fill('không rõ');await unclear.page.getByRole('button',{name:'Tìm lịch'}).click();await unclear.page.getByRole('button',{name:'Giữ chỗ'}).click();await r.reload();await expect(r.getByText('Lịch chờ duyệt: 1')).toBeVisible();await expect(r.getByText('Ca cần người xử lý: 1')).toBeVisible();await r.getByRole('button',{name:'Đã xử lý'}).click();await expect(r.getByText('Ca cần người xử lý: 0')).toBeVisible();await expect(r.getByText('Đã duyệt: 1 · tỷ lệ có nguồn: 1')).toBeVisible();
  await r.getByRole('button',{name:'Chạy nhắc hẹn đến hạn'}).click();await expect(r.getByRole('status')).toHaveText('Đã gửi 1 nhắc hẹn qua in_app');await r.getByRole('button',{name:'Chạy nhắc hẹn đến hạn'}).click();await expect(r.getByRole('status')).toHaveText('Đã gửi 0 nhắc hẹn qua in_app');
  const dashJson=await (await reception.request.get(`${api}/v1/bookings/coordination/dashboard`)).json();expect(dashJson.approved_count).toBe(1);expect(dashJson.sourced_specialty_rate).toBe(1);expect(JSON.stringify(dashJson.needs_human)).not.toContain('patient_id');expect(JSON.stringify(dashJson.pending)).not.toContain('patient_id');
  await other.page.goto('/bookings');await other.page.getByLabel('Nhu cầu khám').fill('đau ngực và lơ mơ');await other.page.getByRole('button',{name:'Tìm lịch'}).click();await expect(other.page.getByText(/Có dấu hiệu cảnh báo: gọi 115/)).toBeVisible();
  for(let round=0;round<40;round++){
   const sug=await (await other.context.request.post(`${api}/v1/bookings/suggest`,{data:{need:'khám mắt do đái tháo đường'}})).json();
   if(!sug.suggestions.length)break;
   await Promise.all(sug.suggestions.flatMap((doc:any)=>doc.slots.map((s:any)=>other.context.request.post(`${api}/v1/bookings/hold`,{data:{specialty:sug.specialty_code,doctor_id:doc.doctor_id,slot_date:s.date,slot_time:s.time,source:sug.source}}))));
  }
  await other.page.getByLabel('Nhu cầu khám').fill('khám mắt do đái tháo đường');await other.page.getByRole('button',{name:'Tìm lịch'}).click();await expect(other.page.getByText('Hết lịch phù hợp, vui lòng chọn thời gian khác.')).toBeVisible();await expect(other.page.getByRole('button',{name:'Giữ chỗ'})).toHaveCount(0);
 }finally{await p.context.close();await other.context.close();await unclear.context.close();await reception.close()}
});

test('task-14 medication escalation retries and approved schedule history', async ({browser})=>{
  const p=await patient(browser,'escalation');
  const doctor=await browser.newContext();
  const admin=await browser.newContext();
  const d=await doctor.newPage();
  try {
    await login(d,'medication_doctor','Doctor@12345');
    const format=(ms:number)=>new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Ho_Chi_Minh'}).format(new Date(ms));
    const today=format(Date.now());
    const body={patient_id:p.id,medicine:'Insulin thử nghiệm',prescribed_dose:'Theo đơn đã nhập',
      prescription_reference:'T14 TEST',times:['00:00'],start_date:today,end_date:format(Date.now()+2*86400000),max_retries:2};
    const created=await doctor.request.post(api+'/v1/medications/plans',{data:body});
    expect(created.status()).toBe(201);
    const base=api+'/v1/medications/plans/'+(await created.json()).id;
    expect((await doctor.request.post(base+'/approve')).ok()).toBeTruthy();
    await p.page.goto('/medications');
    await p.page.getByLabel('Triệu chứng khi dùng thuốc').fill('Hạ đường huyết nặng');
    await p.page.getByRole('button',{name:'Báo tác dụng phụ'}).click();
    await expect(p.page.getByRole('alert').filter({hasText:'Gọi 115'})).toBeVisible();
    await d.goto('/medications');
    await expect(d.getByRole('region',{name:'Ca khẩn được giao'})).toContainText('Hạ đường huyết nặng');
    await d.getByRole('button',{name:'Mở lịch bệnh nhân'}).first().click();
    expect((await admin.request.post(api+'/v1/auth/login-json',{data:{username:'live_admin',password:'TestAdmin@123'}})).ok()).toBeTruthy();
    for(const clock of ['00:00','00:30','01:00','02:00']){
      expect((await admin.request.post(api+'/v1/medications/reminders/run',{params:{now:today+'T'+clock+':00+07:00'}})).ok()).toBeTruthy();
    }
    const report=async()=>(await p.context.request.get(base+'/report')).json();
    const log=await report();
    expect(log.reminders.map((e:any)=>e.kind)).toEqual(['due','retry_1','retry_2']);
    expect(log.family_decisions.map((e:any)=>e.outcome)).toEqual(['missing_consent','missing_consent']);
    const listing=async()=>(await (await p.context.request.get(api+'/v1/medications/patients/'+p.id)).json()).plans[0];
    await p.page.getByLabel(/Giờ đề nghị/).fill('20:00');
    await p.page.getByRole('button',{name:'Gửi yêu cầu đổi giờ'}).click();
    await expect(p.page.getByText(/Chờ duyệt · Giờ trước/)).toBeVisible();
    expect((await listing()).times).toEqual(['00:00']);
    await d.reload();
    await d.getByRole('button',{name:'Mở lịch bệnh nhân'}).first().click();
    await d.getByRole('button',{name:'Duyệt đổi giờ'}).click();
    await expect(d.getByText(/Giờ sau 20:00/)).toBeVisible();
    await p.page.reload();
    await expect(p.page.getByText(/Đã duyệt · Giờ trước 00:00/)).toBeVisible();
    const plan=await listing();
    expect(plan).toMatchObject({times:['20:00'],prescribed_dose:body.prescribed_dose,status:'approved'});
    const change=(await report()).changes[0];
    expect(change.before).toEqual(body);
    expect(change.after).toEqual({...body,times:['20:00']});
    expect(change.reviewer).toBe(plan.doctor_id);
  } finally {await p.context.close();await doctor.close();await admin.close();}
});
