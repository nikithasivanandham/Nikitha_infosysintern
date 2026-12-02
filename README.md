# ✈️ Airport Operations Coordination Engine (AOCE)

### AI-Powered Airport Operations and Decision Support Platform

AOCE is a full-stack, multi-agent application designed to assist airport operations teams in monitoring flights, assessing disruptions, coordinating resources and generating evidence-based operational recommendations. It combines aviation and weather data, AI-assisted planning, deterministic rules and human approval workflows in a unified interface.

![Python](https://img.shields.io/badge/Python-Backend-3776AB) ![FastAPI](https://img.shields.io/badge/FastAPI-API-009688) ![React](https://img.shields.io/badge/React-Frontend-61DAFB) ![SQLite](https://img.shields.io/badge/SQLite-Database-003B57) ![Gemini](https://img.shields.io/badge/Google-Gemini-4285F4)

**Project status:** Integrated academic project implementation completed and regression-tested. Real-world operational readiness remains subject to authoritative data, configuration and validation.

## Project Objectives

- Monitor airport flight operations and weather conditions.
- Identify flight delays and operational risks using available evidence.
- Coordinate specialized AI agents through structured workflows.
- Generate recommendations specific to selected affected flights.
- Support gate, staff and resource coordination.
- Validate proposed actions and maintain human oversight and auditability.

## Key Features

| Module | Functionality |
|---|---|
| Operational Dashboard | Airport operational overview, flight priorities and risk indicators |
| Flight Operations | Arrival and departure information, flight monitoring and reported delays |
| Weather & Alerts | Weather monitoring and weather-related risk screening |
| Gates & Resources | Recorded gate assignments and resource availability checks |
| Resource Management | Evidence-based resource coordination and feasibility assessment |
| Staff Allocation | Staff records, shifts and allocation management |
| AI Decisions | Affected-flight planning and structured operational recommendations |
| Decision Management Queue | Explicit assessment, grouped findings, review and revalidation history |
| Agent Monitoring | Saved agent workflow and execution summaries |
| Action Proposals | Validated recommendations and administrator approval or rejection |
| User Management | JWT authentication and role-based access control |
| Memory Management | Operational incident, decision and action records |

## Multi-Agent Architecture

| Agent | Responsibility |
|---|---|
| Research Agent | Retrieves and validates flight, weather and local operational evidence |
| Analysis Agent | Supports delay-risk inference when compatible ML artifacts, features and configuration are available |
| Resource Agent | Assesses recorded gate, staff and resource constraints without reserving resources |
| Planning Agent | Produces structured mitigation plans using Gemini when permitted, with deterministic fallback when necessary |
| Decision Agent | Combines operational findings into advisory recommendations and decision cases |
| Action Proposal Generator | Produces supported action proposals for validation and human review |

The application distinguishes model-generated results from deterministic fallback results. Missing evidence, disabled inference and incomplete resource information are not treated as successful operational validation.

## System Architecture

```mermaid
flowchart TD
    UI[React Frontend] --> API[FastAPI Backend]
    API --> AUTH[JWT and Role-Based Access]
    API --> WF[Workflow Orchestration]
    WF --> R[Research Agent]
    R --> DATA[Cirium / Weather / Local Records]
    R --> A[Analysis Agent]
    R --> RES[Resource Agent]
    R --> RULE[Operational Rule Engine]
    A --> P[Planning Agent]
    RES --> P
    RULE --> P
    P --> D[Decision Support]
    D --> G[Action Proposal Generator]
    G --> S[Safety Validator]
    S --> H[Administrator Review]
    H --> AUD[Audit Logging]
    API --> DB[(SQLite)]
    AUD --> DB
```

The diagram represents the logical architecture, not an exact runtime execution sequence.

## Operational Workflow

1. Sign in and select the airport.
2. Review available flight and weather information.
3. Open AI Decisions and enter the airport code, disruption details and affected flight numbers.
4. Run the planning workflow. The planning objective is generated internally.
5. Research, analysis, resource assessment and operational rules contribute available evidence to the workflow.
6. Review structured findings and mitigation recommendations for the selected flights.
7. Generate action proposals and submit validated proposals for administrator review.
8. Approve or reject proposals and retain the review history and audit trail.

The simplified planning form does not require manual gate-conflict, resource-capacity or planning-objective inputs. Internal validation remains part of the workflow. The Decision Management Queue waits for an explicit **Assess** action instead of automatically submitting assessments on page load or selection.

## Operational Rule Engine

| Rule | Name | Purpose |
|---|---|---|
| RULE-001 | Flight Delay Risk | Screens reported flight delays |
| RULE-002 | Heavy Rainfall Risk | Screens rainfall-related risks |
| RULE-003 | Runway Availability Risk | Evaluates available runway status evidence |
| RULE-004 | Gate Double-Booking Detection | Checks recorded overlapping gate assignments |
| RULE-007 | Crew/Staff Availability Validation | Checks staff availability and shift coverage |
| RULE-008 | Operational Permission Validation | Validates application-level permission requests |
| RULE-009 | Grant/Hold/Delay Decision Support | Combines rule findings into advisory decisions |

RULE-005 (runway slot assignment) and RULE-006 (aircraft separation) remain deferred pending authoritative operational data.

Decision support distinguishes **GRANT**, **HOLD** and **DELAY**. These are application-level advisory classifications, not official clearances. Missing required evidence must not be interpreted as a passed rule.

## Aviation Data and Weather Integration

- **Cirium:** Configured flight-status provider for arrival/departure snapshots, reported schedules, estimates, delays and available gate information.
- **Open-Meteo:** Weather observations and forecasts for operational screening; not a certified aviation weather source.
- **OpenSky Network:** Configurable aircraft-state integration where enabled; not a complete commercial flight scheduling source.
- **SQLite:** Persistent operational records, workflows, proposals, audit history and cached evidence.

### Snapshot and API Quota Protection

Cirium snapshots retain provider and cache timestamps. Responses distinguish `LIVE`, `FRESH_CACHED`, `STALE_CACHED`, `PARTIAL` and `UNAVAILABLE`. Snapshot-only reads avoid provider requests. Explicit refreshes remain subject to configured request budgets, cooldowns, response validation and concurrent-request protection. Stale evidence is identified rather than presented as current operational information.

## Machine Learning and AI

AOCE includes an Analysis Agent integration for flight-delay prediction. Local model artifacts must be compatible with the expected feature schema and inference configuration. A disabled or unavailable model does not produce successful predictions; flight records and predictions are counted separately.

Google Gemini, LangChain, LangGraph and Pydantic support structured AI planning and recommendations. Model invocation is subject to the relevant evidence and configuration policies; deterministic fallback preserves advisory functionality when model generation is unavailable or not permitted.

## Action Proposals and Human Review

Supported action types:

- `request_gate_reallocation`
- `request_staff_reallocation`
- `notify_operations_team`
- `recommend_flight_review`

The Safety Validator checks action types, target flights, required payload fields, risk levels and other proposal constraints. Validated proposals enter the administrator review workflow with pending, approved or rejected status. Review events are recorded in the audit trail.

**Approval is not execution.** An approved recommendation does not automatically change a gate, staff assignment, flight schedule or airport operation. Execution status may remain `NOT_STARTED` for advisory proposals.

## Technology Stack

| Layer | Technologies |
|---|---|
| Frontend | React, JavaScript, Vite, Tailwind CSS, Axios, React Router |
| Backend | Python, FastAPI, Uvicorn, Pydantic |
| AI and orchestration | Google Gemini, LangChain, LangGraph |
| Machine learning | Python, scikit-learn, LightGBM, joblib (model integration) |
| Database | SQLite, SQLAlchemy |
| Authentication | JWT, Python-JOSE, role-based access control |
| External APIs | Cirium, Open-Meteo, configurable OpenSky Network |
| Testing | Pytest, frontend test suite, Playwright |
| Development | Git, GitHub, Visual Studio Code, PowerShell |

## Project Structure

```text
Airport-Operations-Coordination-Engine/
├── README.md
├── AOCE_FINAL_TEST_REPORT.md
├── .gitignore
├── backend/
│   ├── app/
│   │   ├── agents/
│   │   ├── api/
│   │   ├── core/
│   │   ├── database/
│   │   ├── research_agent/
│   │   ├── rule_engine/
│   │   ├── schemas/
│   │   ├── tools/
│   │   └── main.py
│   ├── migrations/
│   ├── tests/
│   └── requirements.txt
└── frontend/
    ├── public/
    ├── src/
    │   ├── assets/
    │   ├── components/
    │   ├── pages/
    │   ├── services/
    │   ├── App.jsx
    │   └── main.jsx
    ├── package.json
    └── package-lock.json
```

This is a simplified directory overview.

## Installation and Setup

### Prerequisites

- Python 3.11 or a compatible project-supported version
- Node.js and npm
- Git
- Appropriate API credentials for enabled external integrations

### 1. Clone the repository

```powershell
git clone https://github.com/Saikrishna-2005/Airport-Operations-Coordination-Engine.git
cd Airport-Operations-Coordination-Engine
```

### 2. Start the backend (Windows PowerShell)

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Create a local `backend/.env` using the configuration definitions in the backend. Supply the required JWT secret and credentials for enabled providers. Relevant settings include `DATA_MODE`, `LLM_PROVIDER`, `CIRIUM_ENABLED`, `CIRIUM_REQUEST_BUDGET`, `CIRIUM_CACHE_TTL_SECONDS` and `CIRIUM_COOLDOWN_SECONDS`. Use the actual credential variable names defined by the application. Configure and initialize the local database and authorized users according to the backend setup before using protected pages.

```powershell
python -m uvicorn app.main:app --reload
```

- Backend: http://127.0.0.1:8000
- Swagger API documentation: http://127.0.0.1:8000/docs
- Health endpoint: http://127.0.0.1:8000/health

### 3. Start the frontend

Open a second terminal from the repository root:

```powershell
cd frontend
npm ci
npm run dev
```

Open the URL printed by Vite (normally http://localhost:5173). Ensure the frontend API configuration points to the running backend.

### 4. Optional ML configuration

Provide compatible trained model artifacts and enable inference using the actual backend configuration if ML predictions are required. Generated model files and datasets may be excluded from Git. A fresh clone does not necessarily include these artifacts or operational database records.

## API Overview

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/health` | Backend health |
| GET | `/api/airport-board/{airport}?snapshot_only=true` | Read cached airport board |
| POST | `/api/airport-board/{airport}/refresh` | Request board refresh |
| POST | `/api/decisions/analyze` | Analyze operational evidence |
| GET | `/api/decisions/queue` | Decision management queue |
| GET | `/api/decisions/runs` | Saved analysis runs |
| GET | `/api/decisions/{analysis_id}/audit` | Decision audit history |
| GET | `/actions/proposals` | Retrieve action proposals |
| PATCH | `/actions/proposals/{action_id}/review` | Administrator review |

See Swagger for the complete API contract and authentication requirements.

## Testing and Validation

Run backend tests from `backend/`:

```powershell
python -m pytest -q
```

Run the frontend production build from `frontend/`:

```powershell
npm run build
```

Use `npm run` to inspect available frontend test and lint scripts.

Reported regression results from the five-phase integration checkpoint:

| Verification | Result |
|---|---|
| Backend tests | 366 passed; 40 subtests passed |
| Frontend tests | 54 passed |
| Focused frontend checks | 27 passed |
| Playwright checks | 9 passed |
| Lint | Passed with existing warnings |
| Production build | Passed |

A subsequent workflow presentation cleanup reported 25 focused tests passing and a successful production build. These are historical reported results, not a fresh verification of the final Git commit. Quantitative queue latency improvement was not established. Refer to `AOCE_FINAL_TEST_REPORT.md` for recorded verification scope and limitations.

## Security and Operational Limitations

- Never commit `.env`, API keys, JWT secrets, private databases or sensitive operational records.
- AI outputs are advisory and require appropriate human review.
- Application approval is not official ATC or airport clearance.
- Unknown resource availability is not confirmed availability or a confirmed shortage.
- Reported gate assignments do not establish authorized gate inventory.
- Flight movement counts do not establish runway or taxiway congestion.
- Static runway information does not establish operational runway availability.
- Real-airport inventory, authoritative data and operational validation are required before production use.
- Provider quota and database discrepancies identified during development require reconciliation before operational readiness can be claimed.

## Future Enhancements

- Authoritative airport inventory and runway-status integration.
- Expanded ML validation and reproducible performance benchmarking.
- Advanced resource scheduling and disruption recovery optimization.
- Additional validated operational datasets and aviation-specific integrations.
- Deployment hardening and comprehensive operational acceptance testing.

## Repository

[Airport Operations Coordination Engine](https://github.com/Saikrishna-2005/Airport-Operations-Coordination-Engine)

Developed as a collaborative internship project integrating full-stack development, multi-agent AI, aviation data and rule-based operational decision support.

---

*AOCE is an decision-support application and it is a part of internship, not a certified aviation control system.*
