-- M1 schema: enums, tables, RLS, grants, ledger triggers, bindings, policies (PRD §8).
-- Runs as jl_owner.

-- ---------- enums (§8.3) ----------
CREATE TYPE actor_role AS ENUM ('site_manager','regional_manager','director_facilities','cfo','compliance_officer','ap_reviewer');
CREATE TYPE actor_type AS ENUM ('agent','human','system');
CREATE TYPE trade AS ENUM ('HVAC','PLUMBING','ELECTRICAL');
CREATE TYPE urgency AS ENUM ('EMERGENCY','URGENT','ROUTINE');
CREATE TYPE work_order_status AS ENUM ('OPEN','TRIAGE','DISPATCHED','CLOSED');
CREATE TYPE proposal_type AS ENUM ('DISPATCH','CHANGE_ORDER');
CREATE TYPE proposal_status AS ENUM ('DRAFT','BLOCKED','PENDING_APPROVAL','APPROVED','REJECTED','EXPIRED','COMMITTED');
CREATE TYPE proposal_selection AS ENUM ('SUGGESTED','MANUAL');
CREATE TYPE record_origin AS ENUM ('GATE','SEED_GATE','FIXTURE_OUT_OF_GATE');
CREATE TYPE document_kind AS ENUM ('SERVICE_REQUEST','ESTIMATE','INVOICE','PRIOR_INVOICE','CHECK_EVENT','PHOTO','TECHNICIAN_REPORT');
CREATE TYPE compliance_kind AS ENUM ('COI','LICENSE');
CREATE TYPE event_type AS ENUM ('PROPOSAL','RULE_EVAL','EXTRACTION','EVIDENCE_LINK','HUMAN_DECISION','COMMIT','REVIEW_FINDING','EXPIRY');
CREATE TYPE workspace_kind AS ENUM ('VISITOR','SHARED','EVAL');
CREATE TYPE workspace_status AS ENUM ('SEEDING','READY');

-- ---------- helpers ----------
CREATE FUNCTION jl_current_workspace() RETURNS uuid LANGUAGE sql STABLE AS
$$ SELECT nullif(current_setting('app.workspace_id', true), '')::uuid $$;

-- ---------- global tables ----------
CREATE TABLE policies (
  version int PRIMARY KEY,
  values  jsonb NOT NULL
);
INSERT INTO policies (version, values) VALUES
 (1, '{"authority_limit":{"site_manager":75000,"regional_manager":250000,"director_facilities":1000000,"cfo":null},
       "role_order":["site_manager","regional_manager","director_facilities","cfo"],
       "trade_nte":{"HVAC":75000,"PLUMBING":50000,"ELECTRICAL":60000},
       "proposal_ttl_seconds":86400,"geofence_radius_m":200,"reason_min_length":20}'),
 (2, '{"authority_limit":{"site_manager":100000,"regional_manager":250000,"director_facilities":1000000,"cfo":null},
       "role_order":["site_manager","regional_manager","director_facilities","cfo"],
       "trade_nte":{"HVAC":75000,"PLUMBING":50000,"ELECTRICAL":60000},
       "proposal_ttl_seconds":86400,"geofence_radius_m":200,"reason_min_length":20}');

