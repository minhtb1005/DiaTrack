"use client";

import { useEffect, useState } from "react";
import { getTriageSource } from "@/lib/api";

export default function SourceExcerpt({ id }: { id: string }) {
  const [source, setSource] = useState<{ title: string; content: string | Record<string, string> } | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    getTriageSource(id).then(data => {
      if (!active) return;
      if (data) setSource(data);
      else setError("Không tìm thấy nguồn.");
    }).catch(() => { if (active) setError("Không tải được nguồn."); });
    return () => { active = false; };
  }, [id]);
  if (error) return <p role="alert">{error}</p>;
  if (!source) return <p>Đang tải nguồn…</p>;
  return <main className="mx-auto max-w-2xl space-y-4 p-4">
    <h1 className="text-2xl font-bold">{source.title}</h1>
    {typeof source.content === "string" ? <p>{source.content}</p> :
      <dl>{Object.entries(source.content).map(([key, value]) =>
        <div key={key} className="flex gap-3"><dt>{key}</dt><dd>{String(value)} mg/dL</dd></div>)}</dl>}
  </main>;
}
