-- 준비 영수증은 변경하지 않는다. 운영 담당자가 같은 사고 번호로 시작과 복구를 기록한다.
CREATE TABLE game.world_choice_outages (
    world_id text NOT NULL,
    target_season_id text NOT NULL,
    owner_id text NOT NULL,
    player_id text NOT NULL,
    incident_id text NOT NULL CHECK (length(trim(incident_id)) BETWEEN 1 AND 128),
    started_at double precision NOT NULL,
    recorded_at double precision NOT NULL,
    recorded_by text NOT NULL DEFAULT session_user,
    restored_at double precision,
    restored_by text,
    PRIMARY KEY (world_id,target_season_id,owner_id,incident_id),
    FOREIGN KEY (world_id,target_season_id,owner_id)
        REFERENCES game.world_season_starts(world_id,target_season_id,owner_id),
    CHECK (started_at<=recorded_at AND recorded_at<=restored_at),
    CHECK ((restored_at IS NULL)=(restored_by IS NULL))
);
CREATE UNIQUE INDEX world_choice_one_outage ON game.world_choice_outages
    (world_id,target_season_id,owner_id) WHERE restored_at IS NULL;
CREATE INDEX world_choice_outages_player ON game.world_choice_outages
    (world_id,target_season_id,player_id,started_at DESC);
