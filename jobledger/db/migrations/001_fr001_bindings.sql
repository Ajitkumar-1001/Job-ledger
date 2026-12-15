-- 001: the decision-record core that FR-001 binds together (PRD §6.1, §8).
--
-- Each table has the three columns §8.1 gives every workspace-scoped table, plus only the columns
-- FR-001's acceptance checks read or write. Every other §8.2 table and column, row-level security,
-- and the ledger's sequence and hash arrive with the requirement that needs them.

CREATE TYPE proposal_status AS ENUM
  ('DRAFT', 'BLOCKED', 'PENDING_APPROVAL', 'APPROVED', 'REJECTED', 'EXPIRED', 'COMMITTED');

CREATE TABLE workspaces (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  created_at timestamptz NOT NULL DEFAULT now()
);

-- The ledger. The API supplies id, so a status row can name its event before the event is inserted.
CREATE TABLE decision_events (
  id           uuid PRIMARY KEY,
  workspace_id uuid NOT NULL REFERENCES workspaces (id),
  payload      jsonb NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE proposals (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id  uuid NOT NULL REFERENCES workspaces (id),
  status        proposal_status NOT NULL,
  last_event_id uuid NOT NULL REFERENCES decision_events (id) DEFERRABLE INITIALLY DEFERRED,
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE commits (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id    uuid NOT NULL REFERENCES workspaces (id),
  proposal_id     uuid NOT NULL REFERENCES proposals (id),
  ledger_event_id uuid NOT NULL REFERENCES decision_events (id) DEFERRABLE INITIALLY DEFERRED,
  created_at      timestamptz NOT NULL DEFAULT now()
);

-- jl_app is the API's request role. It appends events, and changes state only through functions.
GRANT USAGE ON SCHEMA public TO jl_app;
GRANT SELECT, INSERT ON decision_events TO jl_app;
GRANT SELECT ON proposals, commits TO jl_app;

-- jl_transition_proposal (PRD §8.8). p_status_event_id is the id of the COMMIT event that the caller
-- appends in the same transaction. It becomes proposals.last_event_id and commits.ledger_event_id.
--
-- ponytail: this is the transition FR-001's checks need and no more. It has the §8.8 parameters, but
-- only APPROVE is built, and it checks no authority, amount, expiry or compliance: any jl_app caller
-- can approve. Those checks, the other actions and the rest of the §8.8 return row arrive with their
-- own requirements.
CREATE FUNCTION jl_transition_proposal(
  p_workspace_id uuid, p_proposal_id uuid, p_action text, p_actor_id uuid,
  p_approved_amount_cents bigint, p_reason text, p_access_note_ack boolean, p_status_event_id uuid
) RETURNS TABLE (outcome proposal_status, commit_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  IF p_action IS DISTINCT FROM 'APPROVE' THEN
    RAISE EXCEPTION 'jl_transition_proposal: action % is not built', p_action
      USING ERRCODE = 'feature_not_supported';
  END IF;
  -- The row lock makes a second, concurrent approval wait and then find the proposal no longer pending.
  UPDATE proposals SET status = 'COMMITTED', last_event_id = p_status_event_id
   WHERE workspace_id = p_workspace_id AND id = p_proposal_id AND status = 'PENDING_APPROVAL';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'PROPOSAL_NOT_PENDING';
  END IF;
  INSERT INTO commits (workspace_id, proposal_id, ledger_event_id)
  VALUES (p_workspace_id, p_proposal_id, p_status_event_id)
  RETURNING id INTO commit_id;
  outcome := 'COMMITTED';
  RETURN NEXT;
END $$;
REVOKE ALL ON FUNCTION jl_transition_proposal(uuid, uuid, text, uuid, bigint, text, boolean, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION jl_transition_proposal(uuid, uuid, text, uuid, bigint, text, boolean, uuid) TO jl_app;

-- Bindings (FR-001): a status row and the event it references commit together, or not at all.
-- Deferred constraint triggers, so they judge the transaction at COMMIT.
--
-- Triggers on one row fire in name order. The PRD's name, trg_bind_*, sorts after PostgreSQL's own
-- RI_ConstraintTrigger_*, so a missing event would surface as a foreign-key violation. The quoted
-- "A_" prefix makes the binding fire first and report BINDING_EVENT_MISSING, as AC-001a requires.
--
-- §8.4: the event's payload carries the status and the id of the entity it binds.
CREATE FUNCTION trg_bind_proposal() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
  p proposals%ROWTYPE;
BEGIN
  -- NEW is the row as one statement left it. Read it again, as the transaction leaves it.
  SELECT * INTO p FROM proposals WHERE id = NEW.id;
  IF FOUND AND NOT EXISTS (
       SELECT FROM decision_events e
        WHERE e.id = p.last_event_id
          AND e.payload->>'proposal_id' = p.id::text
          AND e.payload->>'to_status' = p.status::text) THEN
    RAISE EXCEPTION 'BINDING_EVENT_MISSING' USING
      TABLE = TG_TABLE_NAME,
      DETAIL = format('proposal %s status %s event %s', p.id, p.status, p.last_event_id);
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER "A_trg_bind_proposal" AFTER INSERT OR UPDATE ON proposals
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_bind_proposal();

-- A commit has no status, so its event names the commit alone.
CREATE FUNCTION trg_bind_commit() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  IF NOT EXISTS (
       SELECT FROM decision_events e
        WHERE e.id = NEW.ledger_event_id
          AND e.payload->>'commit_id' = NEW.id::text) THEN
    RAISE EXCEPTION 'BINDING_EVENT_MISSING' USING
      TABLE = TG_TABLE_NAME,
      DETAIL = format('commit %s event %s', NEW.id, NEW.ledger_event_id);
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER "A_trg_bind_commit" AFTER INSERT OR UPDATE ON commits
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION trg_bind_commit();
