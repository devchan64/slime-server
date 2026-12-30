-- 빈 목록도 기록해 장비 없이 행동한 전투와 확인이 필요한 기록을 구별한다.
CREATE TABLE game.world_equipment_use (
    world_id text NOT NULL,
    season_id text NOT NULL,
    player_id text NOT NULL,
    battle_id text NOT NULL,
    completed_at double precision NOT NULL,
    used_items jsonb NOT NULL CHECK (jsonb_typeof(used_items) = 'array'),
    needs_review boolean NOT NULL,
    PRIMARY KEY (world_id, season_id, player_id, battle_id)
);

-- 원천 개체당 한 번만 승계할 수 있다. 이후 시즌에는 같은 개체를 다시 후보로 삼지 않는다.
CREATE TABLE game.world_equipment_transfers (
    instance_id text PRIMARY KEY REFERENCES game.equipment_instances(id),
    world_id text NOT NULL,
    source_season_id text NOT NULL,
    target_season_id text NOT NULL,
    player_id text NOT NULL,
    transferred_at double precision NOT NULL,
    FOREIGN KEY (world_id,source_season_id) REFERENCES game.world_seasons(world_id,season_id),
    FOREIGN KEY (world_id,target_season_id) REFERENCES game.world_seasons(world_id,season_id),
    CHECK (source_season_id <> target_season_id)
);
