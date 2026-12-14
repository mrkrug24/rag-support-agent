CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS documents (
  id text, version integer, scope text, tenant text, kind text,
  title text, body text, current boolean NOT NULL, PRIMARY KEY (id, version)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_current ON documents(id) WHERE current;
CREATE TABLE IF NOT EXISTS chunks (
  id text, version integer, chunk integer, body text, embedding vector(512),
  PRIMARY KEY(id, version, chunk),
  FOREIGN KEY(id,version) REFERENCES documents(id,version)
);
CREATE TABLE IF NOT EXISTS memory (
  space text, owner text, id text, version integer, value text, deleted boolean,
  PRIMARY KEY(space,owner,id)
);
CREATE TABLE IF NOT EXISTS memory_vectors (
  space text, owner text, id text, version integer, embedding vector(512),
  PRIMARY KEY(space,owner,id,version)
);
CREATE TABLE IF NOT EXISTS requests (
  space text, owner text, dialog text, idem text, id text UNIQUE,
  trace text, input_hash text, input text, response text DEFAULT '',
  status text, config text, result jsonb, created timestamptz DEFAULT clock_timestamp(),
  PRIMARY KEY(space,owner,dialog,idem)
);
ALTER TABLE requests ADD COLUMN IF NOT EXISTS lease_until timestamptz;
CREATE UNIQUE INDEX IF NOT EXISTS one_running ON requests(space,owner,dialog)
  WHERE status='running';
CREATE TABLE IF NOT EXISTS proposals (
  space text, owner text, dialog text, id text, payload jsonb, active boolean,
  PRIMARY KEY(space,owner,id)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_proposal ON proposals(space,owner,dialog) WHERE active;
CREATE TABLE IF NOT EXISTS accounts (id text PRIMARY KEY, payload jsonb);
CREATE TABLE IF NOT EXISTS statuses (service text, region text, payload jsonb, PRIMARY KEY(service,region));
CREATE TABLE IF NOT EXISTS tickets (
  space text, id text, owner text, tenant text, payload jsonb, PRIMARY KEY(space,id)
);
CREATE TABLE IF NOT EXISTS ticket_replays (
  space text, owner text, idem text, digest text, ticket text,
  PRIMARY KEY(space,owner,idem)
);
CREATE TABLE IF NOT EXISTS tool_audit (
  seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  space text, request_id text, owner text, name text, args jsonb, result jsonb, status text
);
CREATE SEQUENCE IF NOT EXISTS ticket_number START 1000;

-- Измененные данные есть только в пространстве пробы
CREATE TABLE IF NOT EXISTS lab_overrides (
  space text, kind text, id text, payload jsonb, PRIMARY KEY(space,kind,id)
);
