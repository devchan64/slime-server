CREATE SCHEMA IF NOT EXISTS game;
CREATE TABLE IF NOT EXISTS game.players (
  id text PRIMARY KEY, channel text NOT NULL DEFAULT 'meadow',
  generation bigint NOT NULL DEFAULT 0, active boolean NOT NULL DEFAULT false,
  epoch bigint NOT NULL DEFAULT 0, head bigint NOT NULL DEFAULT 0,
  seen double precision NOT NULL DEFAULT 0, data jsonb NOT NULL);
CREATE INDEX IF NOT EXISTS player_channel ON game.players(channel);
CREATE INDEX IF NOT EXISTS player_active_seen ON game.players(seen,channel) WHERE active;
CREATE TABLE IF NOT EXISTS game.cognito_players (
  issuer text NOT NULL, subject uuid NOT NULL, player_id text NOT NULL UNIQUE,
  PRIMARY KEY (issuer,subject));
ALTER TABLE game.cognito_players ADD COLUMN IF NOT EXISTS open_world_player_id text
  REFERENCES game.players(id) ON DELETE SET NULL;
CREATE TABLE IF NOT EXISTS game.cognito_sessions (
  player_id text NOT NULL REFERENCES game.cognito_players(player_id),
  token_family uuid NOT NULL, generation bigint NOT NULL, PRIMARY KEY(player_id,token_family));
ALTER TABLE game.cognito_sessions ADD COLUMN IF NOT EXISTS character_id text;
CREATE TABLE IF NOT EXISTS game.story_characters (
  owner_id text NOT NULL REFERENCES game.cognito_players(player_id) ON DELETE CASCADE,
  season_id text NOT NULL,
  player_id text NOT NULL UNIQUE REFERENCES game.players(id) ON DELETE CASCADE,
  selected boolean NOT NULL DEFAULT false,
  PRIMARY KEY(owner_id,season_id));
