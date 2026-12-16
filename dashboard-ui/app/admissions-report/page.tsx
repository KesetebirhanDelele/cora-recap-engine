import PageShell from "@/components/PageShell";
import AdmissionsReportClient from "@/components/AdmissionsReportClient";

export const revalidate = 0;

export default function AdmissionsReportPage() {
  return (
    <PageShell
      title="Admissions Report"
      subtitle="Weekly executive report: calls placed and received, true call outcomes (including staff comments such as LVM and MBF), failed calls and appointments. Download as PDF or CSV."
    >
      <AdmissionsReportClient />
    </PageShell>
  );
}
