ALTER TABLE game.system_parcels ADD COLUMN IF NOT EXISTS owner_id text;
-- 삭제된 전용 캐릭터의 등록 행도 원래 계정을 가리킨다.
UPDATE game.system_parcels AS parcel SET owner_id=coalesce(
  (SELECT sc.owner_id FROM game.story_characters sc WHERE sc.player_id=parcel.player_id),
  parcel.player_id) WHERE parcel.owner_id IS NULL;
ALTER TABLE game.system_parcels ALTER COLUMN owner_id SET NOT NULL;
CREATE INDEX IF NOT EXISTS system_parcels_owner_pending ON game.system_parcels(owner_id,sent_at,id)
  WHERE status='STORED';

UPDATE game.account_rewards r SET owner_id=sc.owner_id
FROM game.story_characters sc
WHERE r.owner_id=sc.player_id AND sc.player_id<>sc.owner_id;

CREATE TABLE IF NOT EXISTS game.season_archives (
from_season text PRIMARY KEY, to_season text NOT NULL UNIQUE,
created_at double precision NOT NULL, policy jsonb NOT NULL,
source_rows jsonb NOT NULL CHECK (jsonb_typeof(source_rows)='object'),
row_counts jsonb NOT NULL CHECK (jsonb_typeof(row_counts)='object'),
content_hash text NOT NULL CHECK (content_hash ~ '^[a-f0-9]{64}$'),
CHECK (from_season<>to_season));

CREATE TABLE IF NOT EXISTS game.borrowed_formation_operations (
owner_player_id text NOT NULL,request_id text NOT NULL,request_body jsonb NOT NULL,receipt jsonb NOT NULL,
PRIMARY KEY(owner_player_id,request_id));

CREATE TABLE IF NOT EXISTS game.guild_recruitments (
owner_player_id text NOT NULL,city_id text NOT NULL,registered_at double precision NOT NULL,
PRIMARY KEY(owner_player_id,city_id));

CREATE TABLE IF NOT EXISTS game.direct_messages (
  id bigserial PRIMARY KEY,
  sender_id text NOT NULL REFERENCES game.players(id) ON DELETE CASCADE,
  recipient_id text NOT NULL REFERENCES game.players(id) ON DELETE CASCADE,
  pair_first text NOT NULL, pair_second text NOT NULL,
  body text NOT NULL CHECK(length(body) BETWEEN 1 AND 1000),
  sent_at double precision NOT NULL, expires_at double precision NOT NULL,
  acknowledged_at double precision,
  CHECK(sender_id<>recipient_id), CHECK(pair_first<pair_second),
  CHECK(expires_at>sent_at));
CREATE INDEX IF NOT EXISTS direct_message_pair_history ON game.direct_messages(pair_first,pair_second,id DESC);
CREATE INDEX IF NOT EXISTS direct_message_sender_history ON game.direct_messages(sender_id,id DESC);
CREATE INDEX IF NOT EXISTS direct_message_recipient_history ON game.direct_messages(recipient_id,id DESC);
CREATE INDEX IF NOT EXISTS direct_message_expiration ON game.direct_messages(expires_at,id);
CREATE INDEX IF NOT EXISTS direct_message_inbox ON game.direct_messages(recipient_id,id) WHERE acknowledged_at IS NULL;
CREATE TABLE IF NOT EXISTS game.direct_message_requests (
  sender_id text NOT NULL REFERENCES game.players(id) ON DELETE CASCADE,
  request_id uuid NOT NULL, recipient_id text NOT NULL REFERENCES game.players(id) ON DELETE CASCADE,
  body_digest text NOT NULL, message_id bigint NOT NULL,
  sent_at double precision NOT NULL, expires_at double precision NOT NULL,
  PRIMARY KEY(sender_id,request_id));
CREATE INDEX IF NOT EXISTS direct_request_rate ON game.direct_message_requests(sender_id,sent_at);
CREATE INDEX IF NOT EXISTS direct_request_expiration ON game.direct_message_requests(expires_at);
CREATE TABLE IF NOT EXISTS game.direct_message_blocks (
  owner_id text NOT NULL REFERENCES game.players(id) ON DELETE CASCADE,
  blocked_id text NOT NULL REFERENCES game.players(id) ON DELETE CASCADE,
  PRIMARY KEY(owner_id,blocked_id), CHECK(owner_id<>blocked_id));

