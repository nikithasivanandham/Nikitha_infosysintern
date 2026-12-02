from app.database.connection import get_db_connection
from app.logger import logger


def initialize_database():
    connection = get_db_connection()

    try:
        cursor = connection.cursor()

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT UNIQUE NOT NULL,
                username TEXT UNIQUE NOT NULL,
                hashed_password TEXT NOT NULL,
                role TEXT NOT NULL
                    CHECK (role IN ('admin', 'operator', 'pilot')),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        connection.commit()

        logger.info("Users table initialized successfully")

    except Exception:
        connection.rollback()
        logger.exception("Failed to initialize database")
        raise

    finally:
        connection.close()

from app.core.security import hash_password

def create_user(
    user_id: str,
    username: str,
    password: str,
    role: str
) -> bool:

    connection = get_db_connection()

    try:
        hashed_password = hash_password(password)

        connection.execute(
            """
            INSERT INTO users (
                user_id,
                username,
                hashed_password,
                role
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                user_id,
                username,
                hashed_password,
                role
            )
        )

        connection.commit()

        logger.info("User created successfully: %s", username)

        return True

    except Exception:
        connection.rollback()
        logger.exception("Failed to create user")
        raise

    finally:
        connection.close()
def get_user_by_username(username: str) -> dict | None:

    connection = get_db_connection()

    try:
        row = connection.execute(
            """
            SELECT
                user_id,
                username,
                hashed_password,
                role
            FROM users
            WHERE username = ?
            """,
            (username,)
        ).fetchone()

        if row is None:
            return None

        return dict(row)

    finally:
        connection.close()

def get_user_by_id(user_id: str) -> dict | None:
    connection = get_db_connection()

    try:
        row = connection.execute(
            """
            SELECT user_id, username, role
            FROM users
            WHERE user_id = ?
            """,
            (user_id,)
        ).fetchone()

        if row is None:
            return None

        return dict(row)

    finally:
        connection.close()

def initialize_workflow_table():
    connection = get_db_connection()

    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS workflows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workflow_id TEXT UNIQUE NOT NULL,
                workflow_type TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                requested_by TEXT NOT NULL,
                input_data TEXT NOT NULL,
                decision TEXT,
                planning_result TEXT,
                rule_results TEXT,
                research_result TEXT,
                analysis_result TEXT,
                gate_result TEXT,
                resource_result TEXT,
                decision_context TEXT,
                decision_recommendations TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        # Check existing table columns
        existing_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(workflows)"
            ).fetchall()
        }

        # Safely add missing columns
        required_columns = {
            "planning_result": "TEXT",
            "rule_results": "TEXT",
            "research_result": "TEXT",
            "analysis_result": "TEXT",
            "gate_result": "TEXT",
            "resource_result": "TEXT",
            "decision_context": "TEXT",
            "decision_recommendations": "TEXT",
        }

        for column_name, column_type in required_columns.items():
            if column_name not in existing_columns:
                connection.execute(
                    f"ALTER TABLE workflows ADD COLUMN "
                    f"{column_name} {column_type}"
                )

                logger.info(
                    "Added missing workflows column: %s",
                    column_name
                )

        connection.commit()

        logger.info(
            "Workflows table initialized successfully"
        )

    except Exception:
        connection.rollback()

        logger.exception(
            "Failed to initialize workflows table"
        )

        raise

    finally:
        connection.close()

def initialize_permission_requests_table():
    connection = get_db_connection()

    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS permission_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_id TEXT UNIQUE NOT NULL,
                pilot_user_id TEXT NOT NULL,
                flight_number TEXT NOT NULL,
                requested_action TEXT NOT NULL,
                reason TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'rejected')),
                reviewed_by TEXT,
                review_comment TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        connection.commit()
        logger.info("Permission requests table initialized successfully")

    except Exception:
        connection.rollback()
        logger.exception("Failed to initialize permission requests table")
        raise

    finally:
        connection.close()

def initialize_audit_logs_table():
    connection = get_db_connection()

    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                action TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                resource_id TEXT,
                details TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        connection.commit()

        logger.info("Audit logs table initialized successfully")

    except Exception:
        connection.rollback()
        logger.exception("Failed to initialize audit logs table")
        raise

    finally:
        connection.close()


def initialize_memory_tables():
    connection = get_db_connection()

    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS short_term_memories (
                context_id TEXT PRIMARY KEY,
                workflow_id TEXT UNIQUE NOT NULL,
                user_id TEXT NOT NULL,
                airport TEXT NOT NULL,
                active_disruption TEXT,
                affected_flights TEXT NOT NULL DEFAULT '[]',
                research_findings TEXT NOT NULL DEFAULT '{}',
                rule_results TEXT NOT NULL DEFAULT '[]',
                planning_context TEXT NOT NULL DEFAULT '{}',
                agent_execution_state TEXT NOT NULL DEFAULT '{}',
                generated_proposals TEXT NOT NULL DEFAULT '[]',
                evidence_references TEXT NOT NULL DEFAULT '[]',
                checkpoint_metadata TEXT NOT NULL DEFAULT '{}',
                expires_at TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS operational_memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                memory_id TEXT UNIQUE NOT NULL,
                workflow_id TEXT NOT NULL,
                action_id TEXT,
                incident_id TEXT,
                proposal_id TEXT,
                decision_id TEXT,
                outcome_id TEXT,
                lesson_id TEXT,
                airport TEXT NOT NULL,
                memory_type TEXT NOT NULL CHECK (
                    memory_type IN ('incident','decision','action','outcome','lesson','semantic','procedural')
                ),
                summary TEXT NOT NULL,
                evidence TEXT NOT NULL DEFAULT '{}',
                evidence_source TEXT,
                source_freshness TEXT NOT NULL DEFAULT 'unknown',
                observation_time TIMESTAMP,
                flight_instance_identity TEXT,
                verification_status TEXT NOT NULL DEFAULT 'pending' CHECK (
                    verification_status IN ('pending','verified','rejected')
                ),
                lifecycle_status TEXT NOT NULL DEFAULT 'active',
                outcome_status TEXT,
                related_memory_ids TEXT NOT NULL DEFAULT '[]',
                verification_evidence TEXT,
                created_by TEXT,
                verified_by TEXT,
                confirmed_by TEXT,
                confirmed_at TIMESTAMP,
                verified_at TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        existing_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(operational_memories)").fetchall()
        }
        rich_columns = {
            "incident_id": "TEXT",
            "proposal_id": "TEXT",
            "decision_id": "TEXT",
            "outcome_id": "TEXT",
            "lesson_id": "TEXT",
            "evidence_source": "TEXT",
            "source_freshness": "TEXT NOT NULL DEFAULT 'unknown'",
            "observation_time": "TIMESTAMP",
            "flight_instance_identity": "TEXT",
            "lifecycle_status": "TEXT NOT NULL DEFAULT 'active'",
            "outcome_status": "TEXT",
            "related_memory_ids": "TEXT NOT NULL DEFAULT '[]'",
            "verification_evidence": "TEXT",
            "confirmed_by": "TEXT",
            "confirmed_at": "TIMESTAMP",
        }
        for column_name, column_type in rich_columns.items():
            if column_name not in existing_columns:
                connection.execute(
                    f"ALTER TABLE operational_memories ADD COLUMN {column_name} {column_type}"
                )

        short_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(short_term_memories)").fetchall()
        }
        short_required_columns = {
            "active_disruption": "TEXT",
            "affected_flights": "TEXT NOT NULL DEFAULT '[]'",
            "research_findings": "TEXT NOT NULL DEFAULT '{}'",
            "rule_results": "TEXT NOT NULL DEFAULT '[]'",
            "planning_context": "TEXT NOT NULL DEFAULT '{}'",
            "agent_execution_state": "TEXT NOT NULL DEFAULT '{}'",
            "generated_proposals": "TEXT NOT NULL DEFAULT '[]'",
            "evidence_references": "TEXT NOT NULL DEFAULT '[]'",
            "checkpoint_metadata": "TEXT NOT NULL DEFAULT '{}'",
            "expires_at": "TIMESTAMP",
            "created_at": "TIMESTAMP DEFAULT CURRENT_TIMESTAMP",
            "updated_at": "TIMESTAMP DEFAULT CURRENT_TIMESTAMP",
        }
        for column_name, column_type in short_required_columns.items():
            if column_name not in short_columns:
                connection.execute(
                    f"ALTER TABLE short_term_memories ADD COLUMN {column_name} {column_type}"
                )

        connection.execute("CREATE INDEX IF NOT EXISTS idx_short_term_workflow ON short_term_memories(workflow_id)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_short_term_user_airport ON short_term_memories(user_id, airport)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_short_term_expiry ON short_term_memories(expires_at)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_operational_memories_workflow ON operational_memories(workflow_id)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_operational_memories_airport ON operational_memories(airport)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_operational_memories_type_status ON operational_memories(memory_type, verification_status)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_operational_memories_action ON operational_memories(action_id)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_operational_memories_flight ON operational_memories(flight_instance_identity)")

        connection.commit()
        logger.info("Memory tables initialized successfully")
    except Exception:
        connection.rollback()
        logger.exception("Failed to initialize memory tables")
        raise
    finally:
        connection.close()


def initialize_action_proposals_table():
    connection = get_db_connection()

    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS action_proposals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,

                action_id TEXT UNIQUE NOT NULL,
                workflow_id TEXT NOT NULL,
                airport TEXT NOT NULL,

                action_type TEXT NOT NULL,
                description TEXT NOT NULL,
                target_flight TEXT,

                payload TEXT,

                validation_status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (
                        validation_status IN (
                            'pending',
                            'validated',
                            'failed'
                        )
                    ),

                approval_status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (
                        approval_status IN (
                            'pending',
                            'approved',
                            'rejected'
                        )
                    ),

                execution_status TEXT NOT NULL DEFAULT 'not_started'
                    CHECK (
                        execution_status IN (
                            'not_started',
                            'completed',
                            'failed'
                        )
                    ),

                proposed_by TEXT,
                reviewed_by TEXT,
                review_comment TEXT,
                execution_result TEXT,

                version INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS action_proposal_generations (
                workflow_id TEXT PRIMARY KEY,
                status TEXT NOT NULL CHECK (
                    status IN ('in_progress', 'completed', 'failed')
                ),
                requested_by TEXT NOT NULL,
                lease_expires_at TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        existing_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(action_proposals)"
            ).fetchall()
        }
        if "version" not in existing_columns:
            connection.execute(
                "ALTER TABLE action_proposals "
                "ADD COLUMN version INTEGER NOT NULL DEFAULT 1"
            )

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_action_proposals_workflow
            ON action_proposals(workflow_id)
            """
        )

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_action_proposals_approval
            ON action_proposals(approval_status)
            """
        )

        connection.commit()

        logger.info(
            "Action proposals table initialized successfully"
        )

    except Exception:
        connection.rollback()
        logger.exception(
            "Failed to initialize action proposals table"
        )
        raise

    finally:
        connection.close()
