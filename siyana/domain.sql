CREATE TABLE IF NOT EXISTS regions (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE CHECK (length(name) BETWEEN 1 AND 80),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS schools (
    id INTEGER PRIMARY KEY,
    region_id INTEGER NOT NULL REFERENCES regions(id),
    name TEXT NOT NULL COLLATE NOCASE CHECK (length(name) BETWEEN 1 AND 180),
    code TEXT COLLATE NOCASE CHECK (code IS NULL OR length(code) BETWEEN 1 AND 24),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    UNIQUE (region_id, name)
);
CREATE UNIQUE INDEX IF NOT EXISTS school_codes ON schools(region_id, code) WHERE code IS NOT NULL;

CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY,
    order_id TEXT NOT NULL COLLATE NOCASE UNIQUE CHECK (length(order_id) BETWEEN 1 AND 64),
    school_id INTEGER NOT NULL REFERENCES schools(id),
    device TEXT NOT NULL COLLATE NOCASE CHECK (length(device) BETWEEN 1 AND 120),
    reporter TEXT NOT NULL CHECK (length(reporter) BETWEEN 1 AND 120),
    sla TEXT NOT NULL CHECK (sla IN ('Critical', 'High', 'Medium', 'Low')),
    details TEXT NOT NULL DEFAULT '' CHECK (length(details) <= 1000),
    tech_comment TEXT NOT NULL DEFAULT '' CHECK (length(tech_comment) <= 4000),
    rejection_reason TEXT NOT NULL DEFAULT '' CHECK (length(rejection_reason) <= 500),
    completed_by TEXT NOT NULL DEFAULT '',
    phase TEXT NOT NULL DEFAULT 'open' CHECK (phase IN ('open', 'supervisor', 'inspector', 'closed')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    created_by INTEGER NOT NULL REFERENCES users(id),
    assigned_to INTEGER REFERENCES users(id),
    request_key TEXT,
    request_hash TEXT CHECK (request_hash IS NULL OR length(request_hash) = 64),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    UNIQUE (created_by, request_key)
);
CREATE INDEX IF NOT EXISTS tickets_duplicate ON tickets(school_id, device) WHERE phase <> 'closed';
CREATE INDEX IF NOT EXISTS tickets_assignment ON tickets(assigned_to);
CREATE INDEX IF NOT EXISTS tickets_school ON tickets(school_id);

CREATE TRIGGER IF NOT EXISTS ticket_state_transition BEFORE UPDATE ON tickets
FOR EACH ROW WHEN
    NEW.school_id <> OLD.school_id OR NEW.created_by <> OLD.created_by
    OR NEW.order_id <> OLD.order_id OR NEW.version <> OLD.version + 1
    OR NOT (
        (OLD.phase = 'open' AND NEW.phase IN ('open', 'supervisor'))
        OR (OLD.phase = 'supervisor' AND NEW.phase IN ('open', 'inspector'))
        OR (OLD.phase = 'inspector' AND NEW.phase = 'closed')
    )
BEGIN
    SELECT RAISE(ABORT, 'Invalid ticket transition');
END;

CREATE TRIGGER IF NOT EXISTS ticket_assignment_scope BEFORE UPDATE OF assigned_to ON tickets
FOR EACH ROW WHEN NEW.assigned_to IS NOT NULL AND NEW.assigned_to IS NOT OLD.assigned_to
    AND NOT EXISTS (
        SELECT 1 FROM users u JOIN schools s ON s.id=NEW.school_id
        WHERE u.id=NEW.assigned_to AND u.role='tech' AND u.active=1
              AND (u.region_id IS NULL OR u.region_id=s.region_id)
    )
BEGIN
    SELECT RAISE(ABORT, 'Invalid technician assignment');
END;

CREATE TABLE IF NOT EXISTS ticket_images (
    ticket_id INTEGER NOT NULL REFERENCES tickets(id),
    slot TEXT NOT NULL CHECK (slot IN ('report', 'technician')),
    data BLOB NOT NULL CHECK (length(data) BETWEEN 1 AND 1572864),
    PRIMARY KEY (ticket_id, slot)
);
