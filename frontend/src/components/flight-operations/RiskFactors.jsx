import React from "react";
import { Clock3, Activity, History } from "lucide-react";

const displayStatus = (status) => status
  ? status.charAt(0).toUpperCase() + status.slice(1).toLowerCase()
  : "Not reported";

export const RiskFactors = ({ diagnostics }) => {
  const delay = diagnostics?.delay;
  const status = diagnostics?.operational_status;
  const assessmentType = diagnostics?.assessment_type;
  const items = [
    {
      label: delay?.label || "Arrival or Departure Delay",
      value: delay?.minutes == null ? "Not reported" : `${delay.minutes} min`,
      contribution: delay?.contribution == null
        ? "Contribution unavailable"
        : `${delay.contribution} risk points`,
      Icon: Clock3,
    },
    {
      label: "Flight Operational Status",
      value: displayStatus(status?.status),
      contribution: status?.contribution == null
        ? "Contribution unavailable"
        : `${status.contribution} risk points`,
      Icon: Activity,
    },
    {
      label: "Assessment Type",
      value: assessmentType || "Unavailable",
      contribution: "Context only — no numerical contribution",
      Icon: History,
    },
  ];

  return (
    <div className="grid gap-3 md:grid-cols-3">
      {items.map(({ label, value, contribution, Icon }) => (
        <article
          key={label}
          className="rounded-xl border border-slate-800 bg-slate-900/80 p-3.5"
        >
          <div className="mb-2 flex items-center gap-2 text-cyan-400">
            <Icon className="h-4 w-4" />
            <h5 className="text-xs font-semibold text-slate-200">{label}</h5>
          </div>
          <p className="text-sm font-bold text-white">{value}</p>
          <p className="mt-1 text-[11px] text-slate-400">{contribution}</p>
        </article>
      ))}
    </div>
  );
};

export default RiskFactors;
