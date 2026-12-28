-- 품목 원본과 진행 중 전투 사본은 유지하고, 기존 장착 위치와 플레이어 캐시만 옮긴다.
ALTER TABLE game.equipment_instances
    DROP CONSTRAINT IF EXISTS equipment_instances_equipped_slot_check;

UPDATE game.equipment_instances
SET equipped_slot = CASE equipped_slot
    WHEN 'back' THEN 'accessory_1'
    WHEN 'feet' THEN 'accessory_2'
    WHEN 'tool' THEN 'accessory_3'
END
WHERE equipped_slot IN ('back', 'feet', 'tool');

ALTER TABLE game.equipment_instances
    ADD CONSTRAINT equipment_instances_equipped_slot_check
    CHECK (equipped_slot IN ('main_hand','body','accessory_1','accessory_2','accessory_3','accessory_4','off_hand'));

UPDATE game.players
SET data = jsonb_set(data, '{equipmentLoadout,slots}', (
    SELECT jsonb_object_agg(CASE key
        WHEN 'back' THEN 'accessory_1'
        WHEN 'feet' THEN 'accessory_2'
        WHEN 'tool' THEN 'accessory_3'
        ELSE key END, value)
    FROM jsonb_each(data #> '{equipmentLoadout,slots}')
))
WHERE (data #> '{equipmentLoadout,slots}') ?| ARRAY['back','feet','tool'];
