-- UNLOCK core domain schema (SQLite for prototype-grade production core;
-- see README for the Postgres+RLS migration path)

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS organizations (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memberships (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id),
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  role TEXT NOT NULL CHECK (role IN ('OWNER','ADMIN','MEMBER','VIEWER','OPERATOR')),
  created_at TEXT NOT NULL,
  UNIQUE(user_id, organization_id)
);

-- Goal ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS goals (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  created_by TEXT NOT NULL REFERENCES users(id),
  original_text TEXT NOT NULL,
  current_version INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE','COMPLETED','CANCELLED')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS goal_versions (
  id TEXT PRIMARY KEY,
  goal_id TEXT NOT NULL REFERENCES goals(id),
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  version INTEGER NOT NULL,
  goal_type TEXT NOT NULL,
  desired_outcome TEXT NOT NULL,
  business_type TEXT,
  country TEXT,
  city TEXT,
  constraints_json TEXT NOT NULL DEFAULT '{}',
  ai_model TEXT,
  ai_model_version TEXT,
  ai_confidence REAL,
  created_at TEXT NOT NULL,
  UNIQUE(goal_id, version)
);

-- Requirements / Dependencies --------------------------------------
CREATE TABLE IF NOT EXISTS requirements (
  id TEXT PRIMARY KEY,
  goal_id TEXT NOT NULL REFERENCES goals(id),
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  goal_version INTEGER NOT NULL,
  key TEXT NOT NULL,
  label TEXT NOT NULL,
  source TEXT NOT NULL,
  source_type TEXT NOT NULL,
  jurisdiction TEXT NOT NULL,
  last_verified TEXT,
  confidence REAL NOT NULL DEFAULT 1.0,
  status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','SATISFIED','BLOCKED','NEEDS_VERIFICATION')),
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dependencies (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  requirement_id TEXT NOT NULL REFERENCES requirements(id),
  depends_on_requirement_id TEXT NOT NULL REFERENCES requirements(id)
);

-- Actions ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS actions (
  id TEXT PRIMARY KEY,
  goal_id TEXT NOT NULL REFERENCES goals(id),
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  requirement_id TEXT REFERENCES requirements(id),
  action_type TEXT NOT NULL CHECK (action_type IN ('READ','PREPARE','REQUEST','EXECUTE','VERIFY')),
  risk_level TEXT NOT NULL CHECK (risk_level IN ('LOW','MEDIUM','HIGH','CRITICAL')),
  title TEXT NOT NULL,
  description TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'DISCOVERED' CHECK (state IN
    ('DISCOVERED','READY','WAITING','IN_PROGRESS','NEEDS_APPROVAL','SUBMITTED',
     'ACCEPTED','COMPLETED','VERIFIED','FAILED','BLOCKED','CANCELLED')),
  idempotency_key TEXT,
  external_reference TEXT,
  verification_evidence TEXT,
  verification_timestamp TEXT,
  requires_approval INTEGER NOT NULL DEFAULT 0,
  approved_by TEXT,
  approved_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS action_attempts (
  id TEXT PRIMARY KEY,
  action_id TEXT NOT NULL REFERENCES actions(id),
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  attempt_number INTEGER NOT NULL,
  outcome TEXT NOT NULL, -- SUCCESS | RETRYABLE_FAILURE | NON_RETRYABLE_FAILURE | RECONCILED
  detail TEXT,
  created_at TEXT NOT NULL
);

-- Documents ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS documents (
  id TEXT PRIMARY KEY,
  goal_id TEXT NOT NULL REFERENCES goals(id),
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  filename TEXT NOT NULL,
  doc_type TEXT,
  raw_text_ref TEXT,
  status TEXT NOT NULL DEFAULT 'UPLOADED' CHECK (status IN ('UPLOADED','SCANNED','CLASSIFIED','EXTRACTED','REVIEWED','FLAGGED_UNSAFE')),
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_extractions (
  id TEXT PRIMARY KEY,
  document_id TEXT NOT NULL REFERENCES documents(id),
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  fields_json TEXT NOT NULL,
  confirmed_by_user INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);

-- Durable workflow ------------------------------------------------------
CREATE TABLE IF NOT EXISTS workflow_runs (
  id TEXT PRIMARY KEY,
  goal_id TEXT NOT NULL REFERENCES goals(id),
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  status TEXT NOT NULL DEFAULT 'RUNNING' CHECK (status IN ('RUNNING','WAITING','PAUSED','CANCELLED','COMPLETED')),
  cursor INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_events (
  id TEXT PRIMARY KEY,
  workflow_run_id TEXT NOT NULL REFERENCES workflow_runs(id),
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  seq INTEGER NOT NULL,
  event_type TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(workflow_run_id, seq)
);

-- Outbox: guarantees DB state changes and emitted events don't drift ----
CREATE TABLE IF NOT EXISTS outbox (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  event_type TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  published INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);

-- Audit ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_events (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  target TEXT,
  reason TEXT,
  authorization TEXT,
  result TEXT,
  created_at TEXT NOT NULL
);

-- Notifications ------------------------------------------------------
CREATE TABLE IF NOT EXISTS notifications (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  user_id TEXT NOT NULL REFERENCES users(id),
  type TEXT NOT NULL,
  message TEXT NOT NULL,
  read INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);

-- Business profile: what this business actually is, which is what decides
-- which obligations it genuinely owes (rather than a generic checklist).
CREATE TABLE IF NOT EXISTS business_profiles (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL UNIQUE REFERENCES organizations(id),
  country TEXT NOT NULL DEFAULT 'Kenya',
  county TEXT,
  entity_type TEXT NOT NULL DEFAULT 'sole_proprietor'
    CHECK (entity_type IN ('sole_proprietor','partnership','limited_company')),
  business_type TEXT,
  has_employees INTEGER NOT NULL DEFAULT 0,
  employee_count INTEGER NOT NULL DEFAULT 0,
  gross_payroll_monthly REAL NOT NULL DEFAULT 0,
  annual_turnover REAL NOT NULL DEFAULT 0,
  vat_registered INTEGER NOT NULL DEFAULT 0,
  registered_on TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

-- One row per obligation per period. Generated from the catalogue plus the
-- profile; never hand-written, always regenerable.
CREATE TABLE IF NOT EXISTS obligation_instances (
  id TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  obligation_key TEXT NOT NULL,
  period_label TEXT NOT NULL,          -- '2026-07' or '2026'
  period_start TEXT NOT NULL,
  period_end TEXT NOT NULL,
  due_date TEXT NOT NULL,
  estimated_amount REAL,
  estimate_basis TEXT,
  status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','FILED','WAIVED')),
  filed_at TEXT,
  filed_by TEXT,
  filing_evidence TEXT,
  external_reference TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(organization_id, obligation_key, period_label)
);

CREATE INDEX IF NOT EXISTS idx_obligations_org_due
  ON obligation_instances(organization_id, due_date);

-- Idempotency ledger for external side effects -------------------------
CREATE TABLE IF NOT EXISTS idempotency_ledger (
  idempotency_key TEXT PRIMARY KEY,
  organization_id TEXT NOT NULL REFERENCES organizations(id),
  external_reference TEXT,
  status TEXT NOT NULL, -- PENDING | CONFIRMED | UNKNOWN
  created_at TEXT NOT NULL
);
