-- API와 worker가 모두 플레이어 열을 사용한 뒤 하나의 트랜잭션에서 실행한다.
-- 이전 단일 열 설치는 제약을 보존해 바로 이름을 바꾸고, 이중 열 설치는 일치 여부부터 검사한다.
DO $migration$
DECLARE
    target_table_name text;
    previous_column_name text;
    current_column_name text;
    legacy_constraint_name text;
    mismatched_player_count bigint;
BEGIN
    FOR target_table_name, previous_column_name IN
        SELECT table_name, column_name FROM information_schema.columns
        WHERE table_schema = 'game' AND (
            (table_name = 'character_loans' AND column_name = 'source_character_id')
            OR (table_name IN ('story_reward_payments','system_parcels') AND column_name = 'character_id')
            OR (table_name IN ('borrowed_formation_operations','consumable_craft_contracts',
                'equipment_craft_contracts','equipment_history','equipment_instances',
                'equipment_loadout_operations','equipment_repair_contracts','guild_material_sales',
                'guild_recruitments','material_craft_contracts','refining_contracts')
                AND column_name = 'owner_character_id'))
        ORDER BY table_name
    LOOP
        current_column_name := replace(previous_column_name, 'character', 'player');
        EXECUTE format('LOCK TABLE game.%I IN ACCESS EXCLUSIVE MODE', target_table_name);
        IF NOT EXISTS (SELECT FROM information_schema.columns WHERE table_schema='game'
                AND table_name=target_table_name AND column_name=current_column_name) THEN
            -- 기존 열 자체를 이동해 PK, FK, UNIQUE와 부분 인덱스의 대상을 유지한다.
            EXECUTE format('ALTER TABLE game.%I RENAME COLUMN %I TO %I',
                target_table_name, previous_column_name, current_column_name);
        ELSE
            EXECUTE format('SELECT count(*) FROM game.%I WHERE %I IS DISTINCT FROM %I OR %I IS NULL',
                target_table_name, previous_column_name, current_column_name, current_column_name)
                INTO mismatched_player_count;
            IF mismatched_player_count <> 0 OR NOT EXISTS (
                SELECT FROM pg_trigger WHERE tgrelid=format('game.%I',target_table_name)::regclass
                    AND tgname='sync_legacy_player' AND tgenabled IN ('O','A')
                    AND tgfoid=to_regprocedure('game.sync_legacy_' || current_column_name || '()')
            ) THEN
                RAISE EXCEPTION '플레이어 열 전환 검증 실패. %', target_table_name;
            END IF;
            EXECUTE format('DROP TRIGGER sync_legacy_player ON game.%I', target_table_name);
            EXECUTE format('ALTER TABLE game.%I DROP COLUMN %I RESTRICT', target_table_name, previous_column_name);
        END IF;
        FOR legacy_constraint_name IN
            SELECT conname FROM pg_constraint WHERE conrelid=format('game.%I',target_table_name)::regclass
                AND position(previous_column_name IN conname)>0
        LOOP
            EXECUTE format('ALTER TABLE game.%I RENAME CONSTRAINT %I TO %I', target_table_name,
                legacy_constraint_name, replace(legacy_constraint_name, previous_column_name, current_column_name));
        END LOOP;
    END LOOP;
END $migration$;

DROP FUNCTION IF EXISTS game.sync_legacy_owner_player_id() RESTRICT;
DROP FUNCTION IF EXISTS game.sync_legacy_source_player_id() RESTRICT;
DROP FUNCTION IF EXISTS game.sync_legacy_player_id() RESTRICT;

-- 구 테이블을 새 테이블과 병합하지 않는다. 양쪽이 모두 있으면 전체 전환을 중단한다.
-- jsonb의 숫자 정밀도와 배열 순서를 유지하고 사용자 입력 문자열은 변경하지 않는다.
CREATE FUNCTION pg_temp.player_keys(document jsonb) RETURNS jsonb LANGUAGE plpgsql AS $keys$
DECLARE
    entry record;
    target_key text;
    converted jsonb := '{}'::jsonb;