CREATE UNIQUE INDEX IF NOT EXISTS one_selected_character ON game.story_characters(owner_id) WHERE selected;
CREATE TABLE IF NOT EXISTS game.channels (id text PRIMARY KEY, data jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS game.channel_directory (
  channel_id text PRIMARY KEY REFERENCES game.channels(id),
  map_definition_id text NOT NULL,
  address text NOT NULL UNIQUE CHECK (address ~ '^[a-z]+[1-9][0-9]*$'));
CREATE INDEX IF NOT EXISTS channel_directory_map_idx
  ON game.channel_directory(map_definition_id);
CREATE TABLE IF NOT EXISTS game.reservation_deadlines (
  channel_id text NOT NULL REFERENCES game.channels(id),
  reservation_id text NOT NULL,
  due_at double precision NOT NULL CHECK (due_at>=0 AND due_at<'Infinity'::double precision),
  PRIMARY KEY(channel_id,reservation_id));
CREATE INDEX IF NOT EXISTS reservation_deadlines_due ON game.reservation_deadlines(due_at,channel_id);
INSERT INTO game.reservation_deadlines(channel_id,reservation_id,due_at)
  SELECT channels.id,reservation.key,(reservation.value->>'deadline')::double precision
  FROM game.channels AS channels
  CROSS JOIN LATERAL jsonb_each(channels.data->'reservations') AS reservation
  ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS game.channel_jobs (
  channel text PRIMARY KEY, owner text, token bigint NOT NULL DEFAULT 0,
  expected_version bigint, lease_expires_at double precision NOT NULL DEFAULT 0,
  due_at double precision NOT NULL DEFAULT 0, completed_at double precision,
  status text NOT NULL DEFAULT 'READY' CHECK(status IN ('READY','RUNNING')));
CREATE TABLE IF NOT EXISTS game.battles (id text PRIMARY KEY, channel text NOT NULL, data jsonb NOT NULL);
CREATE INDEX IF NOT EXISTS battle_channel ON game.battles(channel);
CREATE INDEX IF NOT EXISTS active_battle_channels ON game.battles(channel)
  WHERE data->>'status'='ACTIVE';
CREATE TABLE IF NOT EXISTS game.battle_preparation_deadlines (
  battle_id text PRIMARY KEY REFERENCES game.battles(id),
  channel_id text NOT NULL REFERENCES game.channels(id),
  due_at double precision NOT NULL CHECK (due_at>=0 AND due_at<'Infinity'::double precision));
CREATE INDEX IF NOT EXISTS battle_preparation_deadlines_channel ON game.battle_preparation_deadlines(channel_id,battle_id);
CREATE INDEX IF NOT EXISTS battle_preparation_deadlines_due ON game.battle_preparation_deadlines(due_at,channel_id);
INSERT INTO game.battle_preparation_deadlines(battle_id,channel_id,due_at)
  SELECT id,channel,(data->>'preparationDeadline')::double precision
  FROM game.battles WHERE data->>'status'='PREPARING' ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS game.commands (
  player text NOT NULL, request_id text NOT NULL, hash text NOT NULL,
  result jsonb NOT NULL, created double precision NOT NULL, PRIMARY KEY(player,request_id));
CREATE TABLE IF NOT EXISTS game.substitute_hunt_receipts (
  player text NOT NULL, request_id text NOT NULL, hash text NOT NULL,
  result jsonb NOT NULL CHECK (result->>'kind'='substitute_hunt' AND result->>'ok'='true'),
  created double precision NOT NULL, PRIMARY KEY(player,request_id));
CREATE OR REPLACE FUNCTION game.preserve_substitute_hunt_receipt() RETURNS trigger
  LANGUAGE plpgsql AS $$
  BEGIN
    IF NEW.result->>'kind'='substitute_hunt' THEN
      INSERT INTO game.substitute_hunt_receipts(player,request_id,hash,result,created)
        VALUES (NEW.player,NEW.request_id,NEW.hash,NEW.result,NEW.created)
        ON CONFLICT (player,request_id) DO NOTHING;
      IF EXISTS (SELECT 1 FROM game.substitute_hunt_receipts
          WHERE player=NEW.player AND request_id=NEW.request_id
          AND (hash<>NEW.hash OR result<>NEW.result OR created<>NEW.created)) THEN
        RAISE EXCEPTION '대체 사냥 영속 영수증이 기존 기록과 충돌합니다.';
      END IF;
    END IF;
    RETURN NEW;
  END; $$;
CREATE OR REPLACE TRIGGER preserve_substitute_hunt_receipt
  AFTER INSERT ON game.commands FOR EACH ROW
  EXECUTE FUNCTION game.preserve_substitute_hunt_receipt();
INSERT INTO game.substitute_hunt_receipts(player,request_id,hash,result,created)
  SELECT player,request_id,hash,result,created FROM game.commands
  WHERE result->>'kind'='substitute_hunt' ON CONFLICT (player,request_id) DO NOTHING;
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM game.commands AS command_record
      JOIN game.substitute_hunt_receipts AS receipt_record USING (player,request_id)
      WHERE command_record.result->>'kind'='substitute_hunt'
      AND (command_record.hash<>receipt_record.hash OR command_record.result<>receipt_record.result
           OR command_record.created<>receipt_record.created)) THEN
    RAISE EXCEPTION '대체 사냥 영수증 이관 원본이 기존 원장과 충돌합니다.';
  END IF;
END; $$;
CREATE TABLE IF NOT EXISTS game.events (
  player text NOT NULL, epoch bigint NOT NULL, seq bigint NOT NULL, payload jsonb NOT NULL,
  created double precision NOT NULL, PRIMARY KEY(player,epoch,seq));
CREATE INDEX IF NOT EXISTS event_created ON game.events(created);
CREATE TABLE IF NOT EXISTS game.event_retention (
  player text NOT NULL, epoch bigint NOT NULL,
  min_retained_sequence bigint NOT NULL CHECK (min_retained_sequence>=1),
  PRIMARY KEY(player,epoch));
