import { test, expect } from '@playwright/test';
import { execFileSync } from 'child_process';
import fs from 'fs';
import path from 'path';

const api = `http://127.0.0.1:${process.env.TRIAGE_E2E_API_PORT || 8108}`;
const runDir = process.env.TRIAGE_E2E_DB_DIR!;
const winPython = path.resolve(__dirname, '../../.venv/Scripts/python.exe');
const python = process.env.PYTHON_BIN || (process.platform === 'win32' && fs.existsSync(winPython) ? winPython : 'python3');
const inspector = path.resolve(__dirname, '../../tests/triage_e2e_inspect.py');
function inspect(caseId: string) {
  return JSON.parse(execFileSync(python, [inspector, runDir, caseId], { encoding: 'utf8' }));
}

const requirements = JSON.parse(fs.readFileSync(path.resolve(__dirname, '../../docs/project_requirements.json'), 'utf8'));

test('draft handoffs preserve database fields across patients, reload and submission', async ({ browser }) => {
  const patient = await browser.newContext();
  const nurse = await browser.newContext();
  const other = await browser.newContext();
  const patientPage = await patient.newPage();
  const nursePage = await nurse.newPage();
  try {
    const username = `triage_${Date.now()}`;
    await patientPage.goto('/register');
    await patientPage.getByLabel('Tên đăng nhập').fill(username);
    await patientPage.locator('#account-password').fill('Patient@12345');
    await patientPage.getByLabel('Loại đái tháo đường theo hồ sơ của bạn').selectOption('type2');
    await patientPage.getByRole('button', { name: 'Tạo tài khoản' }).click();
    await expect(patientPage).toHaveURL(/onboarding\/voice/);
    await patientPage.goto('/tracker');
    await patientPage.getByRole('heading', { name: 'Phân luồng triệu chứng' }).locator('..').getByRole('button', { name: 'Mở' }).click();
    await patientPage.getByRole('spinbutton', { name: 'Đường huyết gần nhất mg/dL' }).fill('180');
    const symptoms = 'tê bì bàn chân trái';
    const message = patientPage.getByLabel('Triệu chứng và thời gian muốn khám');
    await message.fill(symptoms);
    const sent = patientPage.waitForResponse(r => r.url() === api + '/v1/triage');
    await message.press('Enter');
    const draft = await (await sent).json();
    expect(draft.session_id).toBeTruthy();
    expect(draft.case_id).toBeNull();
    expect(draft.proposed_priority).toBeNull();
    await expect(patientPage.getByText(draft.followup_question, { exact: false })).toBeVisible();
    const row = inspect(draft.session_id).session;
    expect(row).toMatchObject({ message: symptoms, latest_glucose_mgdl: 180, symptom_onset: null, status: 'collecting', case_id: null });
    const account = { username: 'other_' + username, password: 'Patient@12345', diabetes_type: 'type2' };
    expect((await other.request.post(api + '/v1/auth/register', { data: account })).ok()).toBeTruthy();
    expect((await other.request.post(api + '/v1/auth/login-json', { data: account })).ok()).toBeTruthy();
    const second = await (await other.request.post(api + '/v1/triage', {
      data: { message: 'mắt mờ', structured: true, latest_glucose_mgdl: 195 }
    })).json();
    const secondRow = inspect(second.session_id).session;
    expect(secondRow.requester_id).not.toBe(row.requester_id);
    const draftPath = api + '/v1/triage/sessions/' + row.id + '/handoff';
    expect((await other.request.get(draftPath)).status()).toBe(404);
    await nursePage.goto('/login');
    await nursePage.getByLabel('Tên đăng nhập').fill('triage_nurse');
    await nursePage.locator('#account-password').fill('Nurse@12345');
    await nursePage.getByRole('button', { name: 'Đăng nhập' }).click();
    await expect(nursePage).toHaveURL(/tracker/);
    await nursePage.goto('/expert/triage');
    await expect(nursePage.getByText('Ca phân luồng chờ duyệt')).toBeVisible();
    const openDraft = (id: string) => nursePage.getByRole('button', { name: 'Mở phiếu nháp ' + id.slice(0, 8) });
    await openDraft(row.id).click();
    const card = nursePage.getByRole('region', { name: 'Phiếu bàn giao' });
    async function checkDraft(expected: typeof row) {
      await expect(card).toContainText('Triệu chứng: ' + expected.message);
      await expect(card).toContainText('Đường huyết: ' + expected.latest_glucose_mgdl + ' mg/dL');
      await expect(card).toContainText('Khởi phát: chưa ghi nhận');
      await expect(card).toContainText('Dữ kiện thiếu: Thời điểm bắt đầu triệu chứng');
      await expect(card).toContainText('Mức ưu tiên đề xuất: chưa đề xuất');
      await expect(card).toContainText('Lý do: chưa đủ dữ kiện để đề xuất mức ưu tiên');
      await expect(card).toContainText('không phải chẩn đoán');
      await expect(nursePage.getByLabel('Mức ưu tiên cuối')).toHaveCount(0);
      await expect(nursePage).toHaveURL(new RegExp('session=' + expected.id + '$'));
    }
    await checkDraft(row);
    const data = await (await nurse.request.get(draftPath)).json();
    expect(data).toMatchObject({ session_id: row.id, case_id: row.case_id, created_at: row.created_at,
      symptoms: row.message, latest_glucose_mgdl: row.latest_glucose_mgdl, symptom_onset: row.symptom_onset });
    await expect(card.getByRole('link')).toHaveCount(2);
    for (const id of ['triage-protocol', 'scope-rules']) {
      const popup = nursePage.waitForEvent('popup');
      await card.locator('a[href="/sources/' + id + '"]').click();
      const source = await popup;
      if (id === 'triage-protocol') {
        await expect(source.locator('main').last()).toContainText(requirements.projects.find((p: {id: string}) => p.id === '258-triage').problem);
      } else {
        for (const [name, value] of Object.entries(requirements.scope_rules.safety_thresholds_mgdl)) {
          await expect(source.getByText(name, { exact: true }).locator('..')).toContainText(String(value) + ' mg/dL');
        }
      }
      await source.close();
    }
    await nursePage.reload();
    await checkDraft(row);
    await openDraft(secondRow.id).click();
    await checkDraft(secondRow);
    let release!: () => void;
    const hold = new Promise<void>(resolve => { release = resolve; });
    let arrived!: () => void;
    const waiting = new Promise<void>(resolve => { arrived = resolve; });
    await nursePage.route(draftPath, async route => {
      const response = await route.fetch();
      arrived();
      await hold;
      await route.fulfill({ response });
    });
    await openDraft(row.id).click();
    await waiting;
    await openDraft(secondRow.id).click();
    await checkDraft(secondRow);
    const delivered = nursePage.waitForResponse(draftPath);
    release();
    await (await delivered).finished();
    await nursePage.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    await checkDraft(secondRow);
    await expect(card).not.toContainText(row.message);

    await patientPage.reload();
    await patientPage.getByRole('heading', { name: 'Phân luồng triệu chứng' }).locator('..').getByRole('button', { name: 'Mở' }).click();
    await patientPage.getByLabel('Triệu chứng bắt đầu từ khi nào').fill('hôm qua');
    const submitted = patientPage.waitForResponse(r => r.url() === api + '/v1/triage');
    await patientPage.getByRole('button', { name: 'Gửi', exact: true }).last().click();
    const result = await submitted;
    expect(result.request().postDataJSON().session_id).toBe(row.id);
    const completed = await result.json();
    expect(inspect(row.id).session).toMatchObject({ status: 'submitted', case_id: completed.case_id });
    const stored = inspect(completed.case_id).case;
    expect(stored).toMatchObject({ status: 'pending', message: row.message, latest_glucose_mgdl: 180, symptom_onset: 'hôm qua' });
    await nursePage.getByRole('heading', { name: new RegExp(stored.id.slice(0, 8)) }).locator('..').getByRole('button', { name: 'Xem và duyệt' }).click();
    await expect(nursePage).toHaveURL(new RegExp('case=' + stored.id + '$'));
    await nursePage.reload();
    for (const value of [stored.message, stored.rationale, stored.symptom_onset, stored.proposed_priority, '180 mg/dL', 'Dữ kiện thiếu: Không có']) {
      await expect(card).toContainText(value);
    }
  } finally {
    await Promise.all([patient.close(), nurse.close(), other.close()]);
  }
});
