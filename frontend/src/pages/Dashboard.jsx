import { Link } from "react-router-dom";
import { useEffect, useState } from "react";

import {
  Plane,
  CloudSun,
  DoorOpen,
  Users,
  BrainCircuit,
  ArrowUpRight,
  Activity,
  ShieldCheck,
  AlertCircle,
  LoaderCircle,
  History,
  ClipboardCheck,
  Database,
} from "lucide-react";

import api from "../api";

// ============================================================
// DASHBOARD MODULES
// ============================================================

const modules = [
  {
    title: "Flight Operations",
    description: "Flight status and delays",
    icon: Plane,
    status: "Flight module",
    path: "/flights",
  },
  {
    title: "Weather & Alerts",
    description: "Alerts and disruptions",
    icon: CloudSun,
    status: "Weather module",
    path: "/weather",
  },
  {
    title: "Gates & Resources",
    description: "Gate scheduling and conflict detection",
    icon: DoorOpen,
    status: "Gate Availability API integrated",
    path: "/resources",
  },
  {
    title: "Resource Management",
    description: "Access separate gate, flight, and staff resource tools",
    icon: DoorOpen,
    status: "Separate tools; no consolidated recommendations",
    path: "/resource-management",
  },
  {
    title: "Staff Allocation",
    description: "Staff planning and allocation",
    icon: Users,
    status: "Staff module",
    path: "/staff",
  },

  // NEW: Staff Assignment History
  {
    title: "Staff Assignment History",
    description:
      "View historical staff assignments by airport and staff ID",
    icon: History,
    status: "SQLite assignment history integrated",
    path: "/staff/history",
  },

  {
    title: "AI Decisions",
    description: "Operational recommendations and decisions",
    icon: BrainCircuit,
    status: "AI module",
    path: "/ai-decisions",
  },
  {
    title: "AI Agent Activity",
    description: "AI agent monitoring and workflow status",
    icon: Activity,
    status: "Planning Agent implemented",
    path: "/agent-monitoring",
  },
  {
    title: "Action Proposals",
    description: "View and approve AI-generated action proposals",
    icon: ClipboardCheck,
    status: "Action proposal module",
    path: "/action-proposals",
  },
  {
    title: "Memory Management",
    description: "Manage and monitor memory usage",
    icon: Database,
    status: "Memory management module",
    path: "/memory-management",
  },
];

// ============================================================
// SUMMARY CARD
// ============================================================

function SummaryCard({
  title,
  value,
  description,
  icon: Icon,
}) {
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
      <div className="flex items-center justify-between">
        <p className="text-sm text-slate-400">
          {title}
        </p>

        <Icon
          size={20}
          className="text-sky-400"
        />
      </div>

      <p className="mt-4 text-3xl font-bold text-white">
        {value}
      </p>

      <p className="mt-2 text-xs text-slate-500">
        {description}
      </p>
    </div>
  );
}

// ============================================================
// BACKEND AUTHENTICATION STATUS
// ============================================================

function BackendAuthStatus() {
  const [profile, setProfile] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;

    async function verifyBackendAuthorization() {
      setLoading(true);
      setError("");

      try {
        const response = await api.get("/auth/me");

        if (active) {
          setProfile(response.data);
        }
      } catch (err) {
        if (!active) return;

        setProfile(null);

        const status = err.response?.status;

        if (status === 401) {
          setError(
            "Unauthorized: the backend rejected your token. Please sign in again."
          );
        } else if (status === 403) {
          setError(
            "Forbidden: your account does not have permission for this request."
          );
        } else {
          setError(
            "Unable to verify backend authorization. Check that FastAPI is running and the /auth/me endpoint is available."
          );
        }

        console.error(
          "Backend authorization check failed:",
          err.response?.data || err.message
        );
      } finally {
        if (active) {
          setLoading(false);
        }
      }
    }

    verifyBackendAuthorization();

    return () => {
      active = false;
    };
  }, []);

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900 p-5">
      <div className="flex items-start gap-3">
        <div className="rounded-lg bg-sky-400/10 p-3">
          {loading ? (
            <LoaderCircle
              size={24}
              className="animate-spin text-sky-400"
            />
          ) : error ? (
            <AlertCircle
              size={24}
              className="text-red-400"
            />
          ) : (
            <ShieldCheck
              size={24}
              className="text-emerald-400"
            />
          )}
        </div>

        <div className="min-w-0 flex-1">
          <h2 className="font-bold text-white">
            Backend Authentication Status
          </h2>

          {loading ? (
            <p className="mt-2 text-sm text-sky-300">
              Verifying your access token with FastAPI...
            </p>
          ) : error ? (
            <p
              role="alert"
              className="mt-2 text-sm leading-6 text-red-400"
            >
              {error}
            </p>
          ) : (
            <>
              <p className="mt-2 text-sm font-semibold text-emerald-400">
                Authorized — backend verification successful
              </p>

              <div className="mt-4 grid gap-3 sm:grid-cols-3">
                <div className="rounded-lg bg-slate-950 p-3">
                  <p className="text-xs text-slate-500">
                    Username
                  </p>

                  <p className="mt-1 break-words text-sm text-white">
                    {profile?.username || "Not provided"}
                  </p>
                </div>

                <div className="rounded-lg bg-slate-950 p-3">
                  <p className="text-xs text-slate-500">
                    User ID
                  </p>

                  <p className="mt-1 break-all font-mono text-xs text-white">
                    {profile?.user_id || "Not provided"}
                  </p>
                </div>

                <div className="rounded-lg bg-slate-950 p-3">
                  <p className="text-xs text-slate-500">
                    Role
                  </p>

                  <p className="mt-1 break-words text-sm text-white">
                    {profile?.role || "Not provided"}
                  </p>
                </div>
              </div>
            </>
          )}
        </div>
      </div>
    </section>
  );
}

// ============================================================
// MAIN DASHBOARD
// ============================================================

export default function Dashboard() {
  return (
    <div className="space-y-6 p-6">
      {/* DASHBOARD HEADER */}

      <section>
        <p className="text-sm text-slate-400">
          Welcome to the operations centre
        </p>

        <h2 className="mt-1 text-xl font-bold text-white">
          Operations at a glance
        </h2>
      </section>

      {/* BACKEND AUTHENTICATION */}

      <BackendAuthStatus />

      {/* OPERATIONS MODULES */}

      <section>
        <div className="mb-4 flex items-center gap-2">
          <Activity
            size={20}
            className="text-sky-400"
          />

          <h2 className="text-lg font-bold text-white">
            Operations Modules
          </h2>
        </div>

        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
          {modules.map(
            ({
              title,
              description,
              icon: Icon,
              status,
              path,
            }) => (
              <Link
                key={title}
                to={path}
                className="block rounded-xl border border-slate-800 bg-slate-900 p-5 transition hover:border-sky-500/60 hover:bg-slate-800 focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-400"
              >
                <div className="flex items-start justify-between">
                  <div className="rounded-lg bg-sky-500/10 p-3">
                    <Icon
                      size={24}
                      className="text-sky-400"
                    />
                  </div>

                  <ArrowUpRight
                    size={18}
                    className="text-slate-500"
                  />
                </div>

                <h3 className="mt-4 font-semibold text-white">
                  {title}
                </h3>

                <p className="mt-2 text-sm text-slate-400">
                  {description}
                </p>

                <p className="mt-4 text-xs text-slate-500">
                  {status}
                </p>
              </Link>
            )
          )}
        </div>
      </section>
    </div>
  );
}