CREATE TABLE IF NOT EXISTS game.event_acknowledgements (
  player text PRIMARY KEY, generation bigint NOT NULL, epoch bigint NOT NULL,
  sequence bigint NOT NULL CHECK(sequence>=0), acknowledged_at double precision NOT NULL);
CREATE TABLE IF NOT EXISTS game.realtime_connections (
  id text PRIMARY KEY, player text NOT NULL, generation bigint NOT NULL,
  gateway text NOT NULL, epoch bigint NOT NULL,
  status text NOT NULL CHECK(status IN ('ACTIVE','CLOSED')),
  lease_expires_at double precision NOT NULL);
CREATE INDEX IF NOT EXISTS realtime_connection_player ON game.realtime_connections(player);
CREATE INDEX IF NOT EXISTS realtime_connection_expiry ON game.realtime_connections(lease_expires_at);
CREATE TABLE IF NOT EXISTS game.realtime_deliveries (
  id text PRIMARY KEY, connection_id text NOT NULL, gateway text NOT NULL,
  player text NOT NULL, generation bigint NOT NULL, epoch bigint NOT NULL,
  kind text NOT NULL CHECK(kind IN ('SNAPSHOT','EVENTS')),
  sequence_from bigint NOT NULL, sequence_to bigint NOT NULL,
  payload_hash text NOT NULL, status text NOT NULL CHECK(status IN ('APPROVED','SENT')),
  approved_at double precision NOT NULL, expires_at double precision NOT NULL,
  sent_at double precision, CHECK(sequence_from>=0 AND sequence_to>=sequence_from));
CREATE INDEX IF NOT EXISTS realtime_delivery_expiry ON game.realtime_deliveries(expires_at);
CREATE TABLE IF NOT EXISTS game.player_loans (
  id text PRIMARY KEY, source_player_id text NOT NULL, owner_account_id text NOT NULL,
  borrower_account_id text NOT NULL, request_id text NOT NULL, snapshot jsonb NOT NULL,
  started_at double precision NOT NULL, expires_at double precision NOT NULL,
  UNIQUE(borrower_account_id,request_id), CHECK(expires_at > started_at));
ALTER TABLE game.player_loans ALTER COLUMN owner_account_id DROP NOT NULL;
CREATE TABLE IF NOT EXISTS game.party_loan_releases (
  loan_id text PRIMARY KEY, borrower_account_id text NOT NULL,
  original_expires_at double precision NOT NULL, released_at double precision NOT NULL,
  processed_at double precision NOT NULL, reason text NOT NULL CHECK(reason='LEADER_OFFLINE'),
  CHECK(released_at<original_expires_at), CHECK(processed_at>=released_at));
CREATE TABLE IF NOT EXISTS game.guild_support_rewards (
  battle_id text NOT NULL, guild_id text NOT NULL, materials jsonb NOT NULL,
  PRIMARY KEY(battle_id,guild_id));
ALTER TABLE game.player_loans ADD COLUMN IF NOT EXISTS health_state jsonb;
ALTER TABLE game.player_loans ADD COLUMN IF NOT EXISTS equipment_state jsonb;
UPDATE game.player_loans SET equipment_state=COALESCE(snapshot->'equipmentLoadout','{"version":1,"slots":{}}'::jsonb)
  WHERE equipment_state IS NULL;
CREATE INDEX IF NOT EXISTS player_loan_borrower ON game.player_loans(borrower_account_id,expires_at);
CREATE INDEX IF NOT EXISTS player_loan_capacity ON game.player_loans(source_player_id,expires_at);
CREATE TABLE IF NOT EXISTS game.refining_contracts (
  id text PRIMARY KEY, owner_player_id text NOT NULL, facility_id text NOT NULL,
  request_id text NOT NULL, quote jsonb NOT NULL,
  started_at double precision NOT NULL, ready_at double precision NOT NULL, claimed_at double precision,
  UNIQUE(owner_player_id,request_id), CHECK(ready_at>started_at),
  CHECK(claimed_at IS NULL OR claimed_at>=ready_at));