CREATE TABLE workspaces (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  kind workspace_kind NOT NULL DEFAULT 'VISITOR',
  status workspace_status NOT NULL DEFAULT 'SEEDING',
  policy_version int NOT NULL DEFAULT 1 REFERENCES policies(version),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX workspaces_created_at ON workspaces (created_at);

-- ---------- workspace-scoped tables (§8.2) ----------
CREATE TABLE actors (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  actor_key text NOT NULL,
  display_name text NOT NULL,
  role actor_role NOT NULL,
  UNIQUE (workspace_id, actor_key)
);
CREATE TABLE sites (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  site_key text NOT NULL,
  name text NOT NULL,
  lat_e6 int NOT NULL,
  lon_e6 int NOT NULL,
  site_phone_e164 text NOT NULL CHECK (site_phone_e164 ~ '^\+[1-9][0-9]{6,14}$'),
  access_note text,
  UNIQUE (workspace_id, site_key)
);
CREATE TABLE assets (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  site_id uuid NOT NULL REFERENCES sites(id),
  asset_key text NOT NULL,
  name text NOT NULL,
  trade trade NOT NULL,
  UNIQUE (workspace_id, asset_key)
);
CREATE TABLE vendors (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  vendor_key text NOT NULL,
  name text NOT NULL,
  trades trade[] NOT NULL,
  preferred bool NOT NULL,
  performance_score smallint NOT NULL CHECK (performance_score BETWEEN 0 AND 100),
  UNIQUE (workspace_id, vendor_key)
);
CREATE TABLE compliance_documents (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  vendor_id uuid NOT NULL REFERENCES vendors(id),
  kind compliance_kind NOT NULL,
  trade trade CHECK ((trade IS NOT NULL) = (kind = 'LICENSE')),
  document_number text NOT NULL,
  expires_on date NOT NULL,
  row_sha256 char(64) NOT NULL
);
CREATE TABLE rate_cards (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  vendor_id uuid NOT NULL UNIQUE REFERENCES vendors(id),
  labor_rate_cents_per_hour int NOT NULL,
  trip_charge_cents int NOT NULL,
  materials_markup_cap_bp int NOT NULL,
  row_sha256 char(64) NOT NULL
);

CREATE TABLE decision_events (
  id uuid PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  work_order_id uuid NOT NULL,
  seq bigint NOT NULL,
  event_type event_type NOT NULL,
  actor_type actor_type NOT NULL,
  actor_id text NOT NULL,
  actor_role actor_role CHECK ((actor_role IS NOT NULL) = (actor_type = 'human')),
  authority_limit_at_time bigint,
  payload jsonb NOT NULL,
  evidence_refs jsonb NOT NULL DEFAULT '[]',
  policy_version int NOT NULL,
  rule_ids text[] NOT NULL DEFAULT '{}',
  model_id text,
  prompt_version text,
  input_hash char(64),
  output_hash char(64),
  idempotency_key text,
  corrects_event_id uuid REFERENCES decision_events(id),
  prev_hash char(64),
  hash char(64),
  created_at timestamptz NOT NULL,
  UNIQUE (work_order_id, seq),
  CHECK ((model_id IS NOT NULL AND prompt_version IS NOT NULL) = (event_type = 'EXTRACTION')),
  CHECK ((prev_hash IS NULL) = (hash IS NULL))
);
CREATE UNIQUE INDEX decision_events_idempotency ON decision_events (workspace_id, idempotency_key) WHERE idempotency_key IS NOT NULL;

CREATE TABLE ledger_heads (
  work_order_id uuid PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  last_seq bigint NOT NULL DEFAULT 0,
  last_hash char(64) NOT NULL DEFAULT repeat('0', 64)
);

CREATE TABLE work_orders (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  wo_number text NOT NULL,
  site_id uuid NOT NULL REFERENCES sites(id),
  asset_id uuid REFERENCES assets(id),
  trade trade,
  description text NOT NULL CHECK (char_length(description) <= 2000),
  urgency urgency NOT NULL,
  status work_order_status NOT NULL,
  safety_match bool NOT NULL DEFAULT false,
  safety_sources text[] NOT NULL DEFAULT '{}',
  nte_cents bigint NOT NULL CHECK (nte_cents > 0),
  effective_nte_cents bigint NOT NULL CHECK (effective_nte_cents > 0),
  vendor_id uuid REFERENCES vendors(id),
  scheduled_service_date date,
  fixture_key text,
  last_event_id uuid NOT NULL REFERENCES decision_events(id) DEFERRABLE INITIALLY DEFERRED,
  UNIQUE (workspace_id, wo_number),
  CHECK (trade IS NOT NULL OR status = 'TRIAGE'),
  CHECK (NOT safety_match OR urgency = 'EMERGENCY')
);
ALTER TABLE decision_events ADD FOREIGN KEY (work_order_id) REFERENCES work_orders(id) DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE ledger_heads ADD FOREIGN KEY (work_order_id) REFERENCES work_orders(id) ON DELETE CASCADE;

CREATE TABLE documents (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  work_order_id uuid NOT NULL REFERENCES work_orders(id),
  kind document_kind NOT NULL,
  version int NOT NULL,
  fixture_key text,
  body jsonb NOT NULL,
  sha256 char(64) NOT NULL,
  received_at timestamptz NOT NULL,
  UNIQUE (work_order_id, kind, version)
);

CREATE TABLE proposals (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  work_order_id uuid NOT NULL REFERENCES work_orders(id),
  type proposal_type NOT NULL,
  status proposal_status NOT NULL,
  amount_cents bigint NOT NULL CHECK (amount_cents > 0),
  vendor_id uuid REFERENCES vendors(id) CHECK ((vendor_id IS NOT NULL) = (type = 'DISPATCH')),
  estimate_document_id uuid REFERENCES documents(id) CHECK ((estimate_document_id IS NOT NULL) = (type = 'CHANGE_ORDER')),
  required_role actor_role NOT NULL,
  selection proposal_selection NOT NULL,
  origin record_origin NOT NULL DEFAULT 'GATE',
  expires_at timestamptz CHECK (status <> 'PENDING_APPROVAL' OR expires_at IS NOT NULL),
  decided_at timestamptz,
  last_event_id uuid NOT NULL REFERENCES decision_events(id) DEFERRABLE INITIALLY DEFERRED
);
CREATE UNIQUE INDEX proposals_one_pending ON proposals (work_order_id, type) WHERE status = 'PENDING_APPROVAL';

CREATE TABLE commits (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  proposal_id uuid NOT NULL UNIQUE REFERENCES proposals(id),
  approved_amount_cents bigint NOT NULL,
  approver_actor_id uuid NOT NULL REFERENCES actors(id),
  approver_role actor_role NOT NULL,
  authority_limit_at_time bigint,
  policy_version int NOT NULL REFERENCES policies(version),
  committed_at timestamptz NOT NULL,
  ledger_event_id uuid NOT NULL REFERENCES decision_events(id) DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE change_orders (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  work_order_id uuid NOT NULL REFERENCES work_orders(id),
  commit_id uuid REFERENCES commits(id),
  origin record_origin NOT NULL,
  estimate_document_id uuid NOT NULL REFERENCES documents(id),
  approved_amount_cents bigint NOT NULL,
  approved_by_actor_id uuid NOT NULL REFERENCES actors(id),
  approver_role actor_role,
  policy_version int,
  approved_at timestamptz NOT NULL,
  CHECK ((origin = 'FIXTURE_OUT_OF_GATE') = (commit_id IS NULL))
);

-- ---------- RLS (§8.1): enabled and forced; policy ws_isolation for jl_app and jl_seeder ----------
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['actors','sites','assets','vendors','compliance_documents','rate_cards',
                           'work_orders','documents','proposals','commits','change_orders',
                           'decision_events','ledger_heads']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY ws_isolation ON %I TO jl_app, jl_seeder USING (workspace_id = jl_current_workspace()) WITH CHECK (workspace_id = jl_current_workspace())', t);
  END LOOP;
END $$;

-- ---------- grants (mutability lines of §8.2) ----------
GRANT USAGE ON SCHEMA public TO jl_app, jl_seeder, jl_maint;
GRANT SELECT ON policies TO jl_app, jl_seeder, jl_maint;
GRANT SELECT ON schema_migrations TO jl_app;
GRANT INSERT, SELECT ON workspaces TO jl_seeder;
GRANT UPDATE (status) ON workspaces TO jl_seeder;
GRANT SELECT, DELETE ON workspaces TO jl_maint;
GRANT SELECT ON actors, sites, assets, vendors, compliance_documents, rate_cards TO jl_app, jl_maint;
GRANT INSERT, SELECT ON actors, sites, assets, vendors, compliance_documents, rate_cards TO jl_seeder;
GRANT SELECT ON work_orders, proposals, commits, change_orders TO jl_app, jl_maint;
GRANT INSERT, SELECT ON work_orders, proposals, commits, change_orders TO jl_seeder;
GRANT INSERT, SELECT ON documents TO jl_app, jl_seeder;
GRANT SELECT, DELETE ON documents TO jl_maint;
GRANT INSERT, SELECT ON decision_events TO jl_app, jl_seeder;
GRANT SELECT, DELETE ON decision_events TO jl_maint;
GRANT SELECT ON ledger_heads TO jl_app, jl_seeder, jl_maint;
GRANT DELETE ON actors, sites, assets, vendors, compliance_documents, rate_cards, work_orders, proposals, commits, change_orders, ledger_heads TO jl_maint;

-- workspaces.status moves SEEDING -> READY only (§8.2)
CREATE FUNCTION trg_fn_workspace_status() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NOT (OLD.status = 'SEEDING' AND NEW.status = 'READY') THEN
    RAISE EXCEPTION 'WORKSPACE_STATUS_INVALID' USING DETAIL = format('%s -> %s', OLD.status, NEW.status);
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_workspace_status BEFORE UPDATE OF status ON workspaces
  FOR EACH ROW EXECUTE FUNCTION trg_fn_workspace_status();

-- ---------- workspace read for jl_app ----------
CREATE FUNCTION jl_workspace_get(p_id uuid) RETURNS workspaces
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS
$$ SELECT * FROM workspaces WHERE id = p_id $$;
REVOKE ALL ON FUNCTION jl_workspace_get(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION jl_workspace_get(uuid) TO jl_app, jl_seeder;

-- ---------- ledger (§8.2 decision_events, ledger_heads) ----------
CREATE FUNCTION trg_fn_ledger_head_create() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
  INSERT INTO ledger_heads (work_order_id, workspace_id) VALUES (NEW.id, NEW.workspace_id);
  RETURN NEW;
END $$;
CREATE TRIGGER trg_ledger_head_create AFTER INSERT ON work_orders
  FOR EACH ROW EXECUTE FUNCTION trg_fn_ledger_head_create();

CREATE FUNCTION jl_lock_chain(p_workspace_id uuid, p_work_order_id uuid)
RETURNS TABLE (last_seq bigint, last_hash char(64), db_now timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
  RETURN QUERY
    SELECT h.last_seq, h.last_hash, now()
    FROM ledger_heads h
    WHERE h.work_order_id = p_work_order_id AND h.workspace_id = p_workspace_id
    FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'NOT_FOUND' USING ERRCODE = 'P0002';
  END IF;
  PERFORM set_config('app.chain_locked.w' || replace(p_work_order_id::text, '-', '_'), '1', true);
END $$;
REVOKE ALL ON FUNCTION jl_lock_chain(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION jl_lock_chain(uuid, uuid) TO jl_app, jl_seeder;

CREATE FUNCTION trg_fn_ledger_append() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE h ledger_heads%ROWTYPE;
BEGIN
  IF current_setting('app.chain_locked.w' || replace(NEW.work_order_id::text, '-', '_'), true) IS DISTINCT FROM '1' THEN
    RAISE EXCEPTION 'LEDGER_SEQUENCE_CONFLICT' USING DETAIL = 'chain head not locked in this transaction';
  END IF;
  SELECT * INTO h FROM ledger_heads WHERE work_order_id = NEW.work_order_id;
  IF NEW.seq <> h.last_seq + 1 THEN
    RAISE EXCEPTION 'LEDGER_SEQUENCE_CONFLICT' USING DETAIL = format('expected seq %s got %s', h.last_seq + 1, NEW.seq);
  END IF;
  IF NEW.hash IS NOT NULL AND NEW.prev_hash <> h.last_hash THEN
    RAISE EXCEPTION 'LEDGER_SEQUENCE_CONFLICT' USING DETAIL = 'prev_hash does not match chain head';
  END IF;
  UPDATE ledger_heads SET last_seq = NEW.seq, last_hash = coalesce(NEW.hash, last_hash)
   WHERE work_order_id = NEW.work_order_id;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_ledger_append BEFORE INSERT ON decision_events
  FOR EACH ROW EXECUTE FUNCTION trg_fn_ledger_append();

CREATE FUNCTION trg_fn_ledger_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' AND current_user = 'jl_maint' THEN
    RETURN OLD;
  END IF;
  RAISE EXCEPTION 'LEDGER_IMMUTABLE' USING DETAIL = TG_OP;
END $$;
CREATE TRIGGER trg_ledger_immutable BEFORE UPDATE OR DELETE ON decision_events
  FOR EACH ROW EXECUTE FUNCTION trg_fn_ledger_immutable();
CREATE TRIGGER trg_ledger_immutable_truncate BEFORE TRUNCATE ON decision_events
  FOR EACH STATEMENT EXECUTE FUNCTION trg_fn_ledger_immutable();

-- documents insert-only (FR-007)
CREATE FUNCTION trg_fn_documents_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' AND current_user = 'jl_maint' THEN
    RETURN OLD;
  END IF;
  RAISE EXCEPTION 'DOCUMENT_IMMUTABLE' USING DETAIL = TG_OP;
END $$;
CREATE TRIGGER trg_documents_immutable BEFORE UPDATE OR DELETE ON documents
  FOR EACH ROW EXECUTE FUNCTION trg_fn_documents_immutable();

-- ---------- bindings (FR-001): state and event commit together ----------
-- Deferred constraint triggers. The FK on last_event_id is deferred too; trigger names are quoted uppercase
-- "A_…" so they sort before PostgreSQL's RI triggers and raise BINDING_EVENT_MISSING.
CREATE FUNCTION trg_fn_bind_work_order() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE e decision_events%ROWTYPE; ok bool;
BEGIN
  SELECT * INTO e FROM decision_events WHERE id = NEW.last_event_id;
  IF NOT FOUND OR e.work_order_id <> NEW.id THEN
    RAISE EXCEPTION 'BINDING_EVENT_MISSING' USING DETAIL = format('work_order %s event %s', NEW.id, NEW.last_event_id);
  END IF;
  ok := CASE e.event_type
          WHEN 'EVIDENCE_LINK' THEN e.payload->>'to_status' = NEW.status::text
          WHEN 'COMMIT' THEN coalesce(e.payload->'effect'->>'work_order_status', NEW.status::text) = NEW.status::text
          ELSE true END;
  IF NOT ok THEN
    RAISE EXCEPTION 'BINDING_EVENT_MISSING' USING DETAIL = format('work_order %s status %s not bound by event %s', NEW.id, NEW.status, e.id);
  END IF;
  RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER "A_trg_bind_work_order" AFTER INSERT OR UPDATE OF status, last_event_id ON work_orders
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_fn_bind_work_order();

CREATE FUNCTION trg_fn_bind_proposal() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE e decision_events%ROWTYPE;
BEGIN
  IF NEW.status IN ('DRAFT', 'APPROVED') THEN
    RAISE EXCEPTION 'BINDING_EVENT_MISSING' USING DETAIL = format('proposal %s rests in %s', NEW.id, NEW.status);
  END IF;
  SELECT * INTO e FROM decision_events WHERE id = NEW.last_event_id;
  IF NOT FOUND OR e.work_order_id <> NEW.work_order_id
     OR e.payload->>'to_status' IS DISTINCT FROM NEW.status::text THEN
    RAISE EXCEPTION 'BINDING_EVENT_MISSING' USING DETAIL = format('proposal %s status %s event %s', NEW.id, NEW.status, NEW.last_event_id);
  END IF;
  RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER "A_trg_bind_proposal" AFTER INSERT OR UPDATE OF status, last_event_id ON proposals
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_fn_bind_proposal();

CREATE FUNCTION trg_fn_bind_commit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE e decision_events%ROWTYPE;
BEGIN
  SELECT * INTO e FROM decision_events WHERE id = NEW.ledger_event_id;
  IF NOT FOUND OR e.event_type <> 'COMMIT'
     OR (e.payload->>'commit_id')::uuid IS DISTINCT FROM NEW.id
     OR (e.payload->>'amount_cents')::bigint IS DISTINCT FROM NEW.approved_amount_cents THEN
    RAISE EXCEPTION 'BINDING_EVENT_MISSING' USING DETAIL = format('commit %s event %s', NEW.id, NEW.ledger_event_id);
  END IF;
  RETURN NEW;
END $$;
CREATE CONSTRAINT TRIGGER "A_trg_bind_commit" AFTER INSERT ON commits
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_fn_bind_commit();

-- ---------- AUTH-01 (§7) and the commit authority guard ----------
CREATE FUNCTION jl_auth_01(p_role actor_role, p_amount_cents bigint, p_policy_version int)
RETURNS TABLE (result text, reason_code text, limit_cents bigint, required_role actor_role)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public AS $$
DECLARE v jsonb; lim jsonb; r text;
BEGIN
  SELECT values INTO v FROM policies WHERE version = p_policy_version;
  FOR r IN SELECT jsonb_array_elements_text(v->'role_order') LOOP
    lim := v->'authority_limit'->r;
    IF lim = 'null'::jsonb OR (lim)::bigint >= p_amount_cents THEN
      required_role := r::actor_role; EXIT;
    END IF;
  END LOOP;
  IF NOT (v->'authority_limit' ? p_role::text) THEN
    result := 'DENY'; reason_code := 'ROLE_CANNOT_DECIDE'; limit_cents := NULL; RETURN NEXT; RETURN;
  END IF;
  lim := v->'authority_limit'->p_role::text;
  limit_cents := CASE WHEN lim = 'null'::jsonb THEN NULL ELSE (lim)::bigint END;
  IF limit_cents IS NULL OR limit_cents >= p_amount_cents THEN
    result := 'ALLOW'; reason_code := NULL;
  ELSE
    result := 'DENY'; reason_code := 'AUTHORITY_EXCEEDED';
  END IF;
  RETURN NEXT;
END $$;
GRANT EXECUTE ON FUNCTION jl_auth_01(actor_role, bigint, int) TO jl_app, jl_seeder;

CREATE FUNCTION trg_fn_commit_authority() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE a record;
BEGIN
  SELECT * INTO a FROM jl_auth_01(NEW.approver_role, NEW.approved_amount_cents, NEW.policy_version);
  IF a.result <> 'ALLOW' THEN
    RAISE EXCEPTION '%', a.reason_code USING DETAIL = format('role %s amount %s', NEW.approver_role, NEW.approved_amount_cents);
  END IF;
  NEW.authority_limit_at_time := a.limit_cents;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_commit_authority BEFORE INSERT ON commits
  FOR EACH ROW EXECUTE FUNCTION trg_fn_commit_authority();

-- ---------- seed-only origins (FR-064, AC-064b) ----------
CREATE FUNCTION trg_fn_change_order_origin() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE ws_status workspace_status;
BEGIN
  IF NEW.origin <> 'GATE' THEN
    SELECT status INTO ws_status FROM workspaces WHERE id = NEW.workspace_id;
    IF session_user <> 'jl_seeder' OR ws_status <> 'SEEDING' THEN
      RAISE EXCEPTION 'ORIGIN_SEED_ONLY';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_change_order_origin BEFORE INSERT ON change_orders
  FOR EACH ROW EXECUTE FUNCTION trg_fn_change_order_origin();

CREATE FUNCTION trg_fn_safety_no_downgrade() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.safety_match AND NOT NEW.safety_match THEN
    RAISE EXCEPTION 'SAFETY_DOWNGRADE_FORBIDDEN';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_safety_no_downgrade BEFORE UPDATE OF safety_match ON work_orders
  FOR EACH ROW EXECUTE FUNCTION trg_fn_safety_no_downgrade();

CREATE FUNCTION trg_fn_asset_at_site() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
  IF NEW.asset_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM assets WHERE id = NEW.asset_id AND site_id = NEW.site_id) THEN
    RAISE EXCEPTION 'VALIDATION_FAILED' USING DETAIL = 'asset not at site';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_asset_at_site BEFORE INSERT ON work_orders
  FOR EACH ROW EXECUTE FUNCTION trg_fn_asset_at_site();

-- ---------- jl_transition_proposal (APPROVE path only; the rest is M2) ----------
-- ponytail: M1 implements APPROVE for AC-001a; REJECT/OVERRIDE/EXPIRE_NOW arrive in C-02.
CREATE FUNCTION jl_transition_proposal(
  p_workspace_id uuid, p_proposal_id uuid, p_action text, p_actor_id uuid,
  p_approved_amount_cents bigint, p_reason text, p_access_note_ack bool, p_status_event_id uuid)
RETURNS TABLE (outcome text, proposal proposals, commit commits, auth_result text, auth_reason text, auth_limit bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE p proposals%ROWTYPE; a actors%ROWTYPE; au record; c commits%ROWTYPE; amt bigint;
        ws workspaces%ROWTYPE;
BEGIN
  IF p_action <> 'APPROVE' THEN
    RAISE EXCEPTION 'VALIDATION_FAILED' USING DETAIL = 'only APPROVE is implemented in M1';
  END IF;
  SELECT * INTO ws FROM workspaces WHERE id = p_workspace_id;
  SELECT * INTO p FROM proposals WHERE id = p_proposal_id AND workspace_id = p_workspace_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'NOT_FOUND' USING ERRCODE = 'P0002'; END IF;
  SELECT * INTO a FROM actors WHERE id = p_actor_id AND workspace_id = p_workspace_id;
  IF NOT FOUND THEN RAISE EXCEPTION 'ACTOR_NOT_FOUND'; END IF;
  IF p.status = 'BLOCKED' THEN RAISE EXCEPTION 'PROPOSAL_BLOCKED'; END IF;
  IF p.status = 'EXPIRED' THEN RAISE EXCEPTION 'PROPOSAL_EXPIRED'; END IF;
  IF p.status <> 'PENDING_APPROVAL' THEN RAISE EXCEPTION 'PROPOSAL_NOT_PENDING'; END IF;
  IF now() >= p.expires_at THEN RAISE EXCEPTION 'PROPOSAL_EXPIRED'; END IF;
  amt := coalesce(p_approved_amount_cents, p.amount_cents);
  IF p_approved_amount_cents IS NOT NULL AND p_approved_amount_cents <> p.amount_cents THEN
    IF p.type = 'DISPATCH' THEN RAISE EXCEPTION 'EDIT_NOT_ALLOWED'; END IF;
    IF amt < p.amount_cents THEN RAISE EXCEPTION 'AMOUNT_BELOW_PROPOSED'; END IF;
    IF length(trim(coalesce(p_reason, ''))) < (SELECT (values->>'reason_min_length')::int FROM policies WHERE version = ws.policy_version) THEN
      RAISE EXCEPTION 'REASON_TOO_SHORT';
    END IF;
  END IF;
  SELECT * INTO au FROM jl_auth_01(a.role, amt, ws.policy_version);
  IF au.result <> 'ALLOW' THEN RAISE EXCEPTION '%', au.reason_code; END IF;

  INSERT INTO commits (workspace_id, proposal_id, approved_amount_cents, approver_actor_id, approver_role,
                       policy_version, committed_at, ledger_event_id)
  VALUES (p_workspace_id, p.id, amt, a.id, a.role, ws.policy_version, now(), p_status_event_id)
  RETURNING * INTO c;
  UPDATE proposals SET status = 'COMMITTED', decided_at = now(), last_event_id = p_status_event_id
   WHERE id = p.id RETURNING * INTO p;
  IF p.type = 'DISPATCH' THEN
    UPDATE work_orders SET status = 'DISPATCHED', vendor_id = p.vendor_id, last_event_id = p_status_event_id
     WHERE id = p.work_order_id;
  ELSE
    INSERT INTO change_orders (workspace_id, work_order_id, commit_id, origin, estimate_document_id,
                               approved_amount_cents, approved_by_actor_id, approver_role, policy_version, approved_at)
    VALUES (p_workspace_id, p.work_order_id, c.id, 'GATE', p.estimate_document_id, amt, a.id, a.role, ws.policy_version, now());
    UPDATE work_orders SET effective_nte_cents = amt, last_event_id = p_status_event_id WHERE id = p.work_order_id;
  END IF;
  outcome := 'COMMITTED'; proposal := p; commit := c;
  auth_result := au.result; auth_reason := au.reason_code; auth_limit := au.limit_cents;
  RETURN NEXT;
END $$;
REVOKE ALL ON FUNCTION jl_transition_proposal(uuid, uuid, text, uuid, bigint, text, bool, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION jl_transition_proposal(uuid, uuid, text, uuid, bigint, text, bool, uuid) TO jl_app;
