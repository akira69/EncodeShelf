CREATE TABLE files (
    id TEXT PRIMARY KEY NOT NULL,
    root_id TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    available INTEGER NOT NULL DEFAULT 1,
    first_seen INTEGER NOT NULL DEFAULT (unixepoch()),
    details TEXT NOT NULL DEFAULT '{}',
    UNIQUE(root_id, relative_path)
);
CREATE TABLE provider_mappings (
    file_id TEXT NOT NULL REFERENCES files(id),
    provider TEXT NOT NULL,
    remote_id TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY(file_id, provider)
);
CREATE TABLE jobs (
    id TEXT PRIMARY KEY NOT NULL,
    file_id TEXT NOT NULL REFERENCES files(id),
    state TEXT NOT NULL CHECK(state IN ('waiting_space','queued','encoding','ready','no_savings',
        'failed','discarded','replacing','verifying','verification_pending','complete')),
    revision TEXT NOT NULL DEFAULT (lower(hex(randomblob(24)))),
    created_at INTEGER NOT NULL DEFAULT (unixepoch()),
    details TEXT NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX one_active_job_per_file ON jobs(file_id)
    WHERE state NOT IN ('complete','discarded','failed','no_savings');
CREATE TABLE reservations (
    job_id TEXT NOT NULL REFERENCES jobs(id),
    volume_id TEXT NOT NULL,
    bytes INTEGER NOT NULL CHECK(bytes >= 0),
    PRIMARY KEY(job_id, volume_id)
);
CREATE TABLE replacement_journals (
    job_id TEXT PRIMARY KEY NOT NULL REFERENCES jobs(id),
    phase TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE preferences (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL);
CREATE TABLE sessions (digest BLOB PRIMARY KEY NOT NULL, expires_at INTEGER NOT NULL);
CREATE TABLE path_claims (
    path TEXT PRIMARY KEY NOT NULL,
    job_id TEXT NOT NULL REFERENCES jobs(id)
);