CREATE INDEX IF NOT EXISTS refining_contract_owner ON game.refining_contracts(owner_player_id,facility_id,id);
CREATE TABLE IF NOT EXISTS game.consumable_craft_contracts (
  id text PRIMARY KEY, owner_player_id text NOT NULL, facility_id text NOT NULL,
  request_id text NOT NULL, definition_id text NOT NULL, quote jsonb NOT NULL,
  started_at double precision NOT NULL, ready_at double precision NOT NULL, claimed_at double precision,
  UNIQUE(owner_player_id,request_id), CHECK(ready_at>started_at),
  CHECK(claimed_at IS NULL OR claimed_at>=ready_at));
CREATE INDEX IF NOT EXISTS consumable_craft_owner ON game.consumable_craft_contracts(owner_player_id,facility_id,id);
CREATE TABLE IF NOT EXISTS game.material_craft_contracts (
  id text PRIMARY KEY, owner_player_id text NOT NULL, facility_id text NOT NULL,
  request_id text NOT NULL, definition_id text NOT NULL, quote jsonb NOT NULL,
  started_at double precision NOT NULL, ready_at double precision NOT NULL, claimed_at double precision,
  UNIQUE(owner_player_id,request_id), CHECK(ready_at>started_at),
  CHECK(claimed_at IS NULL OR claimed_at>=ready_at));
CREATE INDEX IF NOT EXISTS material_craft_owner ON game.material_craft_contracts(owner_player_id,facility_id,id);
CREATE TABLE IF NOT EXISTS game.equipment_craft_contracts (
  id text PRIMARY KEY, owner_player_id text NOT NULL, facility_id text NOT NULL,
  request_id text NOT NULL, definition_id text NOT NULL, quote jsonb NOT NULL,
  started_at double precision NOT NULL, ready_at double precision NOT NULL,
  claimed_at double precision, instance_id text UNIQUE,
  UNIQUE(owner_player_id,request_id), CHECK(ready_at>started_at),
  CHECK((claimed_at IS NULL AND instance_id IS NULL)
     OR (claimed_at IS NOT NULL AND claimed_at>=ready_at AND instance_id IS NOT NULL)));
CREATE INDEX IF NOT EXISTS equipment_craft_owner
  ON game.equipment_craft_contracts(owner_player_id,started_at,id);
CREATE TABLE IF NOT EXISTS game.equipment_repair_contracts (
  id text PRIMARY KEY, owner_player_id text NOT NULL, facility_id text NOT NULL,
  request_id text NOT NULL, instance_id text NOT NULL, requested_version bigint NOT NULL,
  reserved_version bigint NOT NULL, quote jsonb NOT NULL,
  started_at double precision NOT NULL, ready_at double precision NOT NULL, claimed_at double precision,
  UNIQUE(owner_player_id,request_id), CHECK(requested_version>0),
  CHECK(reserved_version=requested_version+1), CHECK(ready_at>started_at),
  CHECK(claimed_at IS NULL OR claimed_at>=ready_at));
CREATE UNIQUE INDEX IF NOT EXISTS equipment_pending_repair
  ON game.equipment_repair_contracts(instance_id) WHERE claimed_at IS NULL;
CREATE TABLE IF NOT EXISTS game.equipment_instances (
  id text PRIMARY KEY, owner_player_id text NOT NULL, definition_id text NOT NULL,
  definition_version integer NOT NULL CHECK(definition_version>0),
  definition_snapshot jsonb NOT NULL, current_durability integer NOT NULL,
  max_durability integer NOT NULL, state_version bigint NOT NULL DEFAULT 1,
  created_at double precision NOT NULL, origin_contract_id text UNIQUE NOT NULL,
  CHECK(current_durability>=0 AND max_durability>=current_durability),
  CHECK(state_version>0));
