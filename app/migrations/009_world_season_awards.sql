CREATE TABLE game.world_season_awards (
    world_id text NOT NULL,
    season_id text NOT NULL,
    owner_id text NOT NULL REFERENCES game.cognito_players(player_id),
    points integer NOT NULL CHECK (points BETWEEN 0 AND 100),
    statement jsonb NOT NULL CHECK (statement ? 'total' AND statement->'total' = to_jsonb(points)),
    awarded_at double precision NOT NULL,
    PRIMARY KEY (world_id, season_id, owner_id),
    FOREIGN KEY (world_id, season_id) REFERENCES game.world_seasons(world_id, season_id)
);
CREATE INDEX world_season_awards_by_owner ON game.world_season_awards(owner_id, awarded_at DESC);
