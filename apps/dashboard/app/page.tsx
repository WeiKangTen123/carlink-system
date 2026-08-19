import { StudioApp } from "@/components/StudioApp";
import { listReports } from "@/lib/api";

export default async function DashboardHomePage() {
  let reports = [];
  try {
    reports = await listReports();
  } catch (err) {
    reports = [];
  }

  return <StudioApp initialReports={reports} initialCaseKey="TST1001A" />;
}