CREATE INDEX IF NOT EXISTS equipment_instance_owner ON game.equipment_instances(owner_player_id,id);
ALTER TABLE game.equipment_instances ADD COLUMN IF NOT EXISTS equipped_slot text
  CHECK(equipped_slot IN ('main_hand','off_hand','body','back','feet','tool'));
ALTER TABLE game.equipment_instances ADD COLUMN IF NOT EXISTS reservation_id text
  CHECK(reservation_id IS NULL OR equipped_slot IS NULL);
ALTER TABLE game.equipment_instances ADD COLUMN IF NOT EXISTS retired_at double precision
  CHECK(retired_at IS NULL OR (retired_at>=0 AND equipped_slot IS NULL AND reservation_id IS NULL));
CREATE UNIQUE INDEX IF NOT EXISTS equipment_owner_slot
  ON game.equipment_instances(owner_player_id,equipped_slot) WHERE equipped_slot IS NOT NULL;
CREATE TABLE IF NOT EXISTS game.equipment_history (
  id text PRIMARY KEY, instance_id text NOT NULL, owner_player_id text NOT NULL,
  event_kind text NOT NULL CHECK(event_kind IN ('ACQUIRED','EQUIPPED','UNEQUIPPED','REPAIR_RESERVED','REPAIRED','WORN')),
  source_id text NOT NULL, state_version bigint NOT NULL CHECK(state_version>0),
  before_state jsonb NOT NULL, after_state jsonb NOT NULL, wear_actions jsonb NOT NULL,
  created_at double precision NOT NULL, UNIQUE(instance_id,state_version));
ALTER TABLE game.equipment_history DROP CONSTRAINT IF EXISTS equipment_history_event_kind_check;
ALTER TABLE game.equipment_history ADD CONSTRAINT equipment_history_event_kind_check
  CHECK(event_kind IN ('ACQUIRED','EQUIPPED','UNEQUIPPED','REPAIR_RESERVED','REPAIRED','WORN','REVOKED'));
CREATE INDEX IF NOT EXISTS equipment_history_owner_instance
  ON game.equipment_history(owner_player_id,instance_id,state_version);
CREATE TABLE IF NOT EXISTS game.equipment_loadout_operations (
  owner_player_id text NOT NULL, request_id text NOT NULL, request_body jsonb NOT NULL,
  result jsonb NOT NULL, created_at double precision NOT NULL,
  PRIMARY KEY(owner_player_id,request_id));
CREATE TABLE IF NOT EXISTS game.party_reward_settlements (
  battle_id text PRIMARY KEY, result jsonb NOT NULL, created_at double precision NOT NULL);
CREATE TABLE IF NOT EXISTS game.account_rewards (
  id text PRIMARY KEY, owner_id text NOT NULL, source_key text UNIQUE NOT NULL,
  content_hash text NOT NULL, materials jsonb, stored_at double precision NOT NULL,
  expires_at double precision NOT NULL, claimed_at double precision,
  status text NOT NULL CHECK(status IN ('STORED','CLAIMED','EXPIRED')),
  CHECK(expires_at>stored_at),
  CHECK((status='STORED' AND materials IS NOT NULL AND claimed_at IS NULL)
     OR (status='CLAIMED' AND materials IS NULL AND claimed_at IS NOT NULL)
     OR (status='EXPIRED' AND materials IS NULL AND claimed_at IS NULL)));
CREATE INDEX IF NOT EXISTS account_reward_owner ON game.account_rewards(owner_id,stored_at,id);
CREATE INDEX IF NOT EXISTS account_reward_expiry ON game.account_rewards(expires_at) WHERE status='STORED';
CREATE TABLE IF NOT EXISTS game.rewards (
  battle text NOT NULL, player text NOT NULL, xp integer NOT NULL, coins integer NOT NULL,
  PRIMARY KEY(battle,player));
