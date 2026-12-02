from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.logger import logger

from contextlib import asynccontextmanager

from app.database.database import (
    initialize_database,
    initialize_workflow_table,
    initialize_permission_requests_table,
    initialize_audit_logs_table,
    initialize_action_proposals_table,
    initialize_memory_tables,
)
from app.database.cirium_snapshots import initialize_cirium_snapshot_table
from app.database.flight_database import initialize_flight_database
from app.database.gate_database import initialize_gate_assignments_table
from app.database.runway_database import initialize_runway_database
from app.database.staff_database import initialize_staff_tables
from app.agents.resource_capacity import initialize_resource_capacity_tables

# ============================================================
# API ROUTER IMPORTS
# ============================================================

from app.api.auth import router as auth_router
from app.api.workflow import router as workflow_router
from app.api.permission import router as permission_router
from app.api.audit import router as audit_router
from app.api.gates import router as gates_router

# AI Agent Router
from app.api.ai import router as ai_router

from app.api import staff

from app.api.staff_management import (
    router as staff_management_router,
)

# Staff Shift Management
from app.api.staff_shifts import (
    router as staff_shifts_router,
)

from app.api.weather import router as weather_router

from app.api.user_management import (
    router as user_management_router,
)

from app.api.flights import router as flights_router
from app.api.runways import router as runway_router
from app.api.research import router as research_router
from app.api.action_approval import router as action_approval_router
from app.api.decisions import router as decisions_router
from app.api.memory import router as memory_router
from app.api.analysis import router as analysis_router
from app.api.resource import router as resource_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Initializing airport operations database...")

    initialize_database()
    initialize_workflow_table()
    initialize_permission_requests_table()
    initialize_audit_logs_table()
    initialize_action_proposals_table()
    initialize_memory_tables()
    initialize_cirium_snapshot_table()
    initialize_flight_database()
    initialize_runway_database()
    initialize_gate_assignments_table()
    initialize_staff_tables()
    initialize_resource_capacity_tables()

    logger.info("Database initialization completed successfully.")

    yield

    logger.info("Airport Operations API shutting down.")


# ============================================================
# FASTAPI APPLICATION
# ============================================================

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Backend APIs for Airport Operations Coordination",
    lifespan=lifespan,
)

# ============================================================
# CORS MIDDLEWARE
# ============================================================

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
        "http://localhost:5175",
        "http://127.0.0.1:5175",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ============================================================
# REGISTER API ROUTERS
# ============================================================

app.include_router(auth_router)
app.include_router(workflow_router)
app.include_router(permission_router)
app.include_router(audit_router)
app.include_router(gates_router)

# Staff Availability and Allocation
app.include_router(staff.router)

# Staff Management
app.include_router(staff_management_router)

# Staff Shift Management
app.include_router(staff_shifts_router)

# Weather Management
app.include_router(weather_router)

# Flight Operations
from app.api.airport_board import router as airport_board_router
app.include_router(airport_board_router)
app.include_router(flights_router)

# User Management
app.include_router(user_management_router)

# AI Agent
app.include_router(ai_router)

app.include_router(runway_router)
app.include_router(research_router)
app.include_router(action_approval_router)
app.include_router(decisions_router)
app.include_router(memory_router)
app.include_router(analysis_router)
app.include_router(resource_router)

# ============================================================
# HOME ENDPOINT
# ============================================================

@app.get("/")
def home():
    logger.info("Home endpoint accessed")

    return {
        "message": settings.app_name,
        "version": settings.app_version,
    }


# ============================================================
# HEALTH CHECK
# ============================================================

@app.get("/health")
def health_check():
    logger.info("Health check endpoint accessed")

    return {
        "status": "healthy",
    }