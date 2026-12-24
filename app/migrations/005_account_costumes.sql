CREATE TABLE IF NOT EXISTS game.account_costumes (
    owner_id text NOT NULL REFERENCES game.cognito_players(player_id) ON DELETE CASCADE,
    costume_id text NOT NULL,
    acquisition jsonb NOT NULL,
    PRIMARY KEY(owner_id, costume_id)
);

INSERT INTO game.account_costumes(owner_id,costume_id,acquisition)
SELECT DISTINCT ON (a.player_id, item.key) a.player_id, item.key, item.value
FROM game.players p
LEFT JOIN game.story_characters s ON s.player_id=p.id
JOIN game.cognito_players a ON a.player_id=coalesce(s.owner_id,p.id)
CROSS JOIN LATERAL jsonb_each(p.data->'ownedCostumes') AS item
ORDER BY a.player_id, item.key, (item.value->>'acquiredAt')::double precision, p.id
ON CONFLICT (owner_id,costume_id) DO NOTHING;
