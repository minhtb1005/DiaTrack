"use client";
import { useEffect, useState } from "react";
import { medicationReport, reportSymptoms, requestTimeChange, reviewTimeChange, setFamilyRecipient, escalationInbox } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

type Case = {id:string; patient_id:string; symptoms:string; created_at:string};
type Report = {
  family:{consent:string|null; permission:string|null};
  symptoms:Case[];
  changes:{id:string; before:{times:string[]}; proposed:{times:string[]}; after:{times:string[]}|null; status:string; effective_date:string|null}[];
  daily:{version:number; before:{taken:number;due:number;skipped:number;unanswered:number}|null;day:string; due:number; taken:number; unanswered:number; skipped:number}[];
};
const labels:Record<string,string> = {pending:"Chờ duyệt", approved:"Đã duyệt", rejected:"Từ chối"};

export function Inbox({open}:{open:(id:string)=>void}) {
  const [cases,setCases]=useState<Case[]>([]);
  const [error,setError]=useState(false);
  useEffect(()=>{
    let active=true;
    async function refresh() {
      try {const data=await escalationInbox(); if(active){setCases(data.cases);setError(false);}}
      catch {if(active)setError(true);}
    }
    refresh(); const timer=setInterval(refresh,15000);
    return ()=>{active=false;clearInterval(timer);};
  },[]);
  return <section aria-label="Ca khẩn được giao"><h2 className="font-semibold">Ca khẩn được giao</h2>
    {error && <p role="alert">Chưa tải được danh sách ca khẩn.</p>}
    {cases.map(c=><p key={c.id}>{c.symptoms} · {c.created_at} <Button variant="outline" onClick={()=>open(c.patient_id)}>Mở lịch bệnh nhân</Button></p>)}
  </section>;
}

export function Followup({plan,doctor,active,reload}:{plan:{id:string};doctor:boolean;active:boolean;reload:()=>Promise<void>}) {
  const id=plan.id;
  const [report,setReport]=useState<Report|null>(null);
  const [message,setMessage]=useState("");
  const [warning,setWarning]=useState("");
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  useEffect(()=>{
    let live=true;
    medicationReport(id).then(r=>{if(live)setReport(r);}).catch(()=>{if(live)setError("Chưa tải được báo cáo.");});
    return ()=>{live=false;};
  },[plan,id]);
  async function save(run:()=>Promise<unknown>, notice:string, refreshPlan=false) {
    setBusy(true); setError(""); setMessage("");
    try {await run(); setMessage(notice); setReport(await medicationReport(id)); if(refreshPlan)await reload();}
    catch {setError("Thao tác chưa hoàn tất. Kiểm tra lại thông tin và tải lại báo cáo.");}
    finally {setBusy(false);}
  }
  const kind=doctor?"permission":"consent";
  return <section className="space-y-4 border-t pt-4">
    {!doctor && <form className="space-y-2" onSubmit={e=>{
      e.preventDefault(); const data=new FormData(e.currentTarget);
      save(async()=>{const r=await reportSymptoms(id,String(data.get("symptoms")),data.has("severe"));setWarning(r.emergency?r.message:"");},"Đã ghi nhận triệu chứng.");
    }}>
      <label>Triệu chứng khi dùng thuốc<Input name="symptoms" required maxLength={1000}/></label>
      <label className="block"><input type="checkbox" name="severe"/> Triệu chứng nghiêm trọng hoặc cần người trợ giúp</label>
      <p>Nếu có triệu chứng nặng, gọi 115 hoặc đến cơ sở y tế ngay. Không chờ gửi biểu mẫu.</p>
      <Button disabled={busy}>Báo tác dụng phụ</Button>
    </form>}
    {warning && <p role="alert" className="font-bold text-red-700">{warning}</p>}
    {active && <form className="space-y-2" onSubmit={e=>{
      e.preventDefault(); const recipient=String(new FormData(e.currentTarget).get("recipient")).trim();
      save(()=>setFamilyRecipient(id,kind,recipient),"Đã lưu lựa chọn người thân.");
    }}>
      <label>Mã tài khoản người thân<Input name="recipient" required/></label>
      <p>{doctor?"Người được cấp quyền":"Đã đồng ý báo cho"} · {report?.family[kind] || "Chưa xác nhận"}</p>
      <Button disabled={busy}>{doctor?"Cấp quyền nhận cảnh báo":"Đồng ý báo người thân"}</Button>{" "}
      <Button type="button" variant="outline" disabled={busy||!report?.family[kind]} onClick={()=>save(()=>setFamilyRecipient(id,kind,null),"Đã thu hồi.")}>Thu hồi</Button>
    </form>}
    {!doctor && active && <form onSubmit={e=>{
      e.preventDefault(); const times=String(new FormData(e.currentTarget).get("times")).split(",").map(t=>t.trim());
      save(()=>requestTimeChange(id,times),"Đã gửi yêu cầu đổi giờ.");
    }}><label>Giờ đề nghị (HH:MM, cách nhau dấu phẩy)<Input required name="times"/></label>
      <Button disabled={busy}>Gửi yêu cầu đổi giờ</Button></form>}
    {report?.changes.map(c=><div key={c.id}><p>{labels[c.status]} · Giờ trước {c.before.times.join(", ")} · Đề nghị {c.proposed.times.join(", ")}
      {c.after && " · Giờ sau " + c.after.times.join(", ")} {c.effective_date && " · Áp dụng từ "+c.effective_date}</p>
      {doctor && c.status==="pending" && <><Button disabled={busy||!active} onClick={()=>save(()=>reviewTimeChange(id,c.id,"approved"),"Đã duyệt đổi giờ.",true)}>Duyệt đổi giờ</Button>{" "}
        <Button disabled={busy} variant="outline" onClick={()=>save(()=>reviewTimeChange(id,c.id,"rejected"),"Đã từ chối đổi giờ.")}>Từ chối đổi giờ</Button></>}
    </div>)}
    {report?.symptoms.map(s=><p key={s.id}>Báo triệu chứng · {s.created_at} · {s.symptoms}</p>)}
    {report?.daily.map(d=><p key={d.day+d.version}>Báo cáo ngày {d.day} · Bản {d.version}{d.before && ` · Bản trước đã dùng ${d.before.taken}/${d.before.due}, báo bỏ ${d.before.skipped}, chưa phản hồi ${d.before.unanswered}`} · Đã dùng {d.taken}/{d.due} · Báo bỏ {d.skipped} · Chưa phản hồi {d.unanswered}</p>)}
    {message && <p role="status">{message}</p>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