CREATE TABLE IF NOT EXISTS game.guild_material_sales (
id text PRIMARY KEY, owner_player_id text NOT NULL, request_id text NOT NULL,
request_hash text NOT NULL, receipt jsonb NOT NULL, created_at double precision NOT NULL,
UNIQUE(owner_player_id,request_id));

CREATE TABLE IF NOT EXISTS game.player_save_slots (
  owner_id text NOT NULL REFERENCES game.players(id) ON DELETE CASCADE,
  slot text NOT NULL CHECK(slot IN ('auto','manual1','manual2')), revision uuid NOT NULL,
  saved_at double precision NOT NULL, payload jsonb NOT NULL, PRIMARY KEY(owner_id,slot));
CREATE TABLE IF NOT EXISTS game.player_restore_requests (
  owner_id text NOT NULL REFERENCES game.players(id) ON DELETE CASCADE,
  slot text NOT NULL CHECK(slot IN ('auto','manual1','manual2')), revision uuid NOT NULL,
  saved_at double precision NOT NULL, payload jsonb NOT NULL, requested_at double precision NOT NULL,
  status text NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','APPROVED','REJECTED')),
  PRIMARY KEY(owner_id,revision));

CREATE TABLE IF NOT EXISTS game.story_reward_issuance_approvals (
  approval_id text PRIMARY KEY CHECK (length(trim(approval_id)) > 0),
  issuer_id text NOT NULL CHECK (issuer_id = 'merchant-guild-union'),
  approved_by text NOT NULL CHECK (length(trim(approved_by)) > 0),
  amount_p bigint NOT NULL CHECK (amount_p > 0),
  reason text NOT NULL CHECK (length(trim(reason)) > 0),
  approved_at double precision NOT NULL CHECK (approved_at >= 0 AND approved_at < 'Infinity'::double precision),
  revoked_at double precision CHECK (revoked_at >= approved_at AND revoked_at < 'Infinity'::double precision));
CREATE TABLE IF NOT EXISTS game.story_reward_issuances (
  issuance_id text PRIMARY KEY CHECK (length(trim(issuance_id)) > 0),
  approval_id text NOT NULL UNIQUE REFERENCES game.story_reward_issuance_approvals(approval_id),
  amount_p bigint NOT NULL CHECK (amount_p > 0),
  issued_at double precision NOT NULL CHECK (issued_at >= 0 AND issued_at < 'Infinity'::double precision));
CREATE TABLE IF NOT EXISTS game.story_reward_budgets (
  budget_id text PRIMARY KEY,
  balance_p bigint NOT NULL DEFAULT 0 CHECK (balance_p >= 0));
CREATE TABLE IF NOT EXISTS game.story_reward_allocations (
  allocation_id text PRIMARY KEY,
  budget_id text NOT NULL REFERENCES game.story_reward_budgets(budget_id),
  amount_p bigint NOT NULL CHECK (amount_p > 0),
  approval_id text NOT NULL CHECK (length(trim(approval_id)) > 0),
  source_reference text NOT NULL CHECK (length(trim(source_reference)) > 0),
  reason text NOT NULL CHECK (length(trim(reason)) > 0),
  allocated_at double precision NOT NULL CHECK (allocated_at >= 0 AND allocated_at < 'Infinity'::double precision),
  UNIQUE (approval_id));
CREATE TABLE IF NOT EXISTS game.story_reward_payments (
  player_id text NOT NULL,
  story_id text NOT NULL,
  scene_id text NOT NULL,
  beat_index integer NOT NULL CHECK (beat_index >= 0),
  content_version integer NOT NULL CHECK (content_version > 0),
  budget_id text NOT NULL REFERENCES game.story_reward_budgets(budget_id),
  amount_p bigint NOT NULL CHECK (amount_p > 0),
  status text NOT NULL CHECK (status IN ('PENDING', 'PAID')),
  created_at double precision NOT NULL CHECK (created_at >= 0 AND created_at < 'Infinity'::double precision),
  paid_at double precision CHECK (paid_at >= created_at AND paid_at < 'Infinity'::double precision),
  CHECK ((status = 'PENDING' AND paid_at IS NULL) OR (status = 'PAID' AND paid_at IS NOT NULL)),
  PRIMARY KEY (player_id, story_id, scene_id, beat_index));

INSERT INTO game.story_reward_budgets (budget_id, balance_p) VALUES ('adventurer-guild-story', 0) ON CONFLICT (budget_id) DO NOTHING;
