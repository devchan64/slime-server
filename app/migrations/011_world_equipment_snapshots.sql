CREATE TABLE game.world_equipment_snapshots (
    world_id text NOT NULL,
    season_id text NOT NULL,
    owner_id text NOT NULL,
    player_id text NOT NULL,
    frozen_at double precision NOT NULL,
    candidates jsonb NOT NULL CHECK (jsonb_typeof(candidates)='array'),
    usage_under_review boolean NOT NULL,
    equipment jsonb NOT NULL CHECK (jsonb_typeof(equipment)='array'),
    usage_records jsonb NOT NULL CHECK (jsonb_typeof(usage_records)='array'),
    PRIMARY KEY (world_id,season_id,owner_id),
    UNIQUE (world_id,season_id,player_id),
    FOREIGN KEY (world_id,season_id,owner_id)
        REFERENCES game.world_season_awards(world_id,season_id,owner_id)
);
