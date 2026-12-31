ALTER TABLE game.cognito_players
    ADD COLUMN music_volume smallint NOT NULL DEFAULT 30 CHECK (music_volume BETWEEN 0 AND 100);
