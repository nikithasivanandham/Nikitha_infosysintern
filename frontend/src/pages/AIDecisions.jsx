import { BrainCircuit } from "lucide-react";

import DecisionManagementQueue from "../components/DecisionManagementQueue";
import FlightDelayPrediction from "../components/FlightDelayPrediction";
import AirportPlanningWorkflow from "../components/AirportPlanningWorkflow";

export default function AIDecisions({ userRole }) {
  return (
    <div className="space-y-6 p-6 text-white">
      <header className="flex items-center gap-3">
        <div className="rounded-xl bg-sky-400/10 p-3">
          <BrainCircuit size={28} className="text-sky-400" />
        </div>
        <div>
          <h2 className="text-2xl font-bold">AI Decisions</h2>
          <p className="mt-1 text-sm text-slate-400">
            AI-powered flight delay prediction, airport planning, and operational decision support.
          </p>
        </div>
      </header>

      <AirportPlanningWorkflow />
      <FlightDelayPrediction />
      <DecisionManagementQueue userRole={userRole} />
    </div>
  );
}
