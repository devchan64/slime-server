-- 삭제한 캐릭터의 근거도 정산에 남긴다. 해제 가능한 선택 슬롯을 참조하지 않는다.
CREATE TABLE game.world_season_evidence (
    world_id text NOT NULL,
    season_id text NOT NULL,
    owner_id text NOT NULL REFERENCES game.cognito_players(player_id),
    player_id text NOT NULL,
    goal text NOT NULL,
    source_id text NOT NULL CHECK (source_id <> ''),
    confirmed_at double precision NOT NULL,
    PRIMARY KEY (world_id, season_id, owner_id, player_id, goal, source_id)
);
