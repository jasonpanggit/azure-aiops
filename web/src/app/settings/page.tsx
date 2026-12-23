"use client";

import { GovernanceSettingsEditor } from "@/components/GovernanceSettingsEditor";
import { PageHeader } from "@/components/ui/PageHeader";
import { useScope } from "@/lib/scope-context";

export default function SettingsPage() {
  const { scope } = useScope();

  return (
    <div className="page-container operational-page settings-workspace">
      <PageHeader
        title="Settings"
        description="Review and change operational policies grouped by Workbench page."
      />
      <section className="card" aria-labelledby="operational-policy-heading">
        <div className="card-header">
          <div>
            <h2 id="operational-policy-heading">Operational policies</h2>
            <p>Changes do not grant Azure permissions or start an operation.</p>
          </div>
        </div>
        <div className="card-body">
          <GovernanceSettingsEditor scope={scope} />
        </div>
      </section>
    </div>
  );
}
