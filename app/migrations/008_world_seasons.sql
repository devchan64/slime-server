CREATE TABLE game.world_seasons (
    world_id text NOT NULL,
    season_id text NOT NULL,
    starts_at bigint NOT NULL,
    ends_at bigint NOT NULL CHECK (ends_at > starts_at),
    policy_version integer NOT NULL CHECK (policy_version > 0),
    start_year integer NOT NULL,
    annual_number integer NOT NULL CHECK (annual_number > 0),
    PRIMARY KEY (world_id, season_id),
    UNIQUE (world_id, starts_at),
    UNIQUE (world_id, start_year, annual_number)
);
