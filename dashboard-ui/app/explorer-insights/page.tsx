import PageShell from "@/components/PageShell";
import ExplorerInsightsClient from "@/components/ExplorerInsightsClient";

export const revalidate = 0;

export default function ExplorerInsightsPage() {
  return (
    <PageShell
      title="Explorer Conversations"
      subtitle="What Explorers say on calls since July: who we reached, their final intent, what they ask and care about, what holds them back, Open House, and a suggested next step per person. Download as PDF or CSV."
    >
      <ExplorerInsightsClient />
    </PageShell>
  );
}