BEGIN
    IF jsonb_typeof(document) = 'array' THEN
        RETURN coalesce((SELECT jsonb_agg(pg_temp.player_keys(element) ORDER BY ordinal)
            FROM jsonb_array_elements(document) WITH ORDINALITY AS items(element,ordinal)), '[]'::jsonb);
    ELSIF jsonb_typeof(document) IS DISTINCT FROM 'object' THEN
        RETURN document;
    END IF;
    FOR entry IN SELECT * FROM jsonb_each(document) LOOP
        target_key := CASE entry.key
            WHEN 'characterId' THEN 'playerId'
            WHEN 'characterVersion' THEN 'playerVersion'
            WHEN 'sourceCharacterId' THEN 'sourcePlayerId'
            WHEN 'dissectionCharacterId' THEN 'dissectionPlayerId'
            WHEN 'targetCharacterId' THEN 'targetPlayerId'
            WHEN 'actorCharacterId' THEN 'actorPlayerId'
            WHEN 'ownerCharacterId' THEN 'ownerPlayerId'
            WHEN 'owner_character_id' THEN 'owner_player_id'
            ELSE entry.key END;
        IF target_key <> entry.key AND document ? target_key THEN
            RAISE EXCEPTION '플레이어 필드 중복 %', target_key;
        END IF;
        converted := converted || jsonb_build_object(target_key, pg_temp.player_keys(entry.value));
    END LOOP;
    IF converted #>> '{skillPointMigration,source}' = 'new_character' THEN
        converted := jsonb_set(converted,'{skillPointMigration,source}','"new_player"');
    END IF;
    RETURN converted;
END $keys$;

DO $tables$
DECLARE
    previous_name text;
    current_name text;
    constraint_name text;
BEGIN
    IF to_regclass('game.character_loans') IS NULL
        AND to_regclass('game.character_save_slots') IS NULL
        AND to_regclass('game.character_restore_requests') IS NULL THEN
        RETURN;
    END IF;
    -- worker의 잠금 순서대로 플레이어를 먼저 확보한다.
    IF to_regclass('game.players') IS NOT NULL THEN
        LOCK TABLE game.players IN ACCESS EXCLUSIVE MODE NOWAIT;
    END IF;
    FOREACH previous_name IN ARRAY ARRAY['character_loans','character_save_slots','character_restore_requests'] LOOP
        IF to_regclass('game.' || previous_name) IS NULL THEN CONTINUE; END IF;
        current_name := replace(previous_name,'character','player');
        EXECUTE format('ALTER TABLE game.%I RENAME TO %I', previous_name, current_name);
        FOR constraint_name IN SELECT conname FROM pg_constraint
            WHERE conrelid=to_regclass('game.' || current_name) AND starts_with(conname,previous_name)
        LOOP
            EXECUTE format('ALTER TABLE game.%I RENAME CONSTRAINT %I TO %I',current_name,
                constraint_name,replace(constraint_name,previous_name,current_name));
        END LOOP;
    END LOOP;
    ALTER INDEX IF EXISTS game.character_loan_capacity RENAME TO player_loan_capacity;
    ALTER INDEX IF EXISTS game.character_loan_borrower RENAME TO player_loan_borrower;
    -- 명령 원장·복구 신청·장비 이력은 원본을 보존한다.
    IF to_regclass('game.players') IS NOT NULL THEN
        UPDATE game.players SET data=pg_temp.player_keys(data) WHERE data::text ~ '[Cc]haracter';
    END IF;
    IF to_regclass('game.battles') IS NOT NULL THEN
        UPDATE game.battles SET data=pg_temp.player_keys(data) WHERE data::text ~ '[Cc]haracter';
    END IF;
    IF to_regclass('game.player_loans') IS NOT NULL THEN
        UPDATE game.player_loans SET snapshot=pg_temp.player_keys(snapshot) WHERE snapshot::text ~ '[Cc]haracter';
    END IF;
    IF to_regclass('game.player_save_slots') IS NOT NULL THEN
        IF EXISTS (SELECT FROM game.player_save_slots WHERE
            (CASE payload->'schemaVersion'
             WHEN '1' THEN jsonb_typeof(payload->'character')='object' AND NOT payload ? 'player'
             WHEN '2' THEN jsonb_typeof(payload->'player')='object' AND NOT payload ? 'character'
             ELSE false END) IS NOT TRUE) THEN
            RAISE EXCEPTION '저장본 버전 또는 플레이어 정보가 잘못되었습니다.';
        END IF;
        UPDATE game.player_save_slots SET payload=pg_temp.player_keys(
            CASE WHEN payload->'schemaVersion'='1' THEN (payload-'character') ||
                jsonb_build_object('schemaVersion',2,'player',payload->'character') ELSE payload END);
    END IF;
END $tables$;
DROP FUNCTION pg_temp.player_keys(jsonb);
