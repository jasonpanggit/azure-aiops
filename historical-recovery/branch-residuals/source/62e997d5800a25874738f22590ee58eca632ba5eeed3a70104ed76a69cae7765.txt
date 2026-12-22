import { useMemo } from "react";
import { CopilotInsights } from "@/components/ui/CopilotInsights";
import type { CopilotPageSnapshot } from "@/lib/types";

interface TopologyInsightsProps {
  snapshot: CopilotPageSnapshot;
  selectedSubject?: {
    label: string;
    kind: string;
    resourceId: string;
  } | null;
  onOpenCopilot: () => void;
}

function insightQuestion(
  selectedSubject: TopologyInsightsProps["selectedSubject"],
): string {
  if (selectedSubject) {
    return (
      `Give me an executive summary of the selected topology ${selectedSubject.kind} ` +
      `${selectedSubject.label} (${selectedSubject.resourceId}). Explain its operational ` +
      "significance, direct dependencies, material network risks, evidence uncertainty, " +
      "and the next check in 2-4 concise sentences."
    );
  }
  return (
    "Give me an executive summary of the current network topology. Highlight the most " +
    "important dependency, inspection risk, evidence uncertainty, and next check in " +
    "2-4 concise sentences."
  );
}

/** Grounded Operations Copilot insight for the current topology selection. */
export function TopologyInsights({
  snapshot,
  selectedSubject = null,
  onOpenCopilot,
}: TopologyInsightsProps) {
  const question = useMemo(
    () => insightQuestion(selectedSubject),
    [selectedSubject],
  );
  return (
    <CopilotInsights
      snapshot={snapshot}
      question={question}
      focusCopy={
        selectedSubject
          ? `Focused on ${selectedSubject.label}.`
          : "Grounded in the current scoped topology."
      }
      onOpenCopilot={onOpenCopilot}
    />
  );
}