CREATE TABLE IF NOT EXISTS game.hunt_ledger (
  id bigserial PRIMARY KEY, player text NOT NULL,
  monster_instance_id text NOT NULL, monster_type_id text NOT NULL,
  battle_id text NOT NULL, spawn_id text NOT NULL, map_id text NOT NULL,
  quantity integer NOT NULL CHECK (quantity=1), result text NOT NULL,
  created double precision NOT NULL, UNIQUE(player,monster_instance_id));
CREATE INDEX IF NOT EXISTS hunt_player_cursor ON game.hunt_ledger(player,id);
CREATE INDEX IF NOT EXISTS hunt_player_type ON game.hunt_ledger(player,monster_type_id);
CREATE TABLE IF NOT EXISTS game.tickets (
  hash text PRIMARY KEY, player text NOT NULL, generation bigint NOT NULL, expires double precision NOT NULL);
CREATE TABLE IF NOT EXISTS game.chat_tickets (
  hash text PRIMARY KEY, player text NOT NULL, generation bigint NOT NULL,
  epoch bigint NOT NULL, room text NOT NULL, map_id text NOT NULL,
  access_reference text, expires double precision NOT NULL);
CREATE INDEX IF NOT EXISTS chat_tickets_expiry ON game.chat_tickets(expires);
CREATE TABLE IF NOT EXISTS game.worker_status (id text PRIMARY KEY, seen double precision NOT NULL);
CREATE TABLE IF NOT EXISTS game.system_parcels (
  id text PRIMARY KEY, source_key text NOT NULL UNIQUE,
  player_id text NOT NULL REFERENCES game.players(id),
  content_hash text NOT NULL CHECK (content_hash ~ '^[a-f0-9]{64}$'),
  attachments jsonb NOT NULL CHECK (jsonb_typeof(attachments)='array'),
  sent_at double precision NOT NULL, expires_at double precision NOT NULL CHECK (expires_at>sent_at),
  status text NOT NULL CHECK (status IN ('STORED','CLAIMED','EXPIRED')),
  claimed_at double precision,
  CHECK ((status='CLAIMED')=(claimed_at IS NOT NULL)),
  CHECK (status!='EXPIRED' OR attachments='[]'::jsonb));
ALTER TABLE game.system_parcels ADD COLUMN IF NOT EXISTS claim_receipt jsonb;
CREATE INDEX IF NOT EXISTS system_parcels_recipient ON game.system_parcels(player_id,sent_at,id);
CREATE INDEX IF NOT EXISTS system_parcels_expiration ON game.system_parcels(expires_at,id) WHERE status='STORED';
CREATE TABLE IF NOT EXISTS game.city_tax_snapshots (
  starts_at double precision PRIMARY KEY,
  expires_at double precision NOT NULL CHECK (expires_at > starts_at),
  observed_at double precision NOT NULL CHECK (observed_at >= starts_at AND observed_at < expires_at),
  policy_version integer NOT NULL CHECK (policy_version > 0),
  city_counts jsonb NOT NULL CHECK (jsonb_typeof(city_counts) = 'object'),
  city_rates jsonb NOT NULL CHECK (jsonb_typeof(city_rates) = 'object'));
CREATE TABLE IF NOT EXISTS game.city_tax_settlements (
  operation_key text PRIMARY KEY,
  snapshot_start double precision NOT NULL REFERENCES game.city_tax_snapshots(starts_at),
  receipt jsonb NOT NULL CHECK (jsonb_typeof(receipt) = 'object'));
CREATE TABLE IF NOT EXISTS game.worker_release_status (
  worker_id text PRIMARY KEY, config_sha256 text NOT NULL CHECK (config_sha256 ~ '^[a-f0-9]{64}$'),
  loader_schema_version integer NOT NULL CHECK (loader_schema_version>0), seen double precision NOT NULL);
CREATE INDEX IF NOT EXISTS worker_release_seen ON game.worker_release_status(seen);
