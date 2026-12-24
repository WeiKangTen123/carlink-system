import { notFound, redirect } from "next/navigation";
import { preload } from "react-dom";
import { StudioApp } from "@/components/StudioApp";
import { getReport, isUntakenPublic } from "@/lib/api";
import { openingTab } from "@/lib/caseTabs";
import { caseModelPath } from "@/lib/vehicleModels";

export default async function ReportDetailPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ tab?: string | string[] }>;
}) {
  const [{ id }, { tab }] = await Promise.all([params, searchParams]);
  const report = await getReport(id);
  if (!report) notFound();
  // A report from the public nobody has taken yet (release P6) lives in the
  // Public Inbox, read-only, until someone takes it.
  if (isUntakenPublic(report)) redirect(`/inbox/${id}`);
  // Unfinished intake (New Intake / Draft lane): resume it in the wizard.
  if (report.status === "intake") redirect(`/reports/new?draft=${id}`);

  // When the page opens on Damage detection (decided as StudioApp decides
  // it: no ?tab=, an unknown one or two of them all open there), its 3D map
  // draws this case's model (QA-G12-5): start that one file downloading now,
  // not once the map has mounted and its three.js chunk has arrived and run
  // (many seconds later on a slow link, where the whole map took 25 s). The
  // browser acts on this with the page's first data, as React starts. Asked
  // for in the same mode as three's own fetch of the file (CORS, credentials
  // same-origin), so that fetch takes this download instead of a second one.
  if (openingTab(tab) === "detection") {
    preload(caseModelPath(report.data), { as: "fetch", crossOrigin: "anonymous" });
  }

  // ?tab=annexA (the Overview's "Needs attention" links) opens that tab;
  // StudioApp ignores anything that isn't one of its tabs.
  return <StudioApp report={report} initialTab={typeof tab === "string" ? tab : undefined} />;
}
