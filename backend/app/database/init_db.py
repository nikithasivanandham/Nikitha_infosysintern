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
from app.database.staff_database import initialize_staff_tables
from app.database.runway_database import initialize_runway_database


if __name__ == "__main__":
    initialize_database()
    initialize_workflow_table()
    initialize_permission_requests_table()
    initialize_audit_logs_table()
    initialize_action_proposals_table()
    initialize_memory_tables()
    initialize_cirium_snapshot_table()
    initialize_flight_database()
    initialize_gate_assignments_table()
    initialize_runway_database()
    initialize_staff_tables()

    print("Database initialized successfully.")