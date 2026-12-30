-- 원본 정산·장비 스냅샷은 유지한다. 검증된 전투 기록으로 복구한 결과만 별도 추가한다.
CREATE TABLE game.world_equipment_reviews (
    world_id text NOT NULL,
    season_id text NOT NULL,
    owner_id text NOT NULL,
    player_id text NOT NULL,
    target_season_id text NOT NULL,
    resolved_at double precision NOT NULL,
    resolved_by text NOT NULL DEFAULT session_user,
    recovered_records jsonb NOT NULL CHECK (jsonb_array_length(recovered_records)>0),
    candidates jsonb NOT NULL CHECK (jsonb_typeof(candidates)='array'),
    PRIMARY KEY (world_id,season_id,owner_id),
    UNIQUE (world_id,season_id,player_id),
    FOREIGN KEY (world_id,season_id,player_id)
        REFERENCES game.world_equipment_snapshots(world_id,season_id,player_id),
    FOREIGN KEY (world_id,target_season_id,owner_id)
        REFERENCES game.world_season_starts(world_id,target_season_id,owner_id)
);
