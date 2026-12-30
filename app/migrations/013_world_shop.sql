CREATE TABLE game.world_shop_orders (
    owner_id text NOT NULL REFERENCES game.cognito_players(player_id),
    request_id uuid NOT NULL,
    world_id text NOT NULL,
    season_id text NOT NULL,
    player_id text NOT NULL,
    category text NOT NULL,
    purchase_number integer NOT NULL,
    price integer NOT NULL,
    command jsonb NOT NULL,
    receipt jsonb NOT NULL,
    PRIMARY KEY(owner_id,request_id),
    UNIQUE(owner_id,world_id,season_id,category,purchase_number),
    FOREIGN KEY(world_id,season_id) REFERENCES game.world_seasons(world_id,season_id),
    CHECK ((category='coins' AND purchase_number BETWEEN 1 AND 2 AND price=20)
        OR (category='costume' AND purchase_number=1 AND price=50))
);
