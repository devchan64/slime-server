-- 정밀 조사 성공 건만 기록한다. 같은 흔적을 다시 읽어도 다른 개체의 사용 이력을 만들 수 없다.
CREATE TABLE game.world_tool_use (
    world_id text NOT NULL,
    season_id text NOT NULL,
    player_id text NOT NULL REFERENCES game.players(id),
    request_id uuid NOT NULL,
    track_id text NOT NULL,
    map_id text NOT NULL,
    completed_at double precision NOT NULL,
    instance_id text NOT NULL REFERENCES game.equipment_instances(id),
    definition_id text NOT NULL,
    equipped_slot text NOT NULL,
    state_version integer NOT NULL CHECK(state_version>0),
    PRIMARY KEY(world_id,season_id,player_id,track_id),
    UNIQUE(player_id,request_id),
    FOREIGN KEY(world_id,season_id) REFERENCES game.world_seasons(world_id,season_id)
);
