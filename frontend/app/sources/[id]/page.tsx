import { notFound } from "next/navigation";
import SourceExcerpt from "./SourceExcerpt";

export default function SourcePage({ params }: { params: { id: string } }) {
  if (!["triage-protocol", "scope-rules"].includes(params.id)) notFound();
  return <SourceExcerpt key={params.id} id={params.id} />;
}
