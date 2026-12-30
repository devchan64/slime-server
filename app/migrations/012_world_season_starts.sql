CREATE TABLE game.world_season_starts (
    world_id text NOT NULL,
    source_season_id text NOT NULL,
    target_season_id text NOT NULL,
    owner_id text NOT NULL,
    player_id text NOT NULL,
    prepared_at double precision NOT NULL,
    source_state jsonb NOT NULL,
    starting_state jsonb NOT NULL,
    PRIMARY KEY(world_id,target_season_id,owner_id),
    UNIQUE(world_id,source_season_id,player_id),
    FOREIGN KEY(world_id,source_season_id,player_id)
        REFERENCES game.world_equipment_snapshots(world_id,season_id,player_id),
    FOREIGN KEY(world_id,source_season_id,owner_id)
        REFERENCES game.world_season_awards(world_id,season_id,owner_id),
    FOREIGN KEY(world_id,target_season_id) REFERENCES game.world_seasons(world_id,season_id),
    CHECK(source_season_id <> target_season_id)
);

CREATE TABLE game.world_inheritance_choices (
    world_id text NOT NULL,
    target_season_id text NOT NULL,
    owner_id text NOT NULL,
    player_id text NOT NULL,
    request_id uuid NOT NULL,
    command jsonb NOT NULL,
    receipt jsonb NOT NULL,
    PRIMARY KEY(world_id,target_season_id,owner_id),
    UNIQUE(owner_id,request_id),
    FOREIGN KEY(world_id,target_season_id,owner_id)
        REFERENCES game.world_season_starts(world_id,target_season_id,owner_id)
);